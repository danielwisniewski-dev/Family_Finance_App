"""Ledger enrollment, scoped provider lifecycle, migration, and recovery rehearsals."""
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend.app import migrations
from backend.app.backup import create_backup, restore_backup
from backend.app.dates import household_date_at, household_today
from backend.app.db import BudgetRepository
from backend.app.hosted import Application
from backend.app.household_admin import purge_closed_household, release_bank_hold, release_recovery_hold, repair_plan_amounts
from backend.app.live_plaid import LivePlaidClient, LivePlaidService
from backend.app.payday_schedules import PaydayRule
from backend.app.plaid import PlaidIntegrationError
from backend.app.security import RuntimeSettings
from backend.tests.legacy_fixture import legacy_household, legacy_session


PASSWORD = "fictional-household-passphrase"
KEY = "disposable test recovery key " * 2


class HouseholdBanks(LivePlaidClient):
    def __init__(self):
        self.calls = []
        self.links = {}
        self.items = {}
        self.institutions = {}
        self.amounts = {}
        self.slow_item = None
        self.entered = threading.Event()
        self.proceed = threading.Event()
        self.fail_exchange = False
        self.removed = set()
        self.fail_remove_after_commit = False
        self.authorization_required = set()

    def _request(self, path, payload):
        self.calls.append((path, dict(payload)))
        if path == "/link/token/create":
            household = int(payload["user"]["client_user_id"].split("-")[-1])
            link = "test-link-" + str(len(self.links) + 1)
            self.links[link] = household
            return {"link_token": link, "expiration": datetime.now(timezone.utc).isoformat()}
        if path == "/link/token/get":
            link = payload["link_token"]
            institution = self.institutions[self.links[link]]
            return {"link_sessions": [{"link_session_id": "session-" + link, "finished_at": "fixture",
                "results": {"item_add_results": [{"public_token": "public-production-" + link,
                    "institution": {"institution_id": institution, "name": "Fixture " + institution}}]}}]}
        if path == "/item/public_token/exchange":
            if self.fail_exchange:
                raise PlaidIntegrationError("Bank request timed out.", "PLAID_NETWORK_ERROR")
            link = payload["public_token"].removeprefix("public-production-")
            token = "synthetic-provider-value-" + link
            self.items[token] = self.links[link]
            return {"access_token": token, "item_id": "provider-" + link}
        token = payload["access_token"]
        household = self.items[token]
        if path == "/item/remove":
            if token in self.removed:
                raise PlaidIntegrationError("Already removed.", "ITEM_NOT_FOUND")
            self.removed.add(token)
            if self.fail_remove_after_commit:
                raise PlaidIntegrationError("Removed, but the response was lost.", "PLAID_NETWORK_ERROR")
            return {"request_id": "synthetic-request"}
        if token in self.removed:
            raise AssertionError("An operation used a removed Item")
        if path in {"/accounts/get", "/accounts/balance/get"}:
            if token in self.authorization_required:
                raise PlaidIntegrationError("Bank authorization needs attention.", "ITEM_LOGIN_REQUIRED")
            if path == "/accounts/balance/get" and token == self.slow_item:
                self.entered.set()
                if not self.proceed.wait(10):
                    raise AssertionError("The simulated slow bank did not resume")
            amount = self.amounts[household]
            return {"item": {"institution_id": self.institutions[household]}, "accounts": [
                {"account_id": "overlapping-checking", "name": "Checking", "type": "depository", "subtype": "checking",
                 "mask": "1234", "balances": {"available": amount, "current": amount + 1, "iso_currency_code": "USD"}},
                {"account_id": "overlapping-savings", "name": "Savings", "type": "depository", "subtype": "savings",
                 "mask": "2345", "balances": {"available": None, "current": 900, "iso_currency_code": "USD"}}]}
        if path == "/item/get":
            return {"item": {"error": None}, "status": {"transactions": {
                "last_successful_update": datetime.now(timezone.utc).isoformat()}}}
        if path == "/transactions/refresh":
            return {"request_id": "synthetic-request"}
        if path == "/transactions/sync":
            transaction = {"transaction_id": "overlapping-transaction", "account_id": "overlapping-checking",
                "amount": self.amounts[household] / 100, "date": household_today("America/New_York").isoformat(),
                "name": "Same Store", "pending": False, "iso_currency_code": "USD"}
            return {"added": [] if payload.get("cursor") else [transaction], "modified": [], "removed": [],
                "next_cursor": "overlapping-cursor", "has_more": False,
                "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE"}
        raise AssertionError("Unexpected provider request")


class MultiHouseholdTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.settings = RuntimeSettings(hosted=True, setup_code="s" * 40, encryption_key=KEY,
            plaid_enabled=True, enrollment_enabled=True, new_bank_links_enabled=True,
            approved_institutions=frozenset({"fixture-a", "fixture-b"}))
        self.repo = BudgetRepository(self.path / "fixture.sqlite", self.settings)
        self.repo.initialize()
        self.bank = HouseholdBanks()
        self.app = Application(self.repo)
        self.app.plaid = LivePlaidService(self.repo, self.bank)
        self.addCleanup(self.app.demo_manager.close)

    def call(self, method, path, token=None, payload=None, expected=200):
        statuses = []
        raw = json.dumps(payload or {}).encode()
        environ = {"REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_LENGTH": str(len(raw)),
            "CONTENT_TYPE": "application/json", "wsgi.input": io.BytesIO(raw)}
        if token:
            environ["HTTP_AUTHORIZATION"] = "Bearer " + token
        response = b"".join(self.app(environ, lambda status, headers: statuses.append(int(status.split()[0]))))
        data = json.loads(response)
        self.assertEqual(statuses, [expected], data)
        for fragment in (b"synthetic-provider-value", b"sealed:v1:", b"password_hash", b"token_ref"):
            self.assertNotIn(fragment, response)
        return data

    def enroll(self, name):
        code = self.repo.issue_access_code("create")["code"]
        preview = self.call("POST", "/invitations/preview", payload={"code": code})
        self.assertEqual(preview["purpose"], "create")
        return self.call("POST", "/invitations/redeem", payload={"code": code, "purpose": "create",
            "confirm_sharing": True, "username": name, "name": name, "household_name": "Shared Label",
            "password": PASSWORD, "timezone": "America/New_York", "role": "member"}, expected=201)

    def join(self, owner, username="second-member"):
        invite = self.call("POST", "/household/invitations", owner["token"], expected=201)
        preview = self.call("POST", "/invitations/preview", payload={"code": invite["code"]})
        self.assertEqual(preview["household_name"], owner["household"]["name"])
        return self.call("POST", "/invitations/redeem", payload={"code": invite["code"], "purpose": "join",
            "confirm_sharing": True, "username": username, "name": username, "password": PASSWORD,
            "role": "owner"}, expected=201)

    def month(self, owner):
        return self.call("GET", "/budget-months", owner["token"])["budget_months"][0]["id"]

    def approve_bank(self, owner, institution, balance):
        household = owner["household"]["id"]
        self.bank.institutions[household] = institution
        self.bank.amounts[household] = balance
        self.repo.set_approved_institution(household, institution)

    def start(self, user, purpose="connect", expected=200):
        return self.call("POST", "/plaid/link-attempt/start", user["token"], {"purpose": purpose}, expected)

    def finish(self, user, attempt, expected=200):
        link = attempt["link_token"]
        return self.call("POST", "/plaid/link-attempt/complete", user["token"], {"attempt_id": attempt["attempt_id"],
            "public_token": "public-production-" + link, "link_session_id": "session-" + link}, expected)

    def test_solo_enrollment_join_recovery_and_transfer(self):
        solo = self.enroll("solo")
        owner = self.enroll("owner")
        member = self.join(owner)
        self.assertEqual(member["user"]["role"], "member")
        self.assertEqual(solo["user"]["role"], "owner")
        self.assertEqual(member["household"]["id"], owner["household"]["id"])
        a, b = self.month(solo), self.month(owner)
        self.assertNotEqual(a, b)
        self.assertFalse(self.call("GET", f"/budget-months/{a}/summary", solo["token"])["forecast_available"])
        self.call("GET", f"/budget-months/{a}/summary", member["token"], expected=403)
        self.call("GET", "/household/management", member["token"], expected=403)
        self.call("POST", "/household/members/remove", solo["token"], {"member_id": member["user"]["id"]}, 404)
        household = owner["household"]["id"]
        recovery = self.repo.issue_access_code("recover", household_id=household, subject=owner["user"]["id"])
        self.call("POST", "/auth/recover", payload={"code": recovery["code"], "password": "new-fictional-passphrase"})
        self.call("POST", "/auth/recover", payload={"code": recovery["code"], "password": PASSWORD}, expected=403)
        self.call("GET", "/budget-months", owner["token"], expected=401)
        updated = self.call("POST", "/auth/login", payload={"username": "OWNER", "password": "new-fictional-passphrase"})
        self.call("POST", "/household/members/transfer", updated["token"], {"member_id": member["user"]["id"]})
        self.call("GET", "/budget-months", updated["token"], expected=401)
        self.call("GET", "/household/management", member["token"])
        self.call("POST", "/household/members/remove", member["token"], {"member_id": owner["user"]["id"]})
        self.call("POST", "/auth/login", payload={"username": "OWNER", "password": "new-fictional-passphrase"}, expected=401)
        self.call("POST", "/household/members/remove", member["token"], {"member_id": member["user"]["id"]}, 400)

    def test_invitation_is_single_use_and_global_identifiers_span_username_and_email(self):
        code = self.repo.issue_access_code("create")["code"]
        base = {"code": code, "purpose": "create", "confirm_sharing": True, "username": "Renée",
            "email": "invited@example.test", "name": "Fixture", "household_name": "Solo",
            "password": PASSWORD, "timezone": "America/Los_Angeles"}
        def redeem(_):
            try:
                return self.repo.redeem_invitation(base)
            except PermissionError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(redeem, range(2)))
        successful = [result for result in results if result]
        self.assertEqual(len(successful), 1)
        self.call("POST", "/auth/login", payload={"username": "  RENÉE ", "password": PASSWORD})
        owner = self.enroll("independent")
        self.call("POST", "/settings/identifiers", owner["token"],
            {"username": "Invited@Example.Test", "password": PASSWORD}, 409)
        revoked = self.repo.issue_access_code("create")
        self.repo.revoke_access_code(revoked["id"])
        self.call("POST", "/invitations/preview", payload={"code": revoked["code"]}, expected=403)
        expired = self.repo.issue_access_code("create")
        with self.repo.connect() as connection:
            connection.execute("UPDATE access_codes SET expires_at=0 WHERE id=?", (expired["id"],))
        self.call("POST", "/invitations/preview", payload={"code": expired["code"]}, expected=403)
        with self.repo.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM households").fetchone()[0], 2)

    def test_links_bind_to_session_bank_and_household_and_import_overlapping_ids(self):
        solo = self.enroll("bank-a")
        owner = self.enroll("bank-b")
        member = self.join(owner)
        self.approve_bank(solo, "fixture-a", 800)
        self.approve_bank(owner, "fixture-b", 1400)
        a, b = self.month(solo), self.month(owner)
        self.start(member, expected=403)
        self.assertFalse(self.bank.calls)
        one = self.start(solo)
        two = self.start(owner)
        self.assertEqual(self.start(owner)["attempt_id"], two["attempt_id"])
        relogin = self.call("POST", "/auth/login", payload={"username": "bank-b", "password": PASSWORD})
        self.start(relogin, expected=403)
        self.finish(solo, two, expected=404)
        self.finish(relogin, two, expected=404)
        self.call("POST", "/plaid/link-attempt/complete", owner["token"], {"attempt_id": two["attempt_id"],
            "public_token": "public-production-" + one["link_token"], "link_session_id": "session-" + one["link_token"]}, 503)
        first = self.finish(solo, one)["connection_id"]
        second = self.finish(owner, two)["connection_id"]
        self.assertEqual(self.finish(owner, two)["connection_id"], second)
        self.assertEqual(sum(path == "/item/public_token/exchange" for path, _ in self.bank.calls), 2)
        for login, month, item, balance in ((solo, a, first, 80000), (owner, b, second, 140000)):
            status = self.call("GET", f"/budget-months/{month}/bank-status", login["token"])
            self.assertEqual(status["connection_id"], item)
            self.assertEqual(len(status["accounts"]), 2)
            self.assertEqual(len(self.repo.list_budget_transactions(month)), 1)
            checking = next(account for account in status["accounts"] if account["account_type"] == "checking")
            self.assertEqual(checking["balance_cents"], balance)
            self.assertFalse(checking["included_in_cash_reality"])
            self.call("PATCH", f"/accounts/{checking['id']}", login["token"], {"included_in_cash_reality": True})
            summary = self.call("GET", f"/budget-months/{month}/summary", login["token"])
            self.assertEqual(summary["included_account_balance_cents"], balance)
        self.call("POST", "/plaid/refresh", solo["token"], {"plaid_item_id": second}, 403)
        target = self.repo.list_budget_transactions(b)[0].transaction.id
        self.call("PATCH", f"/transactions/{target}/budget-month", member["token"], {"budget_month_id": a}, 403)
        with self.repo.connect() as connection:
            a_id = connection.execute("SELECT id FROM cash_accounts WHERE plaid_item_id=? LIMIT 1", (first,)).fetchone()[0]
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE cash_accounts SET budget_month_id=? WHERE id=?", (b, a_id))
        bank_a = next(token for token, household in self.bank.items.items() if household == solo["household"]["id"])
        self.bank.authorization_required.add(bank_a)
        self.assertFalse(self.call("POST", "/plaid/sync", solo["token"],
            {"plaid_item_id": first, "sync_type": "balance"})["success"])
        update = self.start(solo, "repair")
        self.assertEqual(self.bank.calls[-1][1]["access_token"], bank_a)
        self.bank.authorization_required.remove(bank_a)
        self.assertEqual(self.finish(solo, update)["connection_id"], first)
        self.assertEqual(sum(path == "/item/public_token/exchange" for path, _ in self.bank.calls), 2)
        pending = self.repo.upsert_plaid_transaction(cash_account_id=a_id, plaid_transaction_id="unposted",
            occurred_on=household_today("America/New_York"), amount_cents=-500, name="Unposted fixture",
            pending=True).transaction_id
        self.bank.fail_remove_after_commit = True
        self.call("POST", "/plaid/disconnect", solo["token"], {"connection_id": first, "confirm": True}, 503)
        self.assertFalse(self.call("GET", f"/budget-months/{a}/bank-status", solo["token"])["connected"])
        self.call("POST", "/plaid/disconnect", solo["token"], {"connection_id": first, "confirm": True})
        self.assertEqual(len(self.repo.list_budget_transactions(a)), 2)
        self.assertTrue(self.repo.get_transaction_detail(pending).transaction.ignored)
        replacement = self.finish(solo, self.start(solo))["connection_id"]
        self.assertNotEqual(first, replacement)
        self.assertEqual(len(self.repo.list_budget_transactions(a)), 2)
        self.assertEqual(self.repo.get_summary(b, household_today("America/New_York")).included_account_balance_cents, 140000)

    def test_independent_same_bank_sync_proceeds_while_another_household_waits(self):
        solo, other = self.enroll("slow-a"), self.enroll("fast-b")
        self.approve_bank(solo, "fixture-a", 650)
        self.approve_bank(other, "fixture-a", 500)
        self.finish(solo, self.start(solo))
        self.finish(other, self.start(other))
        month_a, month_b = self.month(solo), self.month(other)
        self.bank.slow_item = next(token for token, household in self.bank.items.items() if household == solo["household"]["id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(self.call, "POST", f"/budget-months/{month_a}/bank-sync", solo["token"], {"force": True})
            try:
                self.assertTrue(self.bank.entered.wait(5))
                fast = pool.submit(self.call, "POST", f"/budget-months/{month_b}/bank-sync", other["token"], {"force": True})
                self.assertTrue(fast.result(timeout=4)["synced"])
                self.assertFalse(slow.done())
            finally:
                self.bank.proceed.set()
            self.assertTrue(slow.result(timeout=5)["synced"])

    def test_planning_and_reserve_changes_leave_other_household_unchanged(self):
        one, other = self.enroll("plan-a"), self.enroll("plan-b")
        today = household_today("America/New_York")
        payday = today + timedelta(days=7)
        records = []
        for index, session in enumerate((one, other)):
            month = self.month(session)
            token = session["token"]
            self.approve_bank(session, "fixture-a", (index + 1) * 700)
            self.finish(session, self.start(session))
            account = next(a for a in self.repo.list_accounts(month) if a.account_type == "checking")
            self.call("PATCH", f"/accounts/{account.id}", token, {"included_in_cash_reality": True})
            schedule = self.call("POST", "/payday-schedules", token,
                {"name": "Payday", "frequency": "weekly", "starts_on": payday.isoformat()}, 201)["id"]
            group = self.call("POST", "/budget-groups", token, {"budget_month_id": month, "name": "Bills"}, 201)["id"]
            category = self.call("POST", "/categories", token,
                {"budget_group_id": group, "name": "Rent", "planned_cents": 5000}, 201)["id"]
            self.call("POST", "/expected-bills", token, {"budget_month_id": month,
                "name": "Rent", "amount_cents": 5000, "due_on": today.isoformat(), "budget_category_id": category}, 201)
            transaction = self.repo.list_budget_transactions(month)[0].transaction.id
            self.call("PATCH", f"/transactions/{transaction}/category", token, {"category_id": category, "reviewed": True})
            fund = self.call("POST", f"/budget-months/{month}/funds", token, {
                "backing_account_id": account.id, "name": "Annual costs", "monthly_plan_cents": 2500}, 201)
            records.append((month, transaction, category, schedule, fund["id"]))
        month_a, transaction_a, _, schedule_a, fund_a = records[0]
        month_b, transaction_b, category_b, _, fund_b = records[1]
        before = self.call("GET", "/household/export", other["token"])
        before_summary = self.call("GET", f"/budget-months/{month_b}/summary", other["token"])
        token = one["token"]
        self.call("PATCH", f"/transactions/{transaction_b}/bill-budget", token, expected=403)
        self.call("PATCH", f"/transactions/{transaction_a}/category", token, {"category_id": category_b}, 403)
        offer = self.call("PATCH", f"/transactions/{transaction_a}/bill-budget", token)["offer"]
        self.call("PATCH", f"/transactions/{transaction_a}/bill-budget", token, {"confirmed": offer})
        earlier = payday - timedelta(days=1)
        self.call("PATCH", f"/payday-schedules/{schedule_a}/move", token,
            {"original_date": payday.isoformat(), "moved_to": earlier.isoformat()})
        data = {"budget_month_id": month_a, "amount_cents": 2500, "kind": "contribution",
                "occurred_on": today.isoformat(), "idempotency_key": "identical-retry-key"}
        self.call("POST", f"/funds/{fund_a}/entries", token, data)
        self.call("POST", f"/funds/{fund_a}/entries", token, data)
        self.call("POST", f"/funds/{fund_a}/transfer", token, data | {"target_fund_id": fund_b}, 404)
        after = self.call("GET", f"/budget-months/{month_a}/summary", token)
        self.assertEqual(after["next_payday"], earlier.isoformat())
        self.assertEqual(after["cash_after_bills_cents"], 66800)
        self.assertEqual(self.call("GET", "/household/export", other["token"]), before)
        self.assertEqual(self.call("GET", f"/budget-months/{month_b}/summary", other["token"]), before_summary)

    def test_uncertain_bank_exchange_keeps_the_slot_after_restart(self):
        owner = self.enroll("uncertain")
        self.approve_bank(owner, "fixture-a", 650)
        attempt = self.start(owner)
        self.bank.fail_exchange = True
        self.finish(owner, attempt, expected=503)
        self.app.plaid = LivePlaidService(self.repo, self.bank)
        self.start(owner, expected=403)
        self.call("POST", "/plaid/link-attempt/cancel", owner["token"], {"attempt_id": attempt["attempt_id"]}, 403)
        self.assertEqual(self.call("GET", f"/budget-months/{self.month(owner)}/bank-status",
                                  owner["token"])["connection_state"], "needs_support")

    def test_concurrent_link_starts_share_one_session_attempt_and_cancel_releases_it(self):
        owner = self.enroll("concurrent")
        self.approve_bank(owner, "fixture-a", 650)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(lambda _: self.start(owner), range(2)))
        self.assertEqual(first, second)
        self.assertEqual(len(self.bank.links), 1)
        with patch.object(self.bank, "_request", return_value={"link_sessions": []}):
            self.call("POST", "/plaid/link-attempt/cancel", owner["token"], {"attempt_id": first["attempt_id"]})
        self.finish(owner, first, expected=403)
        self.assertNotEqual(self.start(owner)["attempt_id"], first["attempt_id"])

    def test_demo_repair_has_same_attempt_lifecycle_without_real_bank_or_membership(self):
        owner = self.enroll("demo-real")
        real = owner["token"]
        demo = self.call("POST", "/demo/start", real)
        token, month = demo["token"], demo["budget_month_id"]
        self.call("GET", "/demo/household/management", token, expected=403)
        self.call("POST", "/demo/plaid/link-attempt/start", real, {"purpose": "repair"}, 401)
        self.call("POST", "/plaid/link-attempt/start", token, {"purpose": "repair"}, 401)
        attempt = self.call("POST", "/demo/plaid/link-attempt/start", token, {"purpose": "repair"})
        result = self.call("POST", "/demo/plaid/link-attempt/complete", token,
            {"attempt_id": attempt["attempt_id"], "link_session_id": "demo-link", "public_token": "demo-bank-confirmed"})
        self.assertTrue(result["synced"])
        self.call("POST", "/demo/plaid/disconnect", token,
            {"connection_id": result["connection_id"], "confirm": True}, 400)
        account_status = self.call("GET", f"/demo/budget-months/{month}/bank-status", token)
        self.assertEqual(len(account_status["accounts"]), 3)
        for fund in self.call("GET", f"/demo/budget-months/{month}/funds", token)["funds"]:
            self.call("POST", f"/demo/funds/{fund['id']}/entries", token, {
                "budget_month_id": month, "amount_cents": fund["balance_cents"], "kind": "release",
                "occurred_on": demo["household"]["today"], "idempotency_key": f"test-release-{fund['id']}"})
        self.call("POST", "/demo/plaid/disconnect", token, {"connection_id": result["connection_id"], "confirm": True})
        new_attempt = self.call("POST", "/demo/plaid/link-attempt/start", token, {"purpose": "connect"})
        replacement = self.call("POST", "/demo/plaid/link-attempt/complete", token,
            {"attempt_id": new_attempt["attempt_id"], "link_session_id": "demo-link", "public_token": "demo-bank-confirmed"})
        self.assertTrue(replacement["synced"])
        self.assertNotEqual(replacement["connection_id"], result["connection_id"])
        self.call("POST", "/demo/exit", token)
        self.call("GET", f"/demo/budget-months/{month}/bank-status", token, expected=401)
        fresh = self.call("POST", "/demo/start", real)
        self.assertNotEqual(fresh["token"], token)
        self.assertEqual(self.bank.calls, [])

    def test_export_reviewed_repair_and_closed_household_purge_are_scoped(self):
        one, other = self.enroll("repair-owner"), self.enroll("repair-other")
        household_id = one["household"]["id"]
        months = self.month(one), self.month(other)
        rows = []
        with self.repo.connect() as connection:
            for month in months:
                rows.append(connection.execute("""SELECT c.id FROM budget_categories c
                    JOIN budget_groups g ON g.id=c.budget_group_id WHERE g.budget_month_id=? LIMIT 1""", (month,)).fetchone()[0])
        archive = create_backup(self.repo.db_path, self.path / "offline.ffbackup", KEY)
        restored = restore_backup(archive, self.path / "offline.sqlite", KEY)
        for row, session in zip(rows, (one, other)):
            self.call("PATCH", f"/categories/{row}", session["token"], {"planned_cents": 123})
        self.call("GET", "/household/export", one["token"])
        with self.assertRaises(ValueError):
            repair_plan_amounts(self.repo, restored, household_id, [
                {"kind": "category", "id": row, "expected_cents": 123, "replacement_cents": 0} for row in rows])
        repair_plan_amounts(self.repo, restored, household_id,
            [{"kind": "category", "id": rows[0], "expected_cents": 123, "replacement_cents": 0}])
        self.call("GET", "/budget-months", one["token"], expected=401)
        other_export = self.call("GET", "/household/export", other["token"])["records"]
        other_category = next(row for row in other_export["budget_categories"] if row["id"] == rows[1])
        self.assertEqual(other_category["planned_cents"], 123)
        owner = self.call("POST", "/auth/login", payload={"username": "repair-owner", "password": PASSWORD})
        self.call("POST", "/household/close", owner["token"], {"password": PASSWORD, "confirm": True})
        self.call("GET", "/budget-months", owner["token"], expected=401)
        with self.assertRaises(PermissionError):
            purge_closed_household(self.repo, household_id)
        with self.repo.connect() as connection:
            connection.execute("UPDATE households SET closed_at=datetime('now','-31 days') WHERE id=?", (household_id,))
        purge_closed_household(self.repo, household_id)
        self.assertEqual(self.call("GET", "/household/export", other["token"])["records"], other_export)

    def test_disaster_restore_preserves_finances_and_holds_credentials_and_bank_consent(self):
        owner = self.enroll("restore-owner")
        self.approve_bank(owner, "fixture-a", 500)
        item = self.finish(owner, self.start(owner))["connection_id"]
        old_invite = self.repo.issue_access_code("create")
        archive = create_backup(self.repo.db_path, self.path / "disaster.ffbackup", KEY)
        restored = BudgetRepository(restore_backup(archive, self.path / "recovery.sqlite", KEY, for_recovery=True), self.settings)
        restored.initialize()
        household = owner["household"]["id"]
        self.assertIsNone(restored.auth_context_for_token(owner["token"]))
        with self.assertRaises(PermissionError):
            restored.preview_invitation(old_invite["code"])
        self.assertIsNone(restored.authenticate_local_user("restore-owner", PASSWORD))
        with self.assertRaises(PermissionError):
            restored.require_plaid_item_access(item, household)
        release_recovery_hold(restored, household)
        recovery = restored.issue_access_code("recover", household_id=household, subject=owner["user"]["id"])
        restored.redeem_recovery(recovery["code"], "different-fictional-password")
        self.assertIsNotNone(restored.authenticate_local_user("restore-owner", "different-fictional-password"))
        with self.assertRaises(ValueError):
            release_bank_hold(restored, household, item, consent_confirmed=False)
        release_bank_hold(restored, household, item, consent_confirmed=True)
        restored.require_plaid_item_access(item, household)


class MigrationAndTimezoneTests(unittest.TestCase):
    def test_populated_schema_nine_upgrade_and_restart(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"FF_TIMEZONE": "America/New_York"}):
            repo = BudgetRepository(Path(directory) / "schema-nine.sqlite", RuntimeSettings(encryption_key=KEY))
            with patch.object(migrations, "MIGRATIONS", migrations.MIGRATIONS[:9]):
                repo.initialize()
            household = legacy_household(repo, "Prior household", [
                {"name": "Owner A", "username": "owner-a", "password": PASSWORD},
                {"name": "Owner B", "username": "owner-b", "password": PASSWORD}])
            month = repo.create_budget_month(household_id=household, month="2026-12")
            group = repo.add_budget_group(budget_month_id=month, name="Housing")
            category = repo.add_category(budget_group_id=group, name="Rent", planned_cents=25000)
            bill = repo.add_expected_bill(budget_month_id=month, name="Rent", amount_cents=25000,
                due_on=date(2026, 12, 19), budget_category_id=category)
            schedule = repo.save_payday_schedule(household, "Weekly", PaydayRule("weekly", date(2026, 12, 18)))
            repo.add_payday(household_id=household, payday_date=date(2026, 12, 23))
            with repo.connect() as connection:
                connection.execute("INSERT INTO payday_moves(schedule_id,original_date,moved_to) VALUES (?,'2026-12-18','2026-12-20')", (schedule,))
            copied = repo.create_budget_month(household_id=household, month="2027-01", copy_from_budget_month_id=month)
            item = repo.create_plaid_item(household_id=household, plaid_item_id="fixture-legacy-item",
                    access_token_ref="fixture-ref", institution_id="fixture-a", institution_name="Fixture A", sync_cursor="cursor")
            repo.store_plaid_access_token("fixture-ref", "fixture-legacy-value")
            legacy_token = legacy_session(repo, "owner-a")
            with repo.connect() as connection:
                connection.execute("INSERT INTO bank_sync_state(plaid_item_id,environment) VALUES (?,'production')", (item,))
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 9)
                before = {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")] for table in
                    ("budget_months", "budget_categories", "expected_bills", "payday_schedules", "payday_moves",
                     "paydays", "notification_events", "bank_sync_state", "plaid_access_tokens", "reserve_entries")}
            repo.initialize()
            repo.initialize()
            with repo.connect() as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], migrations.LATEST_VERSION)
                self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchone())
                self.assertEqual(before, {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")]
                                          for table in before})
            self.assertEqual(repo.auth_context_for_token(legacy_token)["user"]["role"], "owner")
            self.assertEqual(repo.timezone_for_household(household), "America/New_York")
            self.assertEqual(repo.get_plaid_item(item).sync_cursor, "cursor")
            self.assertEqual(repo.retrieve_plaid_access_token("fixture-ref"), "fixture-legacy-value")
            self.assertEqual(repo.get_summary(month, date(2026, 12, 18)).next_payday, date(2026, 12, 20))
            self.assertEqual(repo.get_budget_detail(month, date(2026, 12, 18))["expected_bills"][0]["id"], bill)
            self.assertTrue(repo.get_budget_detail(copied, date(2027, 1, 2))["expected_bills"][0]["budget_category_id"])

    def test_conflicting_legacy_identifiers_block_migration_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = BudgetRepository(Path(directory) / "collision.sqlite")
            with patch.object(migrations, "MIGRATIONS", migrations.MIGRATIONS[:9]):
                repo.initialize()
            legacy_household(repo, "First", [{"name": "One", "username": "Renée", "password": PASSWORD}])
            legacy_household(repo, "Second", [{"name": "Two", "username": "two", "email": "renée", "password": PASSWORD}])
            with self.assertRaisesRegex(RuntimeError, "identifiers collide"):
                repo.initialize()
            with repo.connect() as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 9)
                self.assertEqual(connection.execute("SELECT role FROM users").fetchone()[0], "spouse")

    def test_household_calendar_at_month_rollover_and_fall_dst(self):
        stamp = datetime.fromisoformat("2026-12-01T05:15:00+00:00")
        self.assertEqual(household_date_at(stamp, "America/New_York"), date(2026, 12, 1))
        self.assertEqual(household_date_at(stamp, "America/Los_Angeles"), date(2026, 11, 30))
        for hour in (5, 6):
            stamp = datetime(2026, 11, 1, hour, 30, tzinfo=timezone.utc)
            self.assertEqual(household_date_at(stamp, "America/New_York"), date(2026, 11, 1))
