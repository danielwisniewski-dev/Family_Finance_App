"""Single household bank slot and session-bound Link attempts."""
from contextlib import contextmanager
import secrets
import threading
import time

from .households import active_member, audit
from .plaid import PlaidIntegrationError


class HouseholdBankLocks:
    """Serialize one household's provider operations without sharing its wait with others."""
    def __init__(self):
        self.guard = threading.Lock()
        self.locks = {}

    @contextmanager
    def hold(self, household_id):
        with self.guard:
            lock, users = self.locks.get(household_id, (threading.RLock(), 0))
            self.locks[household_id] = (lock, users + 1)
        try:
            with lock:
                yield
        finally:
            with self.guard:
                _, users = self.locks[household_id]
                if users == 1:
                    del self.locks[household_id]
                else:
                    self.locks[household_id] = (lock, users - 1)


def authorized_session(connection, auth):
    active_member(connection, auth["household_id"], auth["user_id"], owner=True)
    if not connection.execute("SELECT 1 FROM auth_sessions WHERE id=? AND user_id=? AND expires_at>?",
                              (auth["session_id"], auth["user_id"], int(time.time()))).fetchone():
        raise PermissionError("Sign in again to manage the bank connection")


def active_item(connection, household_id):
    return connection.execute("SELECT * FROM plaid_items WHERE household_id=? AND status<>'disconnected'",
                              (household_id,)).fetchone()


def approved_connection(repository, household):
    return (repository.settings.new_bank_links_enabled
            and household["approved_institution_id"] in repository.settings.approved_institutions)


