"""Repeatable demo parity smoke with disposable data and forbidden outbound calls.

Run: python -m backend.smoke_demo
Extend this flow when new financial actions or bank features are introduced.
"""
from __future__ import annotations

import io
import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from backend.app.dates import household_today
from backend.app.db import BudgetRepository
from backend.app.hosted import Application


def run_smoke() -> dict:
    with tempfile.TemporaryDirectory(prefix="ledger-demo-parity-") as temporary:
        real = BudgetRepository(Path(temporary) / "synthetic-real.sqlite")
        real.initialize()
        household = real.create_household("Private sentinel", spouses=[
            {"name": "Sentinel", "username": "sentinel", "password": "synthetic-sentinel-only"}])
        real.create_budget_month(household_id=household, month=household_today().strftime("%Y-%m"))
        token = real.authenticate_local_user("sentinel", "synthetic-sentinel-only")["token"]
        app = Application(real)

        def request(method, path, payload=None, bearer=None, expected=200):
            data = json.dumps(payload or {}).encode()
            environ = {"REQUEST_METHOD": method, "PATH_INFO": path, "wsgi.input": io.BytesIO(data),
                       "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(data))}
            if bearer:
                environ["HTTP_AUTHORIZATION"] = "Bearer " + bearer
            status = []
            raw = b"".join(app(environ, lambda code, headers: status.append(int(code.split()[0]))))
            body = json.loads(raw)
            assert status == [expected], (method, path, status, body.get("message"))
            return body

        try:
            # Any accidental use of a real bank/coach transport fails this smoke.
            with patch("socket.socket.connect", side_effect=AssertionError("Demo attempted an outbound connection")), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("Demo attempted an outbound HTTP call")):
                first = request("POST", "/demo/start", bearer=token)
                demo = first["token"]
                month = first["budget_month_id"]
                baseline = real.db_path.read_bytes()

                def demo_request(method, path, payload=None, expected=200):
                    result = request(method, "/demo" + path, payload, demo, expected)
                    assert result.get("demo") is True
                    assert "Private sentinel" not in json.dumps(result)
                    return result

                detail = demo_request("GET", f"/budget-months/{month}/budget-detail")
                categories = {c["name"]: c["id"] for g in detail["groups"] for c in g["categories"]}
                assert detail["forecast_available"]
                assert detail["cash_after_bills_cents"] == 142_000
                bank = demo_request("GET", f"/budget-months/{month}/bank-status")
                repair = demo_request("POST", "/plaid/link-attempt/start", {"purpose": "repair"})
                recovered = demo_request("POST", "/plaid/link-attempt/complete", {
                    "attempt_id": repair["attempt_id"], "public_token": "demo-bank-confirmed", "link_session_id": "demo-link"})
                assert recovered["synced"] and recovered["connection_id"] == bank["connection_id"]
                demo_request("POST", "/plaid/disconnect", {"connection_id": bank["connection_id"], "confirm": True},
                             expected=400)
                demo_request("GET", "/household/management", expected=403)
                today = household_today()
                plan = {"name": "Demo temporary payday", "frequency": "weekly",
                        "starts_on": (today + timedelta(days=2)).isoformat()}
                original_date = plan["starts_on"]
                assert len(demo_request("GET", "/payday-schedules")["schedules"]) == 2
                schedule_id = demo_request("POST", "/payday-schedules", plan, expected=201)["id"]
                assert demo_request("GET", f"/budget-months/{month}/summary")["next_payday"] == original_date
                shifted = (today + timedelta(days=3)).isoformat()
                demo_request("PATCH", f"/payday-schedules/{schedule_id}/move",
                             {"original_date": original_date, "moved_to": shifted})
                assert demo_request("GET", f"/budget-months/{month}/summary")["next_payday"] == shifted
                request("GET", "/demo/payday-schedules", bearer=token, expected=401)
                request("GET", "/payday-schedules", bearer=demo, expected=401)
                for path in ("/safe-to-spend", "/coach/safe-to-spend"):
                    demo_request("POST", path, {}, expected=410)
                original = demo_request("GET", f"/budget-months/{month}/funds")["funds"]
                fund = next(f for f in original if f["name"] == "Car Repairs")
                assert all(f["balance_cents"] > 0 for f in original)
                contribution = {"budget_month_id": month, "kind": "contribution", "amount_cents": 2500,
                                "occurred_on": household_today().isoformat(), "idempotency_key": "demo-smoke-contribution"}
                demo_request("POST", f"/funds/{fund['id']}/entries", contribution)
                demo_request("POST", f"/funds/{fund['id']}/entries", contribution)
                funded = demo_request("GET", f"/budget-months/{month}/funds")["funds"]
                assert next(f for f in funded if f["id"] == fund["id"])["balance_cents"] == fund["balance_cents"] + 2500
                gifts = next(f for f in original if f["name"] == "Gifts")
                demo_request("POST", f"/funds/{fund['id']}/entries", contribution | {
                    "kind": "release", "amount_cents": 500, "idempotency_key": "demo-smoke-release"})
                demo_request("POST", f"/funds/{fund['id']}/transfer", {
                    "budget_month_id": month, "target_fund_id": gifts["id"], "amount_cents": 1000,
                    "occurred_on": household_today().isoformat(), "idempotency_key": "demo-smoke-move"})
                balances = {f["id"]: f["balance_cents"] for f in demo_request("GET", f"/budget-months/{month}/funds")["funds"]}
                assert balances[fund["id"]] == fund["balance_cents"] + 1000
                assert balances[gifts["id"]] == gifts["balance_cents"] + 1000

                def category_totals():
                    return {c["id"]: c for c in demo_request("GET", f"/budget-months/{month}/summary")["categories"]}

                totals = category_totals()
                demo_request("POST", "/spending", {"category_id": categories["Groceries"], "amount_cents": 1000,
                    "occurred_on": household_today().isoformat(), "note": "Demo cash purchase"}, expected=201)
                assert category_totals()[categories["Groceries"]]["spent_cents"] == totals[categories["Groceries"]]["spent_cents"] + 1000
                demo_request("PATCH", f"/categories/{categories['Groceries']}", {
                    "name": "Demo groceries edited", "planned_cents": totals[categories["Groceries"]]["planned_cents"] + 1000})
                demo_request("PATCH", f"/categories/{categories['Fun Money']}", {
                    "planned_cents": totals[categories["Fun Money"]]["planned_cents"] - 1000})
                assert demo_request("GET", f"/budget-months/{month}/summary")["unassigned_cents"] == 0
                next_month = (household_today().replace(day=28) + timedelta(days=4)).replace(day=1)
                new_month = (next_month.replace(day=28) + timedelta(days=4)).replace(day=1).strftime("%Y-%m")
                created = demo_request("POST", "/budget-months", {"household_id": first["household"]["id"],
                    "month": new_month, "copy_from_budget_month_id": month}, expected=201)
                copied = demo_request("GET", f"/budget-months/{created['id']}/budget-detail")
                assert "Demo groceries edited" in json.dumps(copied)
                assert len(demo_request("GET", f"/budget-months/{created['id']}/funds")["funds"]) == len(original)
                assert [(i["name"], i["planned_cents"]) for i in copied["income"]] == [
                    (i["name"], i["planned_cents"]) for i in detail["income"]]
                # Dashboard navigation uses the same activate/read routes in demo mode.
                for selected in (created["id"], month):
                    demo_request("PATCH", f"/budget-months/{selected}/activate")
                    months = demo_request("GET", "/budget-months")["budget_months"]
                    assert [m["id"] for m in months if m["is_active"]] == [selected]
                assert len([m for m in months if m["month"] == new_month]) == 1

                # Advisory coach output may suggest a change but never applies it.
                before_advice = category_totals()
                advice = demo_request("POST", "/coach/budget-change-suggestion", {"budget_month_id": month,
                    "amount_cents": 500, "from_category_id": categories["Fun Money"],
                    "to_category_id": categories["Groceries"], "purpose": "A larger grocery trip"})
                assert advice["coach"]["proposed_budget_change"]["status"] == "draft_only"
                assert category_totals() == before_advice
                status = demo_request("GET", f"/budget-months/{month}/bank-status")
                automatic = demo_request("POST", f"/budget-months/{month}/bank-sync")
                assert automatic["success"] and not automatic["synced"]
                automatic = demo_request("POST", f"/budget-months/{month}/bank-sync", {"force": True})
                assert automatic["success"] and automatic["synced"]
                item = status["connection_id"]
                for kind in ("balance", "transaction"):
                    outcome = demo_request("POST", "/plaid/sync", {"plaid_item_id": item, "sync_type": kind})
                    assert outcome["success"]
                transactions = demo_request("GET", f"/budget-months/{month}/transactions")["transactions"]
                outcome = demo_request("POST", "/plaid/sync", {"plaid_item_id": item, "sync_type": "transaction"})
                assert outcome["inserted_transactions"] == 0
                assert len(demo_request("GET", f"/budget-months/{month}/transactions")["transactions"]) == len(transactions)
                queue = demo_request("GET", f"/budget-months/{month}/transaction-review-queue")["transactions"]
                assert queue, "Sync must supply transactions to demonstrate ordinary review"
                assert demo_request("GET", f"/budget-months/{month}/bank-status")["unreviewed_spending"] > 0
                for txn in queue:
                    if txn["transaction"]["merchant_name"] == "Willow Home Goods":
                        demo_request("PATCH", f"/transactions/{txn['transaction']['id']}/split", {"splits": [
                            {"category_id": categories["Groceries"], "amount_cents": 1000},
                            {"category_id": categories["Household Supplies"], "amount_cents": 1399}], "reviewed": True})
                    else:
                        demo_request("PATCH", f"/transactions/{txn['transaction']['id']}/category",
                                     {"category_id": categories["Groceries"], "reviewed": True})
                demo_request("POST", "/merchant-category-rules", {"category_id": categories["Household Supplies"],
                    "merchant_match_text": "Willow Home Goods", "apply_to_existing_unreviewed": False}, expected=201)
                # Reapplying a recorded refund and ignoring an internal transfer
                # must preserve totals; the original seed covers their history.
                before_corrections = category_totals()
                refund = next(t["transaction"] for t in transactions if t["transaction"]["name"] == "Oak Street Auto Refund")
                demo_request("POST", f"/transactions/{refund['id']}/refund", {"category_id": fund["category_id"]})
                transfer = next(t["transaction"] for t in transactions if t["transaction"]["name"] == "Transfer to Bills Checking")
                demo_request("PATCH", f"/transactions/{transfer['id']}/ignore", {"ignored": True, "reason": "Internal transfer"})
                assert category_totals() == before_corrections
                status = demo_request("GET", f"/budget-months/{month}/bank-status")
                assert status["unreviewed_spending"] == 0
                demo_request("POST", f"/budget-months/{month}/bank-reconciliation", {"revision": status["revision"]})
                assert demo_request("GET", f"/budget-months/{month}/summary")["forecast_available"]
                demo_request("POST", "/plaid/refresh", {"plaid_item_id": item})
                link = demo_request("POST", "/plaid/link-token", expected=201)
                assert link["link_token"] == "demo-bank-link"
                demo_request("POST", "/plaid/exchange-public-token", {"budget_month_id": month,
                    "public_token": "demo-bank-confirmed"}, expected=201)
                demo_request("GET", "/settings/account")
                demo_request("GET", "/app/diagnostics")
                notifications = demo_request("GET", f"/budget-months/{month}/notifications")["notifications"]
                assert notifications
                demo_request("PATCH", f"/notifications/{notifications[0]['id']}/read")
                rules = demo_request("GET", "/merchant-category-rules")["rules"]
                assert any(r["merchant_match_text"] == "willow home goods" for r in rules)
                paycheck = next(t for t in transactions if t["transaction"]["name"] == "Cedar Workshop Payroll")
                paycheck_id = paycheck["transaction"]["id"]
                income_id = paycheck["income_id"]
                assert income_id is not None
                demo_request("PATCH", f"/transactions/{paycheck_id}/income", {"income_id": income_id, "budget_month_id": month, "amount_cents": 200_000})
                assert next(i for i in demo_request("GET", f"/budget-months/{month}/budget-detail")["income"] if i["id"] == income_id)["received_cents"] == 200_000
                for target in (created["id"], month):
                    preview = demo_request("PATCH", f"/transactions/{paycheck_id}/budget-month", {"budget_month_id": target, "preview": True})
                    assert preview["can_move"]
                    demo_request("PATCH", f"/transactions/{paycheck_id}/budget-month", {"budget_month_id": target, "revision": preview["revision"]})
                demo_request("PATCH", f"/transactions/{paycheck_id}/income", {"budget_month_id": month, "amount_cents": 200_000, "new_income": {"name": "Demo linked income", "kind": "main", "planned_cents": 200_000}})
                linked = demo_request("GET", f"/transactions/{paycheck_id}")
                assert linked["income_name"] == "Demo linked income"
                assert linked["transaction"]["occurred_on"] == paycheck["transaction"]["occurred_on"]
                bill_id = demo_request("POST", "/expected-bills", {
                    "budget_month_id": month, "name": "Demo renewal", "amount_cents": 20_000,
                    "due_on": household_today().isoformat(), "budget_category_id": categories["Health"],
                }, expected=201)["id"]
                payment = next(item["transaction"]["id"] for item in transactions
                               if item["transaction"]["name"] == "Lantern Kitchen")
                demo_request("PATCH", f"/transactions/{payment}/category", {"category_id": categories["Health"]})
                match_path = f"/transactions/{payment}/bill-budget"
                offer = demo_request("PATCH", match_path)["offer"]
                assert offer["bill_id"] == bill_id and offer["expense_cents"] == 19_600
                saved = demo_request("GET", f"/budget-months/{month}/budget-detail")
                assert next(b["amount_cents"] for b in saved["expected_bills"] if b["id"] == bill_id) == 20_000
                request("PATCH", match_path, {"confirmed": offer}, bearer=demo, expected=401)
                demo_request("PATCH", match_path, {"confirmed": offer})
                saved = demo_request("GET", f"/budget-months/{month}/budget-detail")
                assert next(b["amount_cents"] for b in saved["expected_bills"] if b["id"] == bill_id) == 19_600
                assert next(c["planned_cents"] for g in saved["groups"] for c in g["categories"]
                            if c["id"] == categories["Health"]) == 19_600
                demo_request("POST", "/exit")
                request("GET", "/demo/budget-months", bearer=demo, expected=401)
                assert real.db_path.read_bytes() == baseline, "Demo operations changed the real database"
                fresh = request("POST", "/demo/start", bearer=token)
                assert fresh["token"] != demo
                fresh_detail = request("GET", f"/demo/budget-months/{month}/budget-detail", bearer=fresh["token"])
                assert "Demo groceries edited" not in json.dumps(fresh_detail)
                assert "Demo linked income" not in json.dumps(fresh_detail)
                assert "Demo renewal" not in json.dumps(fresh_detail)
                assert fresh_detail["income"][0]["received_cents"] == 200_000
                fresh_months = request("GET", "/demo/budget-months", bearer=fresh["token"])["budget_months"]
                assert not any(m["month"] == new_month for m in fresh_months)
                assert [m["id"] for m in fresh_months if m["is_active"]] == [month]
                fresh_funds = request("GET", f"/demo/budget-months/{month}/funds", bearer=fresh["token"])["funds"]
                assert next(f for f in fresh_funds if f["id"] == fund["id"])["balance_cents"] == fund["balance_cents"]
                fresh_schedules = request("GET", "/demo/payday-schedules", bearer=fresh["token"])
                assert len(fresh_schedules["schedules"]) == 2
                assert not any(item["name"] == plan["name"] for item in fresh_schedules["schedules"])
                request("POST", "/demo/exit", bearer=fresh["token"])
                request("GET", "/budget-months", bearer=token)
                return {"ok": True, "funded_funds": len(original), "reviewed_new_transactions": len(queue),
                        "synthetic_bank_repair_and_reserve_protection": True,
                        "real_database_unchanged": True, "outbound_calls": 0,
                        "fresh_reentry": True, "dashboard_forecast_and_retired_check": True,
                        "fund_contribute_release_move": True, "transaction_month_move_and_income": True, "budget_edit_copy_manual_spending": True,
                        "transaction_split_refund_ignore_rules": True, "coach_advisory_only": True,
                        "notifications": True, "household_payday_schedules": True}
        finally:
            app.demo_manager.close()


if __name__ == "__main__":
    print(json.dumps(run_smoke(), indent=2))