class BankLifecycleMixin:
    environment = "production"

    def start_bank_link(self, auth, purpose):
        if purpose not in ("connect", "repair"):
            raise ValueError("Choose a bank connection action")
        household_id = auth["household_id"]
        now = int(time.time())
        attempt = secrets.token_urlsafe(24)
        with self.bank_locks.hold(household_id):
            with self.repository.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                authorized_session(connection, auth)
                item = active_item(connection, household_id)
                household = connection.execute("SELECT * FROM households WHERE id=?", (household_id,)).fetchone()
                if purpose == "connect" and (item or not approved_connection(self.repository, household)):
                    raise PermissionError("New bank connections are unavailable for this household")
                if purpose == "repair" and (not item or item["disconnect_started_at"] or item["recovery_hold"]):
                    raise PermissionError("There is no bank connection available to reconnect")
                if household["active_budget_month_id"] is None:
                    raise ValueError("Choose a budget month before connecting your bank")
                connection.execute("""UPDATE bank_link_attempts SET state='cancelled',sealed_link_token=NULL
                    WHERE household_id=? AND state='started' AND expires_at<=?
                    AND (purpose='repair' OR sealed_link_token IS NULL)""", (household_id, now))
                existing = connection.execute("""SELECT * FROM bank_link_attempts
                    WHERE household_id=? AND state IN ('started','exchanging')""", (household_id,)).fetchone()
                if existing:
                    if (existing["state"] == "started" and existing["expires_at"] > now
                            and existing["session_id"] == auth["session_id"]
                            and existing["purpose"] == purpose and existing["sealed_link_token"]):
                        return {"attempt_id": existing["id"], "purpose": purpose, "expires_at": existing["expires_at"],
                                "link_token": self.repository.token_box.open(existing["sealed_link_token"])}
                    raise PermissionError("A bank authorization is already in progress. Finish it or contact private support.")
                item_id = item["id"] if item else None
                institution_id = (item["expected_institution_id"] if item else household["approved_institution_id"])
                connection.execute("""INSERT INTO bank_link_attempts
                    (id,household_id,user_id,session_id,purpose,environment,item_id,institution_id,state,expires_at)
                    VALUES (?,?,?,?,?,?,?,?,'started',?)""", (attempt, household_id, auth["user_id"],
                    auth["session_id"], purpose, self.environment, item_id, institution_id, now + 1200))
            try:
                access_token = self.token_store.retrieve(item["access_token_ref"]) if item else None
                token = self.client.link_token(household_id, access_token)
                with self.repository.connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    authorized_session(connection, auth)
                    connection.execute("UPDATE bank_link_attempts SET sealed_link_token=? WHERE id=? AND state='started'",
                                       (self.repository.token_box.seal(token.link_token), attempt))
            except Exception:
                with self.repository.connect() as connection:
                    connection.execute("UPDATE bank_link_attempts SET state='cancelled' WHERE id=? AND state='started'",
                                       (attempt,))
                raise
            return {"attempt_id": attempt, "purpose": purpose, "expires_at": now + 1200, "link_token": token.link_token}

    def _bound_attempt(self, connection, auth, identifier):
        authorized_session(connection, auth)
        row = connection.execute("""SELECT * FROM bank_link_attempts WHERE id=? AND household_id=?
            AND user_id=? AND session_id=? AND environment=?""", (identifier, auth["household_id"],
            auth["user_id"], auth["session_id"], self.environment)).fetchone()
        if row is None:
            raise LookupError("Bank authorization not found")
        return row

    def cancel_bank_link(self, auth, identifier):
        with self.bank_locks.hold(auth["household_id"]):
            with self.repository.connect() as connection:
                attempt = self._bound_attempt(connection, auth, identifier)
            if attempt["state"] == "exchanging":
                raise PermissionError("The bank result needs private support before another link can start")
            if attempt["state"] == "started" and attempt["purpose"] == "connect" and attempt["sealed_link_token"]:
                token = self.repository.token_box.open(attempt["sealed_link_token"])
                if not self.client.abandoned_link_can_release(token):
                    raise PermissionError("A bank result may still be pending. Check the result or contact private support.")
            with self.repository.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._bound_attempt(connection, auth, identifier)
                connection.execute("""UPDATE bank_link_attempts SET state='cancelled',sealed_link_token=NULL
                    WHERE id=? AND state='started'""", (identifier,))
        return {"ok": True}

    def complete_bank_link(self, auth, identifier, public_token, link_session_id):
        household_id = auth["household_id"]
        with self.bank_locks.hold(household_id):
            with self.repository.connect() as connection:
                attempt = self._bound_attempt(connection, auth, identifier)
                if attempt["state"] == "complete":
                    return {"connection_id": attempt["item_id"]}
                if attempt["state"] != "started" or attempt["expires_at"] <= int(time.time()) or not attempt["sealed_link_token"]:
                    raise PermissionError("This bank authorization cannot be completed. Check its status in Settings.")
            link_token = self.repository.token_box.open(attempt["sealed_link_token"])
            try:
                institution_name = self.client.verify_link_result(link_token, link_session_id,
                    public_token, attempt["purpose"], attempt["institution_id"])
            except PlaidIntegrationError as exc:
                if exc.code == "UNAPPROVED_LINK_HANDOFF":
                    with self.repository.connect() as connection:
                        connection.execute("""UPDATE bank_link_attempts SET state='exchanging'
                            WHERE id=? AND state='started'""", (identifier,))
                raise
            with self.repository.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                attempt = self._bound_attempt(connection, auth, identifier)
                household = connection.execute("SELECT * FROM households WHERE id=?", (household_id,)).fetchone()
                item = active_item(connection, household_id)
                if (attempt["state"] != "started" or attempt["expires_at"] <= int(time.time())
                        or (attempt["purpose"] == "connect" and (item
                            or not approved_connection(self.repository, household)
                            or attempt["institution_id"] != household["approved_institution_id"]))
                        or (attempt["purpose"] == "repair" and
                            (not item or item["id"] != attempt["item_id"] or item["disconnect_started_at"]
                             or item["recovery_hold"]))):
                    raise PermissionError("The bank authorization no longer matches this connection")
                if attempt["purpose"] == "connect":
                    connection.execute("UPDATE bank_link_attempts SET state='exchanging' WHERE id=?", (identifier,))
            if attempt["purpose"] == "connect":
                # If exchange has an uncertain outcome, retain the reservation. Only a
                # verified provider disposition lets support free the bank slot.
                item_id = self._exchange_and_store(household_id, public_token,
                    institution_id=attempt["institution_id"], institution_name=institution_name,
                    attempt_id=identifier, actor=auth["user_id"], auth=auth)
                with self.repository.connect() as connection:
                    authorized_session(connection, auth)
            else:
                item_id = attempt["item_id"]
                with self.repository.connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    self._bound_attempt(connection, auth, identifier)
                    connection.execute("""UPDATE bank_link_attempts SET state='complete',sealed_link_token=NULL
                        WHERE id=?""", (identifier,))
                    connection.execute("UPDATE plaid_items SET authorized_by_user_id=? WHERE id=?",
                                       (auth["user_id"], item_id))
                    audit(connection, "bank_repaired", household=household_id, actor=auth["user_id"], subject=item_id)
            balances = self.sync_balances(item_id)
            transactions = self.sync_transactions(item_id) if balances.success else None
            return {"connection_id": item_id, "synced": bool(transactions and transactions.success)}

    def disconnect_bank(self, auth, item_id):
        from .funds import fund_rows
        household_id = auth["household_id"]
        with self.bank_locks.hold(household_id):
            with self.repository.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                authorized_session(connection, auth)
                item = connection.execute("SELECT * FROM plaid_items WHERE id=? AND household_id=?",
                                          (item_id, household_id)).fetchone()
                if item is None:
                    raise LookupError("Bank connection not found")
                if item["status"] == "disconnected":
                    return {"ok": True}
                if not item["disconnect_started_at"]:
                    month = connection.execute("SELECT active_budget_month_id FROM households WHERE id=?",
                                               (household_id,)).fetchone()[0]
                    accounts = {row[0] for row in connection.execute(
                        "SELECT id FROM cash_accounts WHERE plaid_item_id=?", (item_id,))}
                    pending_reserves = dict(connection.execute("""SELECT c.reserve_fund_id,SUM(x.amount_cents)
                        FROM transaction_category_assignments x JOIN budget_categories c ON c.id=x.budget_category_id
                        JOIN account_transactions t ON t.id=x.transaction_id JOIN cash_accounts a ON a.id=t.cash_account_id
                        WHERE a.plaid_item_id=? AND t.pending=1 AND t.ignored=0 AND x.active=1
                            AND c.reserve_fund_id IS NOT NULL GROUP BY c.reserve_fund_id""", (item_id,)))
                    if month and any(fund["backing_account_id"] in accounts
                                     and fund["balance_cents"] + pending_reserves.get(fund["id"], 0) > 0
                                     for fund in fund_rows(connection, household_id, month)):
                        raise ValueError("Review pending transactions and release reserves backed by this bank before disconnecting")
                    connection.execute("UPDATE plaid_items SET disconnect_started_at=CURRENT_TIMESTAMP WHERE id=?",
                                       (item_id,))
                    connection.execute("""UPDATE bank_link_attempts SET state='cancelled',sealed_link_token=NULL
                        WHERE household_id=? AND state='started'""", (household_id,))
                    connection.execute("""UPDATE cash_accounts SET included_in_cash_reality=0,last_balance_synced_at=NULL
                        WHERE plaid_item_id=?""", (item_id,))
                    audit(connection, "bank_disconnect_started", household=household_id,
                          actor=auth["user_id"], subject=item_id)
            token = self.token_store.retrieve(item["access_token_ref"])
            try:
                result = self.client._request("/item/remove", {"access_token": token})
                if not isinstance(result.get("request_id"), str) or not result["request_id"]:
                    raise PlaidIntegrationError("Bank removal has not been confirmed. Retry Disconnect.")
            except PlaidIntegrationError as exc:
                if exc.code != "ITEM_NOT_FOUND":
                    raise
            with self.repository.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("""UPDATE plaid_items SET status='disconnected',disconnected_at=CURRENT_TIMESTAMP,
                    recovery_hold=0 WHERE id=?""", (item_id,))
                self.repository.retire_disconnected_pending(connection, item_id)
                connection.execute("DELETE FROM plaid_access_tokens WHERE token_ref=?", (item["access_token_ref"],))
                audit(connection, "bank_disconnected", household=household_id, actor=auth["user_id"], subject=item_id)
        return {"ok": True}
