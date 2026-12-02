from __future__ import annotations

import json
import sqlite3
import calendar
import re
import time
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Iterator

from .auth import hash_password, hash_session_token, new_session_token, verify_password
from .migrations import migrate
from .funds import FundRepositoryMixin, cash_context, fund_rows
from .dates import default_timezone, household_today
from .households import HouseholdRepositoryMixin
from .payday_schedules import PaydayScheduleRepositoryMixin, household_schedules
from .security import RateLimitError, RuntimeSettings, attempt_key
from .domain import (
    AccountLine,
    BudgetSummary,
    CategoryLine,
    ExpectedBill,
    IncomeLine,
    MerchantRule,
    NotificationEvent,
    PlaidItemLine,
    TransactionCategoryAssignment,
    TransactionDetail,
    TransactionLine,
    TransactionUpsertResult,
    summarize_budget,
)


FORBIDDEN_METADATA_TERMS = (
    "access_token",
    "access_token_ref",
    "token_ref",
    "api_key",
    "api key",
    "openai_api_key",
    "openai api key",
    "secret",
    "raw_provider",
    "provider_error",
    "plaid_token",
)

DUMMY_PASSWORD_HASH = hash_password(new_session_token())
UNCHANGED = object()


class BudgetRepository(HouseholdRepositoryMixin, FundRepositoryMixin, PaydayScheduleRepositoryMixin):
    def __init__(self, db_path: str | Path, settings: RuntimeSettings | None = None):
        self.db_path = Path(db_path)
        self.settings = settings or RuntimeSettings()
        self.token_box = self.settings.token_box()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.db_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            migrate(connection, before_commit=self._validate_encrypted_storage)

    def _validate_encrypted_storage(self, connection):
        check = connection.execute("SELECT sealed_value FROM app_secret_checks WHERE name='encryption-key-v1'").fetchone()
        if check is not None:
            from .security import SecretError
            if not self.token_box or self.token_box.open(check[0]) != "family-finance-key-check-v1":
                raise SecretError("The database requires its original encryption key")
        if self.token_box:
            for row in connection.execute("SELECT access_token FROM plaid_access_tokens"):
                self.token_box.open(row[0])
            if connection.execute("PRAGMA user_version").fetchone()[0] >= 11:
                for row in connection.execute("SELECT sealed_link_token FROM bank_link_attempts WHERE sealed_link_token IS NOT NULL"):
                    self.token_box.open(row[0])
            if check is None:
                connection.execute("INSERT INTO app_secret_checks(name,sealed_value) VALUES (?,?)",
                                   ("encryption-key-v1", self.token_box.seal("family-finance-key-check-v1")))

    def consume_auth_attempt(self, identity: str, *, limit: int = 10, window: int = 300) -> None:
        now = int(time.time())
        key = attempt_key(identity)
        limited = False
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM auth_attempts WHERE resets_at <= ?", (now,))
            row = connection.execute("SELECT attempts FROM auth_attempts WHERE bucket = ?", (key,)).fetchone()
            if row is not None and row[0] >= limit:
                limited = True
            else:
                connection.execute("""INSERT INTO auth_attempts(bucket,attempts,resets_at) VALUES (?,1,?)
                    ON CONFLICT(bucket) DO UPDATE SET attempts=attempts+1""", (key, now + window))
        if limited:
            raise RateLimitError("Too many attempts. Please wait a few minutes and try again.")

    def revoke_session(self, token: str) -> None:
        with self.connect() as connection:
            connection.execute("""UPDATE bank_link_attempts SET state='cancelled',sealed_link_token=NULL
                WHERE state='started' AND session_id=(SELECT id FROM auth_sessions WHERE token_hash=?)
                AND (purpose='repair' OR sealed_link_token IS NULL)""",
                (hash_session_token(token),))
            connection.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (hash_session_token(token),))

    def create_household(self, name: str, spouses: Iterable[dict[str, str]] = ()) -> int:
        with self.connect() as connection:
            household_id = insert_and_return_id(connection, "INSERT INTO households(name,timezone) VALUES (?,?)", (name, default_timezone()))
            for spouse in spouses:
                password_hash = spouse.get("password_hash")
                if password_hash is None and spouse.get("password"):
                    password_hash = hash_password(spouse["password"])
                connection.execute(
                    """
                    INSERT INTO users(household_id, name, username, email, password_hash, role)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        household_id,
                        spouse["name"],
                        normalize_login(spouse.get("username")),
                        normalize_login(spouse.get("email")),
                        password_hash,
                        spouse.get("role", "owner"),
                    ),
                )
            return household_id

    def create_local_user(
        self,
        *,
        household_id: int,
        name: str,
        username: str,
        email: str | None,
        password: str,
        role: str = "owner",
    ) -> int:
        with self.connect() as connection:
            self._require_household(connection, household_id)
            return insert_and_return_id(
                connection,
                """
                INSERT INTO users(household_id, name, username, email, password_hash, role)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    household_id,
                    name,
                    require_login_value(username, "username"),
                    normalize_login(email),
                    hash_password(password),
                    role,
                ),
            )

    def authenticate_local_user(self, login: str, password: str) -> dict[str, Any] | None:
        cleaned = require_login_value(login, "login")
        if len(cleaned) > 254 or not isinstance(password, str) or len(password) > 1024:
            return None
        self.consume_auth_attempt("login-global", limit=60, window=60)
        self.consume_auth_attempt("login:" + cleaned)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                """
                SELECT
                    u.*,
                    h.name AS household_name, h.timezone
                FROM users u
                JOIN households h ON h.id = u.household_id
                JOIN login_identifiers i ON i.user_id=u.id
                WHERE i.identifier=? AND u.removed_at IS NULL AND h.closed_at IS NULL AND h.recovery_hold=0
                """,
                (cleaned,),
            ).fetchall()
            if len(rows) != 1:
                verify_password(password, DUMMY_PASSWORD_HASH)
                return None
            row = rows[0]
            if not verify_password(password, row["password_hash"]):
                return None
            return self._new_login_session(connection, row)

    def _new_login_session(self, connection, row):
        token = new_session_token()
        now = int(time.time())
        expires_at = now + self.settings.session_seconds
        connection.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (now,))
        connection.execute("INSERT INTO auth_sessions(user_id,token_hash,expires_at) VALUES (?,?,?)",
                           (row["id"], hash_session_token(token), expires_at))
        return {"token": token, "expires_at": expires_at, "user": safe_user_from_row(row),
                "household": safe_household_from_user_row(row)}

    def timezone_for_household(self, household_id):
        with self.connect() as connection:
            row = connection.execute("SELECT timezone FROM households WHERE id=?", (household_id,)).fetchone()
        if row is None:
            raise LookupError("Household not found")
        return row["timezone"]

    def auth_context_for_token(self, token: str) -> dict[str, Any] | None:
        token = (token or "").strip()
        if not token or len(token) > 256:
            return None
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT
                    u.*,
                    h.name AS household_name, h.timezone, s.id AS session_id
                FROM auth_sessions s
                JOIN users u ON u.id = s.user_id
                JOIN households h ON h.id = u.household_id
                WHERE s.token_hash = ? AND s.expires_at > ? AND u.removed_at IS NULL AND h.closed_at IS NULL
                    AND h.recovery_hold=0
                """,
                (hash_session_token(token), int(time.time())),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE auth_sessions SET last_used_at = CURRENT_TIMESTAMP WHERE token_hash = ?",
                (hash_session_token(token),),
            )
            return {
                "user_id": int(row["id"]),
                "session_id": int(row["session_id"]),
                "household_id": int(row["household_id"]),
                "user": safe_user_from_row(row),
                "household": safe_household_from_user_row(row),
            }

    def setup_status(self, auth_context: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.connect() as connection:
            household_count = int(connection.execute("SELECT COUNT(*) AS count FROM households").fetchone()["count"])
            user_count = int(connection.execute("SELECT COUNT(*) AS count FROM users").fetchone()["count"])
        payload: dict[str, Any] = {
            "initialized": household_count > 0 or user_count > 0,
            "household_exists": household_count > 0,
            "users_exist": user_count > 0,
            "can_initialize": household_count == 0 and user_count == 0,
        }
        if auth_context is not None:
            payload["current_user"] = auth_context["user"]
            payload["current_household"] = auth_context["household"]
        return payload

    def app_diagnostics(self, auth_context: dict[str, Any]) -> dict[str, Any]:
        household_id = int(auth_context["household_id"])
        checks: list[dict[str, object]] = []
        with self.connect() as connection:
            setup = self.setup_status()
            household = connection.execute(
                "SELECT active_budget_month_id FROM households WHERE id = ?",
                (household_id,),
            ).fetchone()
            active_budget_month_id = household["active_budget_month_id"] if household is not None else None
            month_count = int(
                connection.execute(
                    "SELECT COUNT(*) AS count FROM budget_months WHERE household_id = ?",
                    (household_id,),
                ).fetchone()["count"]
            )
            active_category_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM budget_categories c
                    JOIN budget_groups g ON g.id = c.budget_group_id
                    JOIN budget_months b ON b.id = g.budget_month_id
                    WHERE b.id = ?
                        AND b.household_id = ?
                        AND g.archived = 0
                        AND c.archived = 0
                    """,
                    (active_budget_month_id, household_id),
                ).fetchone()["count"]
            ) if active_budget_month_id is not None else 0
            split_mismatch_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM (
                        SELECT t.id
                        FROM account_transactions t
                        JOIN cash_accounts a ON a.id = t.cash_account_id
                        JOIN budget_months b ON b.id = a.budget_month_id
                        JOIN transaction_category_assignments assn
                            ON assn.transaction_id = t.id
                            AND assn.active = 1
                            AND assn.source = 'split'
                        WHERE b.household_id = ?
                        GROUP BY t.id, t.amount_cents
                        HAVING SUM(assn.amount_cents) != ABS(t.amount_cents)
                    )
                    """,
                    (household_id,),
                ).fetchone()["count"]
            )
            ignored_assignment_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM transaction_category_assignments assn
                    JOIN account_transactions t ON t.id = assn.transaction_id
                    JOIN cash_accounts a ON a.id = t.cash_account_id
                    JOIN budget_months b ON b.id = a.budget_month_id
                    WHERE b.household_id = ?
                        AND t.ignored = 1
                        AND assn.active = 1
                    """,
                    (household_id,),
                ).fetchone()["count"]
            )
            non_outflow_assignment_count = int(connection.execute(
                """SELECT COUNT(DISTINCT t.id) AS count
                   FROM account_transactions t
                   JOIN cash_accounts a ON a.id = t.cash_account_id
                   JOIN budget_months b ON b.id = a.budget_month_id
                   JOIN transaction_category_assignments assn ON assn.transaction_id = t.id
                   WHERE b.household_id = ? AND t.amount_cents >= 0 AND t.ignored = 0 AND assn.active = 1""",
                (household_id,),
            ).fetchone()["count"])
            archived_rule_count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM merchant_category_rules r
                    JOIN budget_categories c ON c.id = r.budget_category_id
                    JOIN budget_groups g ON g.id = c.budget_group_id
                    WHERE r.household_id = ?
                        AND r.active = 1
                        AND (c.archived = 1 OR g.archived = 1)
                    """,
                    (household_id,),
                ).fetchone()["count"]
            )
        checks.append(diagnostic_check("budget_month_exists", month_count > 0, "Budget month exists.", "No budget month exists yet.", month_count))
        checks.append(diagnostic_check(
            "active_categories_available",
            active_budget_month_id is not None and active_category_count > 0,
            "Active budget month has active categories.",
            "No active budget month/categories are ready for daily use.",
            active_category_count,
        ))
        checks.append(diagnostic_check("split_totals_match", split_mismatch_count == 0, "Transaction splits total correctly.", "One or more transaction splits do not total the transaction amount.", split_mismatch_count))
        checks.append(diagnostic_check("ignored_transactions_not_counted", ignored_assignment_count == 0, "Ignored transactions have no active budget assignments.", "Ignored transactions still have active budget assignments.", ignored_assignment_count))
        checks.append(diagnostic_check("only_outflows_assigned", non_outflow_assignment_count == 0, "Spending categories contain only outgoing transactions.", "Review incoming or zero-value transactions with legacy spending assignments; budget totals may be overstated.", non_outflow_assignment_count))
        checks.append(diagnostic_check("archived_categories_unused", archived_rule_count == 0, "No active merchant rules target archived categories; historical assignments are preserved.", "Active merchant rules still target archived categories.", archived_rule_count))
        return {
            "backend_reachable": True,
            "database_initialized": setup["initialized"],
            "plaid_mode": "production" if self.settings.plaid_enabled else "disabled" if self.settings.hosted else "sandbox",
            "plaid_sandbox_only": not self.settings.plaid_enabled,
            "current_user": auth_context["user"],
            "current_household": auth_context["household"],
            "active_budget_month_id": active_budget_month_id,
            "integrity": {
                "ok": all(bool(check["ok"]) for check in checks),
                "checks": checks,
            },
        }


    def initialize_private_household(self, *, household_name: str, users: Iterable[dict[str, str]]) -> dict[str, Any]:
        household_name = clean_required_text(household_name, "household_name")
        cleaned_users = [clean_setup_user(user) for user in users]
        if self.settings.hosted:
            if len(cleaned_users) != 2:
                raise ValueError("Private beta setup requires exactly two household users")
            if any(len(user["password"]) < 12 for user in cleaned_users):
                raise ValueError("Use passwords with at least 12 characters")
        if not cleaned_users:
            raise ValueError("At least one local user is required")
        login_identifiers: set[str] = set()
        for user in cleaned_users:
            identifiers = {value for value in (user["username"], user["email"]) if value}
            if login_identifiers.intersection(identifiers):
                raise ValueError("Each username and email must identify only one user")
            login_identifiers.update(identifiers)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            household_count = int(connection.execute("SELECT COUNT(*) AS count FROM households").fetchone()["count"])
            user_count = int(connection.execute("SELECT COUNT(*) AS count FROM users").fetchone()["count"])
            if household_count > 0 or user_count > 0:
                raise PermissionError("Setup is only available before the app is initialized")
            household_id = insert_and_return_id(connection, "INSERT INTO households(name,timezone) VALUES (?,?)", (household_name, default_timezone()))
            user_rows: list[sqlite3.Row] = []
            for user in cleaned_users:
                user_id = insert_and_return_id(
                    connection,
                    """
                    INSERT INTO users(household_id, name, username, email, password_hash, role)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        household_id,
                        user["name"],
                        user["username"],
                        user["email"],
                        hash_password(user["password"]),
                        "owner",
                    ),
                )
                user_rows.append(connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())
            household_row = connection.execute("SELECT * FROM households WHERE id = ?", (household_id,)).fetchone()
            self._insert_notification_event(
                connection,
                household_id=household_id,
                budget_month_id=None,
                event_type="household_initialized",
                actor_user_id=int(user_rows[0]["id"]),
                affected_entity_type="household",
                affected_entity_id=household_id,
                title="Household initialized",
                message=f"{household_name} was initialized for private local use.",
                severity="important",
                metadata={"household_id": household_id, "user_count": len(user_rows)},
            )
        return {
            "household": safe_household_from_household_row(household_row),
            "users": [safe_user_from_row(row) for row in user_rows],
        }

    def account_settings_summary(self, user_id: int) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT
                    u.*,
                    h.name AS household_name, h.timezone
                FROM users u
                JOIN households h ON h.id = u.household_id
                WHERE u.id = ?
                """,
                (user_id,),
            ).fetchone()
            if row is None:
                raise LookupError("User not found")
            active = connection.execute(
                "SELECT active_budget_month_id FROM households WHERE id = ?",
                (row["household_id"],),
            ).fetchone()
        summary = {
            "user": safe_user_from_row(row),
            "household": safe_household_from_user_row(row),
            "active_budget_month_id": active["active_budget_month_id"] if active is not None else None,
        }
        return summary

    def update_user_display_name(self, *, user_id: int, display_name: str) -> dict[str, Any]:
        display_name = clean_required_text(display_name, "display_name")
        with self.connect() as connection:
            before = connection.execute(
                """
                SELECT
                    u.*,
                    h.name AS household_name, h.timezone
                FROM users u
                JOIN households h ON h.id = u.household_id
                WHERE u.id = ?
                """,
                (user_id,),
            ).fetchone()
            if before is None:
                raise LookupError("User not found")
            connection.execute("UPDATE users SET name = ? WHERE id = ?", (display_name, user_id))
            after = connection.execute(
                """
                SELECT
                    u.*,
                    h.name AS household_name, h.timezone
                FROM users u
                JOIN households h ON h.id = u.household_id
                WHERE u.id = ?
                """,
                (user_id,),
            ).fetchone()
            self._insert_notification_event(
                connection,
                household_id=int(before["household_id"]),
                budget_month_id=None,
                event_type="user_display_name_changed",
                actor_user_id=user_id,
                affected_entity_type="user",
                affected_entity_id=user_id,
                title="Display name changed",
                message=f"{display_name} updated their display name.",
                severity="info",
                metadata={"user_id": user_id},
            )
        return safe_user_from_row(after)

    def change_user_password(self, *, user_id: int, current_password: str, new_password: str) -> None:
        if not current_password:
            raise PermissionError("Current password is required")
        validate_local_password(new_password, "new_password")
        if self.settings.hosted and len(new_password) < 12:
            raise ValueError("Use a password with at least 12 characters")
        self.consume_auth_attempt("password:" + str(user_id))
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise LookupError("User not found")
            if not verify_password(current_password, row["password_hash"]):
                raise PermissionError("Current password is incorrect")
            connection.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (hash_password(new_password), user_id),
            )
            self._revoke_member_access(connection, user_id)
            self._insert_notification_event(
                connection,
                household_id=int(row["household_id"]),
                budget_month_id=None,
                event_type="password_changed",
                actor_user_id=user_id,
                affected_entity_type="user",
                affected_entity_id=user_id,
                title="Password changed",
                message=f"{row['name']} changed their local password.",
                severity="important",
                metadata={"user_id": user_id},
            )

    def create_starter_budget_for_current_month(
        self,
        *,
        household_id: int,
        actor_user_id: int,
        today: date,
        next_payday: date | None = None,
        _connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        month = today.strftime("%Y-%m")
        starter_groups = (
            ("Giving", ("Giving",)),
            ("Food", ("Groceries", "Eating Out")),
            ("Transportation", ("Gas", "Auto Maintenance")),
            ("Housing", ("Mortgage or Rent", "Utilities")),
            ("Savings", ("Emergency Fund",)),
            ("Personal", ("Household Supplies", "Clothing", "Miscellaneous")),
        )
        with (nullcontext(_connection) if _connection is not None else self.connect()) as connection:
            if _connection is None:
                connection.execute("BEGIN IMMEDIATE")
            self._require_household(connection, household_id)
            month_count = int(
                connection.execute(
                    "SELECT COUNT(*) AS count FROM budget_months WHERE household_id = ?",
                    (household_id,),
                ).fetchone()["count"]
            )
            if month_count > 0:
                raise PermissionError("Starter budget can only be created when no budget month exists")
            budget_month_id = insert_and_return_id(
                connection,
                """
                INSERT INTO budget_months(
                    household_id,
                    month,
                    included_account_balance_cents,
                    low_cushion_daily_cents
                )
                VALUES (?, ?, 0, 5000)
                """,
                (household_id, month),
            )
            connection.execute(
                "UPDATE households SET active_budget_month_id = ? WHERE id = ?",
                (budget_month_id, household_id),
            )
            if next_payday is not None:
                connection.execute(
                    "INSERT INTO paydays(household_id, payday_date) VALUES (?, ?)",
                    (household_id, next_payday.isoformat()),
                )
            for group_order, (group_name, category_names) in enumerate(starter_groups):
                group_id = insert_and_return_id(
                    connection,
                    "INSERT INTO budget_groups(budget_month_id, name, display_order) VALUES (?, ?, ?)",
                    (budget_month_id, group_name, group_order),
                )
                for category_order, category_name in enumerate(category_names):
                    connection.execute(
                        """
                        INSERT INTO budget_categories(budget_group_id, name, planned_cents, display_order)
                        VALUES (?, ?, 0, ?)
                        """,
                        (group_id, category_name, category_order),
                    )
            self._insert_notification_event(
                connection,
                household_id=household_id,
                budget_month_id=budget_month_id,
                event_type="starter_budget_created",
                actor_user_id=actor_user_id,
                affected_entity_type="budget_month",
                affected_entity_id=budget_month_id,
                title="Starter budget created",
                message=f"Starter budget for {month} was created.",
                severity="info",
                metadata={
                    "budget_month_id": budget_month_id,
                    "month": month,
                    "next_payday_configured": next_payday is not None,
                },
            )
        return {"id": budget_month_id, "month": month}

    def create_budget_month(
        self,
        *,
        household_id: int,
        month: str,
        included_account_balance_cents: int = 0,
        low_cushion_daily_cents: int = 5_000,
        copy_from_budget_month_id: int | None = None,
    ) -> int:
        month = validate_budget_month_value(month)
        validate_integer_cents(included_account_balance_cents, "included_account_balance_cents")
        validate_nonnegative_cents(low_cushion_daily_cents, "low_cushion_daily_cents")
        with self.connect() as connection:
            if copy_from_budget_month_id is not None:
                source = connection.execute(
                    "SELECT * FROM budget_months WHERE id = ? AND household_id = ?",
                    (copy_from_budget_month_id, household_id),
                ).fetchone()
                if source is None:
                    raise PermissionError("Source budget month is not available to this household")
                if included_account_balance_cents == 0:
                    included_account_balance_cents = int(source["included_account_balance_cents"])
                if low_cushion_daily_cents == 5_000:
                    low_cushion_daily_cents = int(source["low_cushion_daily_cents"])
            budget_month_id = insert_and_return_id(
                connection,
                """
                INSERT INTO budget_months(
                    household_id,
                    month,
                    included_account_balance_cents,
                    low_cushion_daily_cents
                )
                VALUES (?, ?, ?, ?)
                """,
                (household_id, month, included_account_balance_cents, low_cushion_daily_cents),
            )
            if copy_from_budget_month_id is not None:
                self._copy_budget_month_structure(
                    connection,
                    source_budget_month_id=copy_from_budget_month_id,
                    target_budget_month_id=budget_month_id,
                    target_month=month,
                )
            active = connection.execute(
                "SELECT active_budget_month_id FROM households WHERE id = ?",
                (household_id,),
            ).fetchone()
            if active is not None and active["active_budget_month_id"] is None:
                connection.execute(
                    "UPDATE households SET active_budget_month_id = ? WHERE id = ?",
                    (budget_month_id, household_id),
                )
            return budget_month_id

    def list_budget_months(self, household_id: int) -> list[dict[str, Any]]:
        with self.connect() as connection:
            active_row = connection.execute(
                "SELECT active_budget_month_id FROM households WHERE id = ?",
                (household_id,),
            ).fetchone()
            if active_row is None:
                raise LookupError(f"Household {household_id} not found")
            active_budget_month_id = active_row["active_budget_month_id"]
            rows = connection.execute(
                """
                SELECT *
                FROM budget_months
                WHERE household_id = ?
                ORDER BY month DESC, id DESC
                """,
                (household_id,),
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "household_id": int(row["household_id"]),
                "month": row["month"],
                "included_account_balance_cents": int(row["included_account_balance_cents"]),
                "low_cushion_daily_cents": int(row["low_cushion_daily_cents"]),
                "is_active": active_budget_month_id == row["id"],
            }
            for row in rows
        ]

    def update_budget_month(
        self,
        *,
        budget_month_id: int,
        month: str | None = None,
        included_account_balance_cents: int | None = None,
        low_cushion_daily_cents: int | None = None,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        if month is not None:
            month = validate_budget_month_value(month)
            assignments.append("month = ?")
            values.append(month)
        if included_account_balance_cents is not None:
            validate_integer_cents(included_account_balance_cents, "included_account_balance_cents")
            assignments.append("included_account_balance_cents = ?")
            values.append(included_account_balance_cents)
        if low_cushion_daily_cents is not None:
            validate_nonnegative_cents(low_cushion_daily_cents, "low_cushion_daily_cents")
            assignments.append("low_cushion_daily_cents = ?")
            values.append(low_cushion_daily_cents)
        if not assignments:
            return
        values.append(budget_month_id)
        with self.connect() as connection:
            self._require_budget_month(connection, budget_month_id)
            connection.execute(
                f"UPDATE budget_months SET {', '.join(assignments)} WHERE id = ?",
                values,
            )

    def set_active_budget_month(self, *, household_id: int, budget_month_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT id FROM budget_months WHERE id = ? AND household_id = ?",
                (budget_month_id, household_id),
            ).fetchone()
            if row is None:
                raise PermissionError("Budget month is not available to this household")
            connection.execute(
                "UPDATE households SET active_budget_month_id = ? WHERE id = ?",
                (budget_month_id, household_id),
            )

    def get_budget_detail(self, budget_month_id: int, today: date) -> dict[str, Any]:
        summary = self.get_summary(budget_month_id, today)
        with self.connect() as connection:
            budget_month = self._require_budget_month(connection, budget_month_id)
            income_rows = connection.execute(
                "SELECT * FROM income_totals WHERE budget_month_id = ? ORDER BY id",
                (budget_month_id,),
            ).fetchall()
            group_rows = connection.execute(
                """
                SELECT *
                FROM budget_groups
                WHERE budget_month_id = ? AND archived = 0
                ORDER BY display_order, id
                """,
                (budget_month_id,),
            ).fetchall()
            category_rows = connection.execute(
                """
                SELECT
                    c.id,
                    c.budget_group_id,
                    c.name,
                    c.planned_cents,
                    c.archived,
                    c.display_order,
                    c.reserve_fund_id,
                    COALESCE(ms.manual_spent_cents, 0) + COALESCE(ts.transaction_spent_cents, 0)
                    - COALESCE((SELECT SUM(r.amount_cents) FROM transaction_refunds r
                        JOIN account_transactions rt ON rt.id=r.transaction_id
                        JOIN transaction_budget_months rm ON rm.transaction_id=rt.id
                        WHERE r.budget_category_id=c.id AND rt.ignored=0 AND rm.budget_month_id=g.budget_month_id),0) AS spent_cents
                FROM budget_categories c
                LEFT JOIN (
                    SELECT budget_category_id, SUM(amount_cents) AS manual_spent_cents
                    FROM manual_spending
                    GROUP BY budget_category_id
                ) ms ON ms.budget_category_id = c.id
                LEFT JOIN (
                    SELECT a.budget_category_id, SUM(a.amount_cents) AS transaction_spent_cents
                    FROM transaction_category_assignments a
                    JOIN account_transactions t ON t.id = a.transaction_id
                    JOIN cash_accounts ca ON ca.id = t.cash_account_id
                    WHERE a.active = 1
                        AND t.ignored = 0
                        AND t.id IN (SELECT transaction_id FROM transaction_budget_months WHERE budget_month_id=?)
                    GROUP BY a.budget_category_id
                ) ts ON ts.budget_category_id = c.id
                JOIN budget_groups g ON g.id = c.budget_group_id
                WHERE g.budget_month_id = ?
                    AND g.archived = 0
                    AND c.archived = 0
                ORDER BY g.display_order, c.display_order, c.id
                """,
                (budget_month_id, budget_month_id),
            ).fetchall()
            bill_rows = connection.execute(
                "SELECT * FROM expected_bills WHERE budget_month_id = ? ORDER BY due_on, id",
                (budget_month_id,),
            ).fetchall()
            payday_rows = connection.execute(
                "SELECT * FROM paydays WHERE household_id = ? ORDER BY payday_date, id",
                (budget_month["household_id"],),
            ).fetchall()
            scheduled_paydays = household_schedules(connection, budget_month["household_id"], today)["upcoming_paydays"][:6]

        categories_by_group: dict[int, list[dict[str, Any]]] = {}
        summary_categories = {category.id: category for category in summary.categories}
        for row in category_rows:
            if int(row["id"]) not in summary_categories:
                continue
            category = {
                "id": int(row["id"]),
                "budget_group_id": int(row["budget_group_id"]),
                "name": row["name"],
                "planned_cents": int(row["planned_cents"]),
                "spent_cents": int(row["spent_cents"]),
                "remaining_cents": summary_categories[int(row["id"])].remaining_cents,
                "reserve_fund_id": row["reserve_fund_id"],
                "fund_balance_cents": summary_categories[int(row["id"])].fund_balance_cents,
                "contributed_cents": summary_categories[int(row["id"])].contributed_cents,
                "archived": bool(row["archived"]),
                "display_order": int(row["display_order"]),
            }
            categories_by_group.setdefault(int(row["budget_group_id"]), []).append(category)

        detail = summary_to_dict(summary)
        detail["income"] = [
            {
                "id": int(row["id"]),
                "budget_month_id": int(row["budget_month_id"]),
                "name": row["name"],
                "kind": row["kind"],
                "planned_cents": int(row["planned_cents"]),
                "received_cents": int(row["received_cents"] + row["linked_received_cents"]),
                "linked_received_cents": int(row["linked_received_cents"]),
            }
            for row in income_rows
        ]
        detail["groups"] = [
            {
                "id": int(row["id"]),
                "budget_month_id": int(row["budget_month_id"]),
                "name": row["name"],
                "display_order": int(row["display_order"]),
                "archived": bool(row["archived"]),
                "categories": categories_by_group.get(int(row["id"]), []),
            }
            for row in group_rows
        ]
        detail["expected_bills"] = [
            {
                "id": int(row["id"]),
                "budget_month_id": int(row["budget_month_id"]),
                "name": row["name"],
                "amount_cents": int(row["amount_cents"]),
                "due_on": row["due_on"],
                "paid": bool(row["paid"]),
                "reserve_fund_id": row["reserve_fund_id"],
                "budget_category_id": row["budget_category_id"],
            }
            for row in bill_rows
        ]
        detail["paydays"] = [
            {
                "id": int(row["id"]),
                "household_id": int(row["household_id"]),
                "payday_date": row["payday_date"],
            }
            for row in payday_rows
        ]
        detail["scheduled_paydays"] = scheduled_paydays
        return detail

    def update_account_balance(self, budget_month_id: int, included_account_balance_cents: int) -> None:
        validate_integer_cents(included_account_balance_cents, "included_account_balance_cents")
        with self.connect() as connection:
            connection.execute(
                "UPDATE budget_months SET included_account_balance_cents = ? WHERE id = ?",
                (included_account_balance_cents, budget_month_id),
            )

    def add_cash_account(
        self,
        *,
        budget_month_id: int,
        name: str,
        account_type: str,
        balance_cents: int,
        included_in_cash_reality: bool = True,
    ) -> int:
        name = clean_required_text(name, "name")
        validate_account_type(account_type)
        validate_integer_cents(balance_cents, "balance_cents")
        with self.connect() as connection:
            return insert_and_return_id(
                connection,
                """
                INSERT INTO cash_accounts(
                    budget_month_id,
                    name,
                    account_type,
                    balance_cents,
                    included_in_cash_reality
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    budget_month_id,
                    name,
                    account_type,
                    balance_cents,
                    1 if included_in_cash_reality else 0,
                ),
            )

    def update_cash_account(
        self,
        *,
        account_id: int,
        balance_cents: int | None = None,
        included_in_cash_reality: bool | None = None,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        if balance_cents is not None:
            validate_integer_cents(balance_cents, "balance_cents")
            assignments.append("balance_cents = ?")
            values.append(balance_cents)
        if included_in_cash_reality is not None:
            assignments.append("included_in_cash_reality = ?")
            values.append(1 if included_in_cash_reality else 0)
        if not assignments:
            return
        values.append(account_id)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if balance_cents is not None:
                row = connection.execute("SELECT plaid_item_id FROM cash_accounts WHERE id=?", (account_id,)).fetchone()
                if row and row[0] is not None:
                    raise ValueError("Connected balances must come from bank sync")
            if included_in_cash_reality is not None:
                if included_in_cash_reality and connection.execute("""SELECT 1 FROM cash_accounts a
                    JOIN plaid_items i ON i.id=a.plaid_item_id WHERE a.id=? AND
                    (i.status='disconnected' OR i.disconnect_started_at IS NOT NULL OR i.recovery_hold=1)""",
                    (account_id,)).fetchone():
                    raise ValueError("This bank account is no longer available to include")
                connection.execute("UPDATE bank_sync_state SET reconciled_at=NULL WHERE plaid_item_id IN (SELECT plaid_item_id FROM cash_accounts WHERE id=? AND included_in_cash_reality != ?)", (account_id, int(included_in_cash_reality)))
            connection.execute(
                f"UPDATE cash_accounts SET {', '.join(assignments)} WHERE id = ?",
                values,
            )

    def list_accounts(self, budget_month_id: int) -> list[AccountLine]:
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT a.* FROM cash_accounts a JOIN budget_months anchor ON anchor.id=a.budget_month_id
                   LEFT JOIN plaid_items i ON i.id=a.plaid_item_id
                   WHERE (a.plaid_item_id IS NULL AND a.budget_month_id=?) OR
                         (i.status<>'disconnected' AND i.disconnect_started_at IS NULL AND i.recovery_hold=0
                          AND anchor.household_id=(SELECT household_id FROM budget_months WHERE id=?)) ORDER BY a.id""",
                (budget_month_id, budget_month_id),
            ).fetchall()
        return [account_from_row(row) for row in rows]

    def list_accounts_for_item(self, item_id):
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM cash_accounts WHERE plaid_item_id=? ORDER BY id", (item_id,)).fetchall()
        return [account_from_row(row) for row in rows]

    def household_id_for_budget_month(self, budget_month_id: int) -> int:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT household_id FROM budget_months WHERE id = ?",
                (budget_month_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Budget month {budget_month_id} not found")
        return int(row["household_id"])

    def require_budget_month_access(self, budget_month_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT id FROM budget_months WHERE id = ? AND household_id = ?",
                (budget_month_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Budget month is not available to this household")

    def require_account_access(self, account_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT a.id
                FROM cash_accounts a
                JOIN budget_months b ON b.id = a.budget_month_id
                WHERE a.id = ? AND b.household_id = ?
                """,
                (account_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Account is not available to this household")

    def require_category_access(self, category_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT c.id
                FROM budget_categories c
                JOIN budget_groups g ON g.id = c.budget_group_id
                JOIN budget_months b ON b.id = g.budget_month_id
                WHERE c.id = ? AND b.household_id = ?
                """,
                (category_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Category is not available to this household")

    def require_budget_group_access(self, budget_group_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT g.id
                FROM budget_groups g
                JOIN budget_months b ON b.id = g.budget_month_id
                WHERE g.id = ? AND b.household_id = ?
                """,
                (budget_group_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Budget group is not available to this household")

    def require_income_access(self, income_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT i.id
                FROM income_plan i
                JOIN budget_months b ON b.id = i.budget_month_id
                WHERE i.id = ? AND b.household_id = ?
                """,
                (income_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Income line is not available to this household")

    def require_bill_access(self, bill_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT eb.id
                FROM expected_bills eb
                JOIN budget_months b ON b.id = eb.budget_month_id
                WHERE eb.id = ? AND b.household_id = ?
                """,
                (bill_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Expected bill is not available to this household")

    def require_payday_access(self, payday_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT id FROM paydays WHERE id = ? AND household_id = ?",
                (payday_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Payday is not available to this household")

    def require_transaction_access(self, transaction_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT t.id
                FROM account_transactions t
                JOIN cash_accounts a ON a.id = t.cash_account_id
                JOIN budget_months b ON b.id = a.budget_month_id
                WHERE t.id = ? AND b.household_id = ?
                """,
                (transaction_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Transaction is not available to this household")

    def require_notification_access(self, notification_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT id FROM notification_events WHERE id = ? AND household_id = ?",
                (notification_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Notification is not available to this household")

    def require_merchant_rule_access(self, rule_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT id FROM merchant_category_rules WHERE id = ? AND household_id = ?",
                (rule_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Merchant rule is not available to this household")

    def require_plaid_item_access(self, plaid_item_id: int, household_id: int) -> None:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT id FROM plaid_items WHERE id=? AND household_id=? AND status<>'disconnected'
                    AND disconnect_started_at IS NULL AND recovery_hold=0""",
                (plaid_item_id, household_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Plaid item is not available to this household")

    def set_account_included(self, account_id: int, included_in_cash_reality: bool) -> None:
        self.update_cash_account(
            account_id=account_id,
            included_in_cash_reality=included_in_cash_reality,
        )

    def create_plaid_item(
        self,
        *,
        household_id: int,
        plaid_item_id: str,
        access_token_ref: str,
        institution_id: str | None = None,
        institution_name: str | None = None,
        sync_cursor: str | None = None,
    ) -> int:
        with self.connect() as connection:
            existing = connection.execute(
                "SELECT id,household_id FROM plaid_items WHERE plaid_item_id = ?",
                (plaid_item_id,),
            ).fetchone()
            if existing is not None:
                if existing["household_id"] != household_id:
                    raise PermissionError("Bank connection cannot be reused")
                connection.execute(
                    """
                    UPDATE plaid_items
                    SET
                        household_id = ?,
                        access_token_ref = ?,
                        institution_id = ?,
                        institution_name = ?,
                        sync_cursor = ?,
                        status = 'connected',
                        last_error_code = NULL,
                        last_error_message = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        household_id,
                        access_token_ref,
                        institution_id,
                        institution_name,
                        sync_cursor,
                        existing["id"],
                    ),
                )
                return int(existing["id"])
            return insert_and_return_id(
                connection,
                """
                INSERT INTO plaid_items(
                    household_id,
                    plaid_item_id,
                    access_token_ref,
                    institution_id,
                    institution_name,
                    sync_cursor
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    household_id,
                    plaid_item_id,
                    access_token_ref,
                    institution_id,
                    institution_name,
                    sync_cursor,
                ),
            )

    def store_plaid_access_token(self, token_ref: str, access_token: str) -> None:
        if self.token_box:
            access_token = self.token_box.seal(access_token)
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO plaid_access_tokens(token_ref, access_token)
                VALUES (?, ?)
                ON CONFLICT(token_ref) DO UPDATE SET access_token = excluded.access_token
                """,
                (token_ref, access_token),
            )

    def retrieve_plaid_access_token(self, token_ref: str) -> str | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT access_token FROM plaid_access_tokens WHERE token_ref = ?",
                (token_ref,),
            ).fetchone()
        if row is None:
            return None
        value = str(row["access_token"])
        if self.token_box:
            return self.token_box.open(value)
        if value.startswith("sealed:v1:"):
            from .security import SecretError
            raise SecretError("Encrypted tokens require the configured encryption key")
        return value

    def get_plaid_item(self, plaid_item_row_id: int) -> PlaidItemLine:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM plaid_items WHERE id = ?",
                (plaid_item_row_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Plaid item {plaid_item_row_id} not found")
        return plaid_item_from_row(row)

    def list_plaid_items(self, household_id: int) -> list[PlaidItemLine]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM plaid_items WHERE household_id = ? AND status <> 'disconnected' ORDER BY id",
                (household_id,),
            ).fetchall()
        return [plaid_item_from_row(row) for row in rows]

    def upsert_connected_account(
        self,
        *,
        budget_month_id: int,
        plaid_item_id: int,
        plaid_account_id: str,
        name: str,
        account_type: str,
        balance_cents: int,
        included_in_cash_reality: bool = True,
        subtype: str | None = None,
        mask: str | None = None,
        official_name: str | None = None,
        available_balance_cents: int | None = None,
        current_balance_cents: int | None = None,
        _connection: sqlite3.Connection | None = None,
    ) -> int:
        validate_account_type(account_type)
        validate_integer_cents(balance_cents, "balance_cents")
        if available_balance_cents is not None:
            validate_integer_cents(available_balance_cents, "available_balance_cents")
        if current_balance_cents is not None:
            validate_integer_cents(current_balance_cents, "current_balance_cents")
        with (nullcontext(_connection) if _connection is not None else self.connect()) as connection:
            budget_month = connection.execute(
                "SELECT household_id FROM budget_months WHERE id = ?",
                (budget_month_id,),
            ).fetchone()
            if budget_month is None:
                raise LookupError(f"Budget month {budget_month_id} not found")
            plaid_item = connection.execute(
                "SELECT household_id FROM plaid_items WHERE id = ?",
                (plaid_item_id,),
            ).fetchone()
            if plaid_item is None:
                raise LookupError(f"Plaid item {plaid_item_id} not found")
            if plaid_item["household_id"] != budget_month["household_id"]:
                raise ValueError("Plaid item does not belong to the budget month household")

            existing = connection.execute(
                """
                SELECT id, budget_month_id
                FROM cash_accounts
                WHERE plaid_item_id = ? AND plaid_account_id = ?
                """,
                (plaid_item_id, plaid_account_id),
            ).fetchone()
            if existing is not None:
                if int(existing["budget_month_id"]) != budget_month_id:
                    raise ValueError("Connected account belongs to another budget month; account history cannot be moved")
                connection.execute(
                    """
                    UPDATE cash_accounts
                    SET
                        budget_month_id = ?,
                        name = ?,
                        account_type = ?,
                        subtype = ?,
                        mask = ?,
                        official_name = ?,
                        balance_cents = ?,
                        available_balance_cents = ?,
                        current_balance_cents = ?
                    WHERE id = ?
                    """,
                    (
                        budget_month_id,
                        name,
                        account_type,
                        subtype,
                        mask,
                        official_name,
                        balance_cents,
                        available_balance_cents,
                        current_balance_cents,
                        existing["id"],
                    ),
                )
                return int(existing["id"])
            return insert_and_return_id(
                connection,
                """
                INSERT INTO cash_accounts(
                    budget_month_id,
                    plaid_item_id,
                    plaid_account_id,
                    name,
                    account_type,
                    subtype,
                    mask,
                    official_name,
                    balance_cents,
                    available_balance_cents,
                    current_balance_cents,
                    included_in_cash_reality
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    budget_month_id,
                    plaid_item_id,
                    plaid_account_id,
                    name,
                    account_type,
                    subtype,
                    mask,
                    official_name,
                    balance_cents,
                    available_balance_cents,
                    current_balance_cents,
                    1 if included_in_cash_reality else 0,
                ),
            )

    def update_connected_account_balance(
        self,
        *,
        plaid_item_id: int,
        plaid_account_id: str,
        balance_cents: int,
        available_balance_cents: int | None = None,
        current_balance_cents: int | None = None,
    ) -> int:
        validate_integer_cents(balance_cents, "balance_cents")
        if available_balance_cents is not None:
            validate_integer_cents(available_balance_cents, "available_balance_cents")
        if current_balance_cents is not None:
            validate_integer_cents(current_balance_cents, "current_balance_cents")
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id
                FROM cash_accounts
                WHERE plaid_item_id = ? AND plaid_account_id = ?
                """,
                (plaid_item_id, plaid_account_id),
            ).fetchone()
            if row is None:
                raise LookupError(f"Plaid account {plaid_account_id} not found")
            connection.execute(
                """
                UPDATE cash_accounts
                SET
                    balance_cents = ?,
                    available_balance_cents = ?,
                    current_balance_cents = ?,
                    last_balance_synced_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    balance_cents,
                    available_balance_cents,
                    current_balance_cents,
                    row["id"],
                ),
            )
            return int(row["id"])

    def find_account_id_by_plaid_account(self, plaid_item_id: int, plaid_account_id: str) -> int | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id
                FROM cash_accounts
                WHERE plaid_item_id = ? AND plaid_account_id = ?
                """,
                (plaid_item_id, plaid_account_id),
            ).fetchone()
        return int(row["id"]) if row is not None else None

    def upsert_plaid_transaction(
        self,
        *,
        cash_account_id: int,
        plaid_transaction_id: str,
        amount_cents: int,
        occurred_on: date,
        name: str,
        merchant_name: str | None = None,
        pending: bool = False,
        category_hint: str | None = None,
        pending_transaction_id: str | None = None,
        _connection: sqlite3.Connection | None = None,
    ) -> TransactionUpsertResult:
        validate_integer_cents(amount_cents, "amount_cents")
        with (nullcontext(_connection) if _connection is not None else self.connect()) as connection:
            if _connection is None:
                connection.execute("BEGIN IMMEDIATE")
            account = connection.execute("SELECT plaid_item_id FROM cash_accounts WHERE id=?", (cash_account_id,)).fetchone()
            if account is None:
                raise LookupError("Bank account not found")
            matching_account = "t.cash_account_id=?" if account[0] is None else "a.plaid_item_id=?"
            owner = cash_account_id if account[0] is None else account[0]
            matching = f"""SELECT t.* FROM account_transactions t JOIN cash_accounts a ON a.id=t.cash_account_id
                WHERE {matching_account} AND t.plaid_transaction_id=?"""
            existing = connection.execute(
                matching, (owner, plaid_transaction_id),
            ).fetchone()
            if existing is None and pending_transaction_id and not pending:
                existing = connection.execute(
                    matching + " AND t.pending=1", (owner, pending_transaction_id),
                ).fetchone()
            if existing is not None:
                if existing["cash_account_id"] != cash_account_id:
                    raise ValueError("Imported transaction cannot move to another account")
                transaction_id = int(existing["id"])
                assignments = self._active_assignments(connection, transaction_id)
                if existing["ignored_reason"] == "Removed by Plaid sync":
                    connection.execute("UPDATE account_transactions SET ignored=0,ignored_reason=NULL,reviewed=0 WHERE id=?", (transaction_id,))
                connection.execute(
                    """
                    UPDATE account_transactions
                    SET
                        cash_account_id = ?,
                        plaid_transaction_id = ?,
                        amount_cents = ?,
                        occurred_on = ?,
                        name = ?,
                        merchant_name = ?,
                        pending = ?,
                        category_hint = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        cash_account_id,
                        plaid_transaction_id,
                        amount_cents,
                        occurred_on.isoformat(),
                        name,
                        merchant_name,
                        1 if pending else 0,
                        category_hint,
                        existing["id"],
                    ),
                )
                if existing["plaid_transaction_id"] != plaid_transaction_id:
                    self._record_transaction_event(
                        connection, transaction_id=transaction_id, event_type="pending_posted",
                        metadata={"pending_transaction_id": existing["plaid_transaction_id"],
                                  "plaid_transaction_id": plaid_transaction_id},
                    )
                date_moved = existing["occurred_on"][:7] != occurred_on.isoformat()[:7]
                if date_moved and existing["budget_month_override_id"] is None:
                    self._supersede_active_assignments(connection, transaction_id)
                    assignments = ()
                    connection.execute("DELETE FROM transaction_refunds WHERE transaction_id=?", (transaction_id,))
                    connection.execute("UPDATE account_transactions SET reviewed=0 WHERE id=?", (transaction_id,))
                if (existing["amount_cents"] != amount_cents or pending
                        or (date_moved and existing["budget_month_override_id"] is None)):
                    removed_income = connection.execute("DELETE FROM transaction_income WHERE transaction_id=?", (transaction_id,)).rowcount
                    if removed_income:
                        connection.execute("UPDATE account_transactions SET reviewed=0 WHERE id=?", (transaction_id,))
                if existing["amount_cents"] != amount_cents:
                    connection.execute("DELETE FROM transaction_refunds WHERE transaction_id=?", (transaction_id,))
                    self._supersede_active_assignments(connection, transaction_id)
                    # A full single-category assignment follows the bank amount. Split
                    # allocation needs a person's decision; retain its rows as history.
                    if (len(assignments) == 1 and assignments[0]["source"] != "split" and amount_cents < 0
                            and not connection.execute("SELECT c.archived OR g.archived FROM budget_categories c JOIN budget_groups g ON g.id=c.budget_group_id WHERE c.id=?", (assignments[0]["budget_category_id"],)).fetchone()[0]):
                        assignment = assignments[0]
                        self._insert_assignment(
                            connection, transaction_id=transaction_id,
                            category_id=int(assignment["budget_category_id"]),
                            amount_cents=-amount_cents, source=assignment["source"],
                        )
                    connection.execute("UPDATE account_transactions SET reviewed = 0 WHERE id = ?", (transaction_id,))
                    self._record_transaction_event(
                        connection, transaction_id=transaction_id, event_type="imported_amount_changed",
                        amount_cents=amount_cents,
                        metadata={"previous_amount_cents": existing["amount_cents"],
                                  "split_needs_review": any(row["source"] == "split" for row in assignments)},
                    )
                return TransactionUpsertResult(transaction_id=transaction_id, created=False)
            transaction_id = insert_and_return_id(
                connection,
                """
                INSERT INTO account_transactions(
                    cash_account_id,
                    plaid_transaction_id,
                    amount_cents,
                    occurred_on,
                    name,
                    merchant_name,
                    pending,
                    category_hint
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cash_account_id,
                    plaid_transaction_id,
                    amount_cents,
                    occurred_on.isoformat(),
                    name,
                    merchant_name,
                    1 if pending else 0,
                    category_hint,
                ),
            )
            self._record_transaction_event(
                connection,
                transaction_id=transaction_id,
                event_type="imported",
                source="plaid_hint" if category_hint else None,
                metadata={"category_hint": category_hint, "plaid_transaction_id": plaid_transaction_id},
            )
            self._apply_best_rule_if_allowed(connection, transaction_id)
            return TransactionUpsertResult(transaction_id=transaction_id, created=True)

    def mark_plaid_transaction_removed(
        self, plaid_transaction_id: str, *, plaid_item_id: int | None = None,
        _connection: sqlite3.Connection | None = None,
    ) -> bool:
        with (nullcontext(_connection) if _connection is not None else self.connect()) as connection:
            row = connection.execute(
                """SELECT t.* FROM account_transactions t
                   JOIN cash_accounts a ON a.id = t.cash_account_id
                   WHERE t.plaid_transaction_id = ? AND (? IS NULL OR a.plaid_item_id = ?)""",
                (plaid_transaction_id, plaid_item_id, plaid_item_id),
            ).fetchall()
            if len(row) != 1:
                return False
            row = row[0]
            already_removed = bool(row["ignored"]) and row["ignored_reason"] == "Removed by Plaid sync"
            self._supersede_active_assignments(connection, int(row["id"]))
            connection.execute("DELETE FROM transaction_income WHERE transaction_id=?", (row["id"],))
            connection.execute("DELETE FROM transaction_refunds WHERE transaction_id=?", (row["id"],))
            connection.execute(
                """
                UPDATE account_transactions
                SET
                    ignored = 1,
                    ignored_reason = 'Removed by Plaid sync',
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (row["id"],),
            )
            if not already_removed:
                self._record_transaction_event(
                    connection,
                    transaction_id=int(row["id"]),
                    event_type="removed_by_plaid",
                    metadata={"plaid_transaction_id": plaid_transaction_id},
                )
            return True

    def apply_plaid_transaction_sync(
        self, *, plaid_item_id: int, expected_cursor: str | None, next_cursor: str | None,
        transactions: Iterable[dict[str, Any]], removed_transaction_ids: Iterable[str],
    ) -> dict[str, int]:
        counts = {"inserted_transactions": 0, "updated_transactions": 0,
                  "removed_transactions": 0, "skipped_transactions": 0}
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            item = connection.execute("SELECT sync_cursor FROM plaid_items WHERE id=? AND status<>'disconnected' AND disconnect_started_at IS NULL", (plaid_item_id,)).fetchone()
            if item is None:
                raise LookupError("Plaid item not found")
            if item["sync_cursor"] != expected_cursor:
                raise ValueError("Another transaction sync finished first; retry the sync")
            for transaction in transactions:
                values = dict(transaction)
                account = connection.execute(
                    "SELECT id FROM cash_accounts WHERE plaid_item_id = ? AND plaid_account_id = ?",
                    (plaid_item_id, values.pop("plaid_account_id")),
                ).fetchone()
                if account is None:
                    counts["skipped_transactions"] += 1
                    continue
                result = self.upsert_plaid_transaction(
                    cash_account_id=int(account["id"]), _connection=connection, **values,
                )
                counts["inserted_transactions" if result.created else "updated_transactions"] += 1
            for transaction_id in removed_transaction_ids:
                removed = self.mark_plaid_transaction_removed(
                    transaction_id, plaid_item_id=plaid_item_id, _connection=connection,
                )
                counts["removed_transactions" if removed else "skipped_transactions"] += 1
            connection.execute(
                """UPDATE plaid_items SET sync_cursor = ?, status = 'connected',
                   last_error_code = NULL, last_error_message = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""", (next_cursor, plaid_item_id),
            )
        return counts

    def retire_disconnected_pending(self, connection, item_id):
        pending = connection.execute("""SELECT t.id FROM account_transactions t
            JOIN cash_accounts a ON a.id=t.cash_account_id
            WHERE a.plaid_item_id=? AND t.pending=1 AND t.ignored=0""", (item_id,)).fetchall()
        for row in pending:
            transaction_id = row["id"]
            self._supersede_active_assignments(connection, transaction_id)
            connection.execute("""UPDATE account_transactions
                SET ignored=1,ignored_reason='Pending when bank disconnected',updated_at=CURRENT_TIMESTAMP
                WHERE id=?""", (transaction_id,))
            self._record_transaction_event(connection, transaction_id=transaction_id,
                                           event_type="pending_bank_disconnected")

    def list_transactions(self, cash_account_id: int) -> list[TransactionLine]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM account_transactions
                WHERE cash_account_id = ?
                ORDER BY occurred_on DESC, id DESC
                """,
                (cash_account_id,),
            ).fetchall()
        return [transaction_from_row(row) for row in rows]

    def list_budget_transactions(self, budget_month_id: int) -> list[TransactionDetail]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT t.*, a.name AS account_name
                FROM account_transactions t
                JOIN cash_accounts a ON a.id = t.cash_account_id
                WHERE t.id IN (SELECT transaction_id FROM transaction_budget_months WHERE budget_month_id=?)
                ORDER BY t.occurred_on DESC, t.id DESC
                """,
                (budget_month_id,),
            ).fetchall()
            return [self._transaction_detail_from_row(connection, row) for row in rows]

    def list_uncategorized_transactions(self, budget_month_id: int) -> list[TransactionDetail]:
        return [
            detail
            for detail in self.list_budget_transactions(budget_month_id)
            if detail.categorization_status == "uncategorized"
        ]

    def list_transaction_review_queue(self, budget_month_id: int) -> list[TransactionDetail]:
        return self.list_review_transactions(budget_month_id, status="needs_review")

    def list_review_transactions(
        self,
        budget_month_id: int,
        *,
        status: str = "needs_review",
        start_date: date | None = None,
        end_date: date | None = None,
        account_id: int | None = None,
    ) -> list[TransactionDetail]:
        if status not in {"needs_review", "uncategorized", "reviewed", "ignored", "all"}:
            raise ValueError("status must be needs_review, uncategorized, reviewed, ignored, or all")
        clauses = ["t.id IN (SELECT transaction_id FROM transaction_budget_months WHERE budget_month_id=?)"]
        values: list[Any] = [budget_month_id]
        if start_date is not None:
            clauses.append("t.occurred_on >= ?")
            values.append(start_date.isoformat())
        if end_date is not None:
            clauses.append("t.occurred_on <= ?")
            values.append(end_date.isoformat())
        if account_id is not None:
            clauses.append("t.cash_account_id = ?")
            values.append(account_id)
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT t.*, a.name AS account_name
                FROM account_transactions t
                JOIN cash_accounts a ON a.id = t.cash_account_id
                WHERE {' AND '.join(clauses)}
                ORDER BY t.occurred_on DESC, t.id DESC
                """,
                values,
            ).fetchall()
            details = [self._transaction_detail_from_row(connection, row) for row in rows]
        if status == "all":
            return details
        if status == "needs_review":
            # Keep newest-first order within each group. Suggestions are not
            # assignments; refunds and active split lines are assigned categories.
            return sorted(
                (detail for detail in details if detail.needs_review),
                key=lambda detail: not (
                    detail.final_category_id is not None or detail.assignments
                ),
            )
        if status == "uncategorized":
            return [
                detail
                for detail in details
                if detail.categorization_status == "uncategorized"
            ]
        if status == "reviewed":
            return [
                detail
                for detail in details
                if detail.transaction.reviewed and not detail.transaction.ignored
            ]
        return [detail for detail in details if detail.transaction.ignored]

    def get_transaction_detail(self, transaction_id: int) -> TransactionDetail:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT t.*, a.name AS account_name
                FROM account_transactions t
                JOIN cash_accounts a ON a.id = t.cash_account_id
                WHERE t.id = ?
                """,
                (transaction_id,),
            ).fetchone()
            if row is None:
                raise LookupError(f"Transaction {transaction_id} not found")
            return self._transaction_detail_from_row(connection, row)

    def apply_transaction_income(self, transaction_id, income_id=None, new_income=None, actor_user_id=None, **options):
        from .transaction_planning import apply_income
        return apply_income(self, transaction_id, income_id, new_income, actor_user_id, **options)

    def remove_transaction_income(self, transaction_id, actor_user_id=None):
        from .transaction_planning import remove_income
        return remove_income(self, transaction_id, actor_user_id)

    def move_transaction_month(self, transaction_id, budget_month_id, **options):
        from .transaction_planning import move_month
        return move_month(self, transaction_id, budget_month_id, **options)

    def assign_transaction_refund(self, transaction_id, category_id, actor_user_id=None):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            transaction = self._require_transaction(connection, transaction_id)
            self._validate_category_for_transaction(connection, transaction_id, category_id)
            if transaction["amount_cents"] <= 0 or transaction["pending"]:
                raise ValueError("Only a posted incoming transaction can be applied as a refund")
            self._supersede_active_assignments(connection, transaction_id)
            connection.execute("DELETE FROM transaction_income WHERE transaction_id=?", (transaction_id,))
            connection.execute("INSERT INTO transaction_refunds(transaction_id,budget_category_id,amount_cents) VALUES (?,?,?) ON CONFLICT(transaction_id) DO UPDATE SET budget_category_id=excluded.budget_category_id,amount_cents=excluded.amount_cents", (transaction_id, category_id, transaction["amount_cents"]))
            connection.execute("UPDATE account_transactions SET reviewed=1, ignored=0, ignored_reason=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=?", (transaction_id,))
            self._record_transaction_event(connection, transaction_id=transaction_id, event_type="refund_assigned", category_id=category_id, amount_cents=transaction["amount_cents"])
            context = self._notification_context_for_transaction(connection, transaction_id)
            self._insert_notification_event(connection, household_id=context["household_id"], budget_month_id=context["budget_month_id"], event_type="refund_assigned", actor_user_id=actor_user_id, affected_entity_type="transaction", affected_entity_id=transaction_id, title="Refund applied", message="A posted refund was applied to " + self._category_name(connection, category_id) + ".", severity="info", metadata={"transaction_id": transaction_id, "category_id": category_id})

    def mark_transaction_reviewed(
        self,
        transaction_id: int,
        reviewed: bool = True,
        actor_user_id: int | None = None,
    ) -> None:
        with self.connect() as connection:
            self._require_transaction(connection, transaction_id)
            context = self._notification_context_for_transaction(connection, transaction_id)
            if actor_user_id is not None:
                self._validate_user_for_household(
                    connection, context["household_id"], actor_user_id
                )
            connection.execute(
                """
                UPDATE account_transactions
                SET reviewed = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (1 if reviewed else 0, transaction_id),
            )
            self._record_transaction_event(
                connection,
                transaction_id=transaction_id,
                event_type="marked_reviewed" if reviewed else "marked_unreviewed",
            )
            if not reviewed:
                self._insert_notification_event(
                    connection,
                    household_id=context["household_id"],
                    budget_month_id=context["budget_month_id"],
                    event_type="transaction_marked_unreviewed",
                    actor_user_id=actor_user_id,
                    affected_entity_type="transaction",
                    affected_entity_id=transaction_id,
                    title="Transaction marked unreviewed",
                    message=f"{context['transaction_name']} was marked unreviewed.",
                    severity="info",
                    metadata={"transaction_id": transaction_id, "reviewed": False},
                )

    def assign_transaction_category(
        self,
        *,
        transaction_id: int,
        category_id: int,
        source: str = "manual",
        reviewed: bool = True,
        actor_user_id: int | None = None,
    ) -> None:
        if source not in {"manual", "rule", "plaid_hint"}:
            raise ValueError("source must be manual, rule, or plaid_hint")
        with self.connect() as connection:
            transaction = self._require_transaction(connection, transaction_id)
            self._validate_category_for_transaction(connection, transaction_id, category_id)
            amount_cents = budget_amount_cents(transaction["amount_cents"])
            previous_assignments = self._active_assignments(connection, transaction_id)
            self._supersede_active_assignments(connection, transaction_id)
            connection.execute("DELETE FROM transaction_refunds WHERE transaction_id=?", (transaction_id,))
            self._insert_assignment(
                connection,
                transaction_id=transaction_id,
                category_id=category_id,
                amount_cents=amount_cents,
                source=source,
            )
            connection.execute(
                """
                UPDATE account_transactions
                SET reviewed = ?, ignored = 0, ignored_reason = NULL, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (1 if reviewed else int(transaction["reviewed"]), transaction_id),
            )
            self._record_transaction_event(
                connection,
                transaction_id=transaction_id,
                event_type="category_assigned",
                source=source,
                category_id=category_id,
                amount_cents=amount_cents,
            )
            previous_category_ids = [int(row["budget_category_id"]) for row in previous_assignments]
            recategorized = bool(previous_category_ids) and previous_category_ids != [category_id]
            if not recategorized:
                # Routine assignments remain in transaction history without notifying the household.
                return
            context = self._notification_context_for_transaction(connection, transaction_id)
            category_name = self._category_name(connection, category_id)
            old_category_name = (
                self._category_name(connection, previous_category_ids[0])
                if len(previous_category_ids) == 1
                else None
            )
            title = "Transaction recategorized"
            message = (
                f"{context['transaction_name']} moved from {old_category_name or 'multiple categories'} "
                f"to {category_name}."
            )
            event_type = "transaction_recategorized"
            self._insert_notification_event(
                connection,
                household_id=context["household_id"],
                budget_month_id=context["budget_month_id"],
                event_type=event_type,
                actor_user_id=actor_user_id,
                affected_entity_type="transaction",
                affected_entity_id=transaction_id,
                title=title,
                message=message,
                severity="info",
                metadata={
                    "transaction_id": transaction_id,
                    "category_id": category_id,
                    "previous_category_ids": previous_category_ids,
                    "amount_cents": amount_cents,
                    "source": source,
                },
            )

    def remove_transaction_category(
        self,
        transaction_id: int,
        reviewed: bool = False,
        actor_user_id: int | None = None,
    ) -> None:
        with self.connect() as connection:
            self._require_transaction(connection, transaction_id)
            previous_assignments = self._active_assignments(connection, transaction_id)
            self._supersede_active_assignments(connection, transaction_id)
            connection.execute("DELETE FROM transaction_refunds WHERE transaction_id=?", (transaction_id,))
            connection.execute(
                """
                UPDATE account_transactions
                SET reviewed = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (1 if reviewed else 0, transaction_id),
            )
            self._record_transaction_event(
                connection,
                transaction_id=transaction_id,
                event_type="category_removed",
            )
            context = self._notification_context_for_transaction(connection, transaction_id)
            self._insert_notification_event(
                connection,
                household_id=context["household_id"],
                budget_month_id=context["budget_month_id"],
                event_type="transaction_category_removed",
                actor_user_id=actor_user_id,
                affected_entity_type="transaction",
                affected_entity_id=transaction_id,
                title="Transaction category removed",
                message=f"{context['transaction_name']} was returned to uncategorized review.",
                severity="info",
                metadata={
                    "transaction_id": transaction_id,
                    "previous_category_ids": [int(row["budget_category_id"]) for row in previous_assignments],
                    "reviewed": reviewed,
                },
            )

    def split_transaction(
        self,
        *,
        transaction_id: int,
        splits: Iterable[dict[str, int]],
        reviewed: bool = True,
        actor_user_id: int | None = None,
    ) -> None:
        split_rows = tuple(splits)
        if not split_rows:
            raise ValueError("At least one split is required")
        with self.connect() as connection:
            transaction = self._require_transaction(connection, transaction_id)
            expected_total = budget_amount_cents(transaction["amount_cents"])
            for row in split_rows:
                validate_positive_cents(row["amount_cents"], "amount_cents")
            actual_total = sum(row["amount_cents"] for row in split_rows)
            if actual_total != expected_total:
                raise ValueError("Split amounts must equal the transaction amount")
            self._supersede_active_assignments(connection, transaction_id)
            for row in split_rows:
                category_id = int(row["category_id"])
                amount_cents = int(row["amount_cents"])
                if amount_cents <= 0:
                    raise ValueError("Split amounts must be positive")
                self._validate_category_for_transaction(connection, transaction_id, category_id)
                self._insert_assignment(
                    connection,
                    transaction_id=transaction_id,
                    category_id=category_id,
                    amount_cents=amount_cents,
                    source="split",
                )
                self._record_transaction_event(
                    connection,
                    transaction_id=transaction_id,
                    event_type="split_line_assigned",
                    source="split",
                    category_id=category_id,
                    amount_cents=amount_cents,
                )
            connection.execute(
                """
                UPDATE account_transactions
                SET reviewed = ?, ignored = 0, ignored_reason = NULL, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (1 if reviewed else int(transaction["reviewed"]), transaction_id),
            )
            self._record_transaction_event(
                connection,
                transaction_id=transaction_id,
                event_type="transaction_split",
                source="split",
                amount_cents=actual_total,
                metadata={"split_count": len(split_rows)},
            )

    def remove_transaction_split(
        self,
        transaction_id: int,
        reviewed: bool = False,
        actor_user_id: int | None = None,
    ) -> None:
        with self.connect() as connection:
            self._require_transaction(connection, transaction_id)
            previous_assignments = self._active_assignments(connection, transaction_id)
            if not previous_assignments:
                return
            if not all(row["source"] == "split" for row in previous_assignments):
                raise ValueError("Transaction does not have an active split")
            self._supersede_active_assignments(connection, transaction_id)
            connection.execute(
                """
                UPDATE account_transactions
                SET reviewed = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (1 if reviewed else 0, transaction_id),
            )
            self._record_transaction_event(
                connection,
                transaction_id=transaction_id,
                event_type="split_removed",
                metadata={"split_count": len(previous_assignments)},
            )
            context = self._notification_context_for_transaction(connection, transaction_id)
            self._insert_notification_event(
                connection,
                household_id=context["household_id"],
                budget_month_id=context["budget_month_id"],
                event_type="transaction_split_removed",
                actor_user_id=actor_user_id,
                affected_entity_type="transaction",
                affected_entity_id=transaction_id,
                title="Transaction split removed",
                message=f"{context['transaction_name']} was returned to uncategorized review.",
                severity="caution",
                metadata={
                    "transaction_id": transaction_id,
                    "previous_category_ids": [int(row["budget_category_id"]) for row in previous_assignments],
                    "reviewed": reviewed,
                },
            )

    def set_transaction_ignored(
        self,
        *,
        transaction_id: int,
        ignored: bool = True,
        reason: str | None = None,
        actor_user_id: int | None = None,
    ) -> None:
        with self.connect() as connection:
            connection.execute("DELETE FROM transaction_refunds WHERE transaction_id=?", (transaction_id,))
            self._require_transaction(connection, transaction_id)
            if ignored:
                connection.execute("DELETE FROM transaction_income WHERE transaction_id=?", (transaction_id,))
                self._supersede_active_assignments(connection, transaction_id)
            connection.execute(
                """
                UPDATE account_transactions
                SET
                    ignored = ?,
                    ignored_reason = ?,
                    reviewed = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (1 if ignored else 0, reason if ignored else None, 1 if ignored else 0, transaction_id),
            )
            self._record_transaction_event(
                connection,
                transaction_id=transaction_id,
                event_type="ignored" if ignored else "unignored",
                metadata={"reason": reason} if reason else None,
            )
            context = self._notification_context_for_transaction(connection, transaction_id)
            self._insert_notification_event(
                connection,
                household_id=context["household_id"],
                budget_month_id=context["budget_month_id"],
                event_type="transaction_ignored" if ignored else "transaction_unignored",
                actor_user_id=actor_user_id,
                affected_entity_type="transaction",
                affected_entity_id=transaction_id,
                title="Transaction ignored" if ignored else "Transaction unignored",
                message=(
                    f"{context['transaction_name']} was excluded from budget spending."
                    if ignored
                    else f"{context['transaction_name']} was returned to budget review."
                ),
                severity="important" if ignored else "caution",
                metadata={"transaction_id": transaction_id, "ignored": ignored, "reason": reason} if reason else {
                    "transaction_id": transaction_id,
                    "ignored": ignored,
                },
            )

    def create_notification_event(
        self,
        *,
        household_id: int,
        budget_month_id: int | None,
        event_type: str,
        actor_user_id: int | None,
        affected_entity_type: str,
        affected_entity_id: int | None,
        title: str,
        message: str,
        severity: str = "info",
        metadata: dict[str, object] | None = None,
    ) -> int:
        with self.connect() as connection:
            return self._insert_notification_event(
                connection,
                household_id=household_id,
                budget_month_id=budget_month_id,
                event_type=event_type,
                actor_user_id=actor_user_id,
                affected_entity_type=affected_entity_type,
                affected_entity_id=affected_entity_id,
                title=title,
                message=message,
                severity=severity,
                metadata=metadata,
            )

    def list_notification_events(
        self,
        *,
        household_id: int | None = None,
        budget_month_id: int | None = None,
        user_id: int | None = None,
        event_type: str | None = None,
        severity: str | None = None,
    ) -> list[NotificationEvent]:
        if household_id is None and budget_month_id is None:
            raise ValueError("household_id or budget_month_id is required")
        clauses: list[str] = []
        values: list[Any] = []
        if household_id is not None:
            clauses.append("household_id = ?")
            values.append(household_id)
        if budget_month_id is not None:
            clauses.append("budget_month_id = ?")
            values.append(budget_month_id)
        if event_type is not None:
            clauses.append("event_type = ?")
            values.append(event_type)
        if severity is not None:
            validate_notification_severity(severity)
            clauses.append("severity = ?")
            values.append(severity)
        where = " AND ".join(clauses)
        with self.connect() as connection:
            if user_id is not None:
                self._validate_user_for_notification_scope(
                    connection,
                    user_id=user_id,
                    household_id=household_id,
                    budget_month_id=budget_month_id,
                )
                values = [user_id] + values
                rows = connection.execute(
                    f"""
                    SELECT
                        n.*,
                        r.read_at AS viewer_read_at,
                        r.user_id AS viewer_read_by_user_id
                    FROM notification_events n
                    LEFT JOIN notification_event_reads r
                        ON r.event_id = n.id
                        AND r.user_id = ?
                    WHERE {where}
                    ORDER BY n.created_at DESC, n.id DESC
                    """,
                    values,
                ).fetchall()
                return [notification_from_row(row) for row in rows]
            rows = connection.execute(
                f"""
                SELECT
                    n.*,
                    NULL AS viewer_read_at,
                    NULL AS viewer_read_by_user_id
                FROM notification_events n
                WHERE {where}
                ORDER BY n.created_at DESC, n.id DESC
                """,
                values,
            ).fetchall()
        return [notification_from_row(row) for row in rows]

    def unread_notification_count(
        self,
        *,
        household_id: int | None = None,
        budget_month_id: int | None = None,
        user_id: int | None = None,
    ) -> int:
        if household_id is None and budget_month_id is None:
            raise ValueError("household_id or budget_month_id is required")
        if user_id is None:
            raise ValueError("user_id is required for unread notification counts")
        clauses: list[str] = ["r.event_id IS NULL"]
        values: list[Any] = []
        if household_id is not None:
            clauses.append("n.household_id = ?")
            values.append(household_id)
        if budget_month_id is not None:
            clauses.append("n.budget_month_id = ?")
            values.append(budget_month_id)
        with self.connect() as connection:
            self._validate_user_for_notification_scope(
                connection,
                user_id=user_id,
                household_id=household_id,
                budget_month_id=budget_month_id,
            )
            values = [user_id] + values
            row = connection.execute(
                f"""
                SELECT COUNT(*) AS count
                FROM notification_events n
                LEFT JOIN notification_event_reads r
                    ON r.event_id = n.id
                    AND r.user_id = ?
                WHERE {' AND '.join(clauses)}
                """,
                values,
            ).fetchone()
        return int(row["count"])

    def mark_notification_read(self, event_id: int, user_id: int) -> None:
        with self.connect() as connection:
            event = self._require_notification_event(connection, event_id)
            self._validate_user_for_household(connection, int(event["household_id"]), user_id)
            connection.execute(
                """
                INSERT INTO notification_event_reads(event_id, user_id)
                VALUES (?, ?)
                ON CONFLICT(event_id, user_id) DO NOTHING
                """,
                (event_id, user_id),
            )

    def mark_all_notifications_read(
        self,
        *,
        household_id: int | None = None,
        budget_month_id: int | None = None,
        user_id: int,
    ) -> None:
        if household_id is None and budget_month_id is None:
            raise ValueError("household_id or budget_month_id is required")
        clauses: list[str] = []
        values: list[Any] = []
        if household_id is not None:
            clauses.append("household_id = ?")
            values.append(household_id)
        if budget_month_id is not None:
            clauses.append("budget_month_id = ?")
            values.append(budget_month_id)
        with self.connect() as connection:
            self._validate_user_for_notification_scope(
                connection,
                user_id=user_id,
                household_id=household_id,
                budget_month_id=budget_month_id,
            )
            connection.execute(
                f"""
                INSERT INTO notification_event_reads(event_id, user_id)
                SELECT id, ?
                FROM notification_events
                WHERE {' AND '.join(clauses)}
                ON CONFLICT(event_id, user_id) DO NOTHING
                """,
                [user_id] + values,
            )

    def create_merchant_rule(
        self,
        *,
        household_id: int,
        merchant_match_text: str,
        category_id: int,
        priority: int = 100,
        actor_user_id: int | None = None,
        apply_to_existing_unreviewed: bool = False,
    ) -> int:
        cleaned = merchant_match_text.strip().casefold()
        if not cleaned:
            raise ValueError("merchant_match_text is required")
        with self.connect() as connection:
            self._validate_category_for_household(connection, household_id, category_id)
            category_context = self._notification_context_for_category(connection, category_id)
            existing_rule = connection.execute(
                """
                SELECT id, active
                FROM merchant_category_rules
                WHERE household_id = ?
                    AND merchant_match_text = ?
                    AND budget_category_id = ?
                """,
                (household_id, cleaned, category_id),
            ).fetchone()
            if existing_rule is not None:
                rule_id = int(existing_rule["id"])
                connection.execute(
                    """
                    UPDATE merchant_category_rules
                    SET active = 1,
                        priority = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (priority, rule_id),
                )
                reactivated = not bool(existing_rule["active"])
            else:
                rule_id = insert_and_return_id(
                    connection,
                    """
                    INSERT INTO merchant_category_rules(
                        household_id,
                        budget_category_id,
                        merchant_match_text,
                        priority
                    )
                    VALUES (?, ?, ?, ?)
                    """,
                    (household_id, category_id, cleaned, priority),
                )
                reactivated = False
            applied_count = (
                self._apply_matching_rule_to_existing_unreviewed(connection, rule_id)
                if apply_to_existing_unreviewed
                else 0
            )
            self._insert_notification_event(
                connection,
                household_id=household_id,
                budget_month_id=category_context["budget_month_id"],
                event_type="merchant_rule_created",
                actor_user_id=actor_user_id,
                affected_entity_type="merchant_rule",
                affected_entity_id=rule_id,
                title="Merchant rule created",
                message=f"Future transactions matching '{cleaned}' will use {category_context['category_name']}.",
                severity="info",
                metadata={
                    "rule_id": rule_id,
                    "category_id": category_id,
                    "merchant_match_text": cleaned,
                    "priority": priority,
                    "applied_existing_count": applied_count,
                    "reactivated": reactivated,
                },
            )
            return rule_id

    def list_merchant_rules(self, household_id: int, *, include_inactive: bool = False) -> list[MerchantRule]:
        clauses = ["r.household_id = ?"]
        values: list[Any] = [household_id]
        if not include_inactive:
            clauses.append("r.active = 1")
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    r.*,
                    c.name AS category_name
                FROM merchant_category_rules r
                JOIN budget_categories c ON c.id = r.budget_category_id
                WHERE {' AND '.join(clauses)}
                ORDER BY r.active DESC, r.priority, r.id
                """,
                values,
            ).fetchall()
        return [merchant_rule_from_row(row) for row in rows]

    def get_merchant_rule(self, rule_id: int) -> MerchantRule:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT
                    r.*,
                    c.name AS category_name
                FROM merchant_category_rules r
                JOIN budget_categories c ON c.id = r.budget_category_id
                WHERE r.id = ?
                """,
                (rule_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Merchant rule {rule_id} not found")
        return merchant_rule_from_row(row)

    def update_merchant_rule(
        self,
        *,
        rule_id: int,
        merchant_match_text: str | None = None,
        category_id: int | None = None,
        priority: int | None = None,
        active: bool | None = None,
        actor_user_id: int | None = None,
        apply_to_existing_unreviewed: bool = False,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        cleaned_match: str | None = None
        if merchant_match_text is not None:
            cleaned_match = merchant_match_text.strip().casefold()
            if not cleaned_match:
                raise ValueError("merchant_match_text is required")
            assignments.append("merchant_match_text = ?")
            values.append(cleaned_match)
        if category_id is not None:
            assignments.append("budget_category_id = ?")
            values.append(category_id)
        if priority is not None:
            assignments.append("priority = ?")
            values.append(priority)
        if active is not None:
            assignments.append("active = ?")
            values.append(1 if active else 0)
        if not assignments:
            return
        assignments.append("updated_at = CURRENT_TIMESTAMP")
        values.append(rule_id)
        with self.connect() as connection:
            before = self._require_merchant_rule(connection, rule_id)
            target_category_id = category_id if category_id is not None else int(before["budget_category_id"])
            self._validate_category_for_household(connection, int(before["household_id"]), target_category_id)
            category_context = self._notification_context_for_category(connection, target_category_id)
            connection.execute(
                f"UPDATE merchant_category_rules SET {', '.join(assignments)} WHERE id = ?",
                values,
            )
            applied_count = (
                self._apply_matching_rule_to_existing_unreviewed(connection, rule_id)
                if apply_to_existing_unreviewed
                else 0
            )
            self._insert_notification_event(
                connection,
                household_id=int(before["household_id"]),
                budget_month_id=category_context["budget_month_id"],
                event_type="merchant_rule_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="merchant_rule",
                affected_entity_id=rule_id,
                title="Merchant rule changed",
                message=f"Merchant rule '{cleaned_match or before['merchant_match_text']}' was updated.",
                severity="caution" if active is False else "info",
                metadata={
                    "rule_id": rule_id,
                    "previous_category_id": int(before["budget_category_id"]),
                    "category_id": target_category_id,
                    "merchant_match_text": cleaned_match or before["merchant_match_text"],
                    "priority": priority if priority is not None else int(before["priority"]),
                    "active": active if active is not None else bool(before["active"]),
                    "applied_existing_count": applied_count,
                },
            )

    def delete_merchant_rule(self, *, rule_id: int, actor_user_id: int | None = None) -> None:
        with self.connect() as connection:
            before = self._require_merchant_rule(connection, rule_id)
            category_context = self._notification_context_for_category(connection, int(before["budget_category_id"]))
            connection.execute(
                """
                UPDATE merchant_category_rules
                SET active = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (rule_id,),
            )
            self._insert_notification_event(
                connection,
                household_id=int(before["household_id"]),
                budget_month_id=category_context["budget_month_id"],
                event_type="merchant_rule_archived",
                actor_user_id=actor_user_id,
                affected_entity_type="merchant_rule",
                affected_entity_id=rule_id,
                title="Merchant rule archived",
                message=f"Merchant rule '{before['merchant_match_text']}' was archived.",
                severity="caution",
                metadata={
                    "rule_id": rule_id,
                    "category_id": int(before["budget_category_id"]),
                    "merchant_match_text": before["merchant_match_text"],
                    "previously_active": bool(before["active"]),
                    "active": False,
                },
            )

    def update_plaid_item_cursor(self, plaid_item_id: int, sync_cursor: str | None) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE plaid_items
                SET sync_cursor = ?, status = 'connected', updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (sync_cursor, plaid_item_id),
            )

    def record_plaid_sync_error(
        self,
        *,
        plaid_item_id: int,
        sync_type: str,
        error_code: str | None,
        error_message: str,
    ) -> int:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE plaid_items
                SET
                    status = 'error',
                    last_error_code = ?,
                    last_error_message = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (error_code, error_message, plaid_item_id),
            )
            return insert_and_return_id(
                connection,
                """
                INSERT INTO plaid_sync_errors(
                    plaid_item_id,
                    sync_type,
                    error_code,
                    error_message
                )
                VALUES (?, ?, ?, ?)
                """,
                (plaid_item_id, sync_type, error_code, error_message),
            )

    def list_plaid_sync_errors(self, plaid_item_id: int) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM plaid_sync_errors
                WHERE plaid_item_id = ?
                ORDER BY occurred_at, id
                """,
                (plaid_item_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_income(
        self,
        *,
        budget_month_id: int,
        name: str,
        kind: str,
        planned_cents: int,
        received_cents: int = 0,
        actor_user_id: int | None = None,
    ) -> int:
        name = clean_required_text(name, "name")
        validate_income_kind(kind)
        validate_nonnegative_cents(planned_cents, "planned_cents")
        validate_nonnegative_cents(received_cents, "received_cents")
        with self.connect() as connection:
            context = self._notification_context_for_budget_month(connection, budget_month_id)
            income_id = insert_and_return_id(
                connection,
                """
                INSERT INTO income_plan(budget_month_id, name, kind, planned_cents, received_cents)
                VALUES (?, ?, ?, ?, ?)
                """,
                (budget_month_id, name, kind, planned_cents, received_cents),
            )
            self._insert_notification_event(
                connection,
                household_id=context["household_id"],
                budget_month_id=budget_month_id,
                event_type="income_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="income",
                affected_entity_id=income_id,
                title="Income changed",
                message=f"{name} was added to planned income.",
                severity="info",
                metadata={
                    "income_id": income_id,
                    "kind": kind,
                    "planned_cents": planned_cents,
                    "received_cents": received_cents,
                    "action": "created",
                },
            )
            return income_id

    def update_income(
        self,
        *,
        income_id: int,
        name: str | None = None,
        kind: str | None = None,
        planned_cents: int | None = None,
        received_cents: int | None = None,
        actor_user_id: int | None = None,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        if name is not None:
            name = clean_required_text(name, "name")
            assignments.append("name = ?")
            values.append(name)
        if kind is not None:
            validate_income_kind(kind)
            assignments.append("kind = ?")
            values.append(kind)
        if planned_cents is not None:
            validate_nonnegative_cents(planned_cents, "planned_cents")
            assignments.append("planned_cents = ?")
            values.append(planned_cents)
        if received_cents is not None:
            validate_nonnegative_cents(received_cents, "received_cents")
            assignments.append("received_cents = ?")
            values.append(received_cents)
        if not assignments:
            return
        values.append(income_id)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            before = self._notification_context_for_income(connection, income_id)
            if received_cents is not None:
                linked = connection.execute("SELECT linked_received_cents FROM income_totals WHERE id=?", (income_id,)).fetchone()[0]
                if received_cents < linked:
                    raise ValueError("Received amount includes linked deposits. Unlink a deposit from Transaction Detail before reducing it below those deposits.")
                values[assignments.index("received_cents = ?")] = received_cents - linked
            connection.execute(f"UPDATE income_plan SET {', '.join(assignments)} WHERE id = ?", values)
            self._insert_notification_event(
                connection,
                household_id=before["household_id"],
                budget_month_id=before["budget_month_id"],
                event_type="income_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="income",
                affected_entity_id=income_id,
                title="Income changed",
                message=f"{name or before['name']} was updated in planned income.",
                severity="caution",
                metadata={
                    "income_id": income_id,
                    "previous_name": before["name"],
                    "previous_kind": before["kind"],
                    "previous_planned_cents": int(before["planned_cents"]),
                    "previous_received_cents": int(before["received_cents"]),
                    "action": "updated",
                },
            )

    def remove_income(self, *, income_id: int, actor_user_id: int | None = None) -> None:
        with self.connect() as connection:
            before = self._notification_context_for_income(connection, income_id)
            connection.execute("UPDATE account_transactions SET reviewed=0 WHERE id IN (SELECT transaction_id FROM transaction_income WHERE income_id=?)", (income_id,))
            connection.execute("DELETE FROM income_plan WHERE id = ?", (income_id,))
            self._insert_notification_event(
                connection,
                household_id=before["household_id"],
                budget_month_id=before["budget_month_id"],
                event_type="income_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="income",
                affected_entity_id=income_id,
                title="Income changed",
                message=f"{before['name']} was removed from planned income.",
                severity="caution",
                metadata={"income_id": income_id, "action": "removed"},
            )

    def add_budget_group(
        self,
        *,
        budget_month_id: int,
        name: str,
        display_order: int = 0,
        actor_user_id: int | None = None,
    ) -> int:
        name = clean_required_text(name, "name")
        with self.connect() as connection:
            context = self._notification_context_for_budget_month(connection, budget_month_id)
            group_id = insert_and_return_id(
                connection,
                "INSERT INTO budget_groups(budget_month_id, name, display_order) VALUES (?, ?, ?)",
                (budget_month_id, name, display_order),
            )
            self._insert_notification_event(
                connection,
                household_id=context["household_id"],
                budget_month_id=budget_month_id,
                event_type="budget_group_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="budget_group",
                affected_entity_id=group_id,
                title="Budget group changed",
                message=f"{name} was added to the budget.",
                severity="info",
                metadata={"budget_group_id": group_id, "action": "created"},
            )
            return group_id

    def update_budget_group(
        self,
        *,
        budget_group_id: int,
        name: str | None = None,
        display_order: int | None = None,
        archived: bool | None = None,
        actor_user_id: int | None = None,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        if name is not None:
            name = clean_required_text(name, "name")
            assignments.append("name = ?")
            values.append(name)
        if display_order is not None:
            assignments.append("display_order = ?")
            values.append(display_order)
        if archived is not None:
            assignments.append("archived = ?")
            values.append(1 if archived else 0)
        if not assignments:
            return
        values.append(budget_group_id)
        with self.connect() as connection:
            before = self._notification_context_for_budget_group(connection, budget_group_id)
            if archived:
                active_categories = connection.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM budget_categories
                    WHERE budget_group_id = ? AND archived = 0
                    """,
                    (budget_group_id,),
                ).fetchone()
                if int(active_categories["count"]) > 0:
                    raise ValueError("Archive active categories before archiving a budget group")
            connection.execute(f"UPDATE budget_groups SET {', '.join(assignments)} WHERE id = ?", values)
            self._insert_notification_event(
                connection,
                household_id=before["household_id"],
                budget_month_id=before["budget_month_id"],
                event_type="budget_group_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="budget_group",
                affected_entity_id=budget_group_id,
                title="Budget group changed",
                message=f"{name or before['group_name']} was updated.",
                severity="info",
                metadata={"budget_group_id": budget_group_id, "action": "updated", "archived": archived},
            )

    def add_category(
        self,
        *,
        budget_group_id: int,
        name: str,
        planned_cents: int,
        display_order: int = 0,
        actor_user_id: int | None = None,
    ) -> int:
        name = clean_required_text(name, "name")
        validate_nonnegative_cents(planned_cents, "planned_cents")
        with self.connect() as connection:
            context = self._notification_context_for_budget_group(connection, budget_group_id)
            if context["group_archived"]:
                raise ValueError("Cannot add a category to an archived budget group")
            category_id = insert_and_return_id(
                connection,
                """
                INSERT INTO budget_categories(budget_group_id, name, planned_cents, display_order)
                VALUES (?, ?, ?, ?)
                """,
                (budget_group_id, name, planned_cents, display_order),
            )
            self._insert_notification_event(
                connection,
                household_id=context["household_id"],
                budget_month_id=context["budget_month_id"],
                event_type="category_created",
                actor_user_id=actor_user_id,
                affected_entity_type="category",
                affected_entity_id=category_id,
                title="Category created",
                message=f"{name} was added to the budget.",
                severity="info",
                metadata={"category_id": category_id, "planned_cents": planned_cents},
            )
            return category_id

    def update_category(
        self,
        *,
        category_id: int,
        name: str | None = None,
        budget_group_id: int | None = None,
        planned_cents: int | None = None,
        display_order: int | None = None,
        archived: bool | None = None,
        actor_user_id: int | None = None,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        if name is not None:
            name = clean_required_text(name, "name")
            assignments.append("name = ?")
            values.append(name)
        if budget_group_id is not None:
            assignments.append("budget_group_id = ?")
            values.append(budget_group_id)
        if planned_cents is not None:
            validate_nonnegative_cents(planned_cents, "planned_cents")
            assignments.append("planned_cents = ?")
            values.append(planned_cents)
        if display_order is not None:
            assignments.append("display_order = ?")
            values.append(display_order)
        if archived is not None:
            assignments.append("archived = ?")
            values.append(1 if archived else 0)
        if not assignments:
            return
        values.append(category_id)
        with self.connect() as connection:
            before = self._notification_context_for_category(connection, category_id)
            if archived is False and connection.execute("SELECT 1 FROM reserve_funds f JOIN budget_categories c ON c.reserve_fund_id=f.id WHERE c.id=? AND f.archived=1", (category_id,)).fetchone():
                raise ValueError("Restore the provision fund before restoring its budget category")
            if budget_group_id is not None:
                target = self._notification_context_for_budget_group(connection, budget_group_id)
                if target["budget_month_id"] != before["budget_month_id"]:
                    raise ValueError("Category can only move within the same budget month")
                if target["group_archived"]:
                    raise ValueError("Cannot move a category to an archived budget group")
            elif archived is False and before["group_archived"]:
                raise ValueError("Restore the budget group before restoring its categories")
            connection.execute(
                f"UPDATE budget_categories SET {', '.join(assignments)} WHERE id = ?",
                values,
            )
            category_name = name if name is not None else str(before["category_name"])
            if planned_cents is not None and int(before["planned_cents"]) != planned_cents:
                self._insert_notification_event(
                    connection,
                    household_id=before["household_id"],
                    budget_month_id=before["budget_month_id"],
                    event_type="category_funding_changed",
                    actor_user_id=actor_user_id,
                    affected_entity_type="category",
                    affected_entity_id=category_id,
                    title="Category funding changed",
                    message=f"{category_name} funding changed from {before['planned_cents']} cents to {planned_cents} cents.",
                    severity="caution",
                    metadata={
                        "category_id": category_id,
                        "previous_planned_cents": int(before["planned_cents"]),
                        "planned_cents": planned_cents,
                    },
                )
            if archived is True and not bool(before["archived"]):
                self._insert_notification_event(
                    connection,
                    household_id=before["household_id"],
                    budget_month_id=before["budget_month_id"],
                    event_type="category_archived",
                    actor_user_id=actor_user_id,
                    affected_entity_type="category",
                    affected_entity_id=category_id,
                    title="Category archived",
                    message=f"{category_name} was archived.",
                    severity="important",
                    metadata={"category_id": category_id},
                )

    def record_spending(
        self,
        *,
        category_id: int,
        amount_cents: int,
        occurred_on: date,
        note: str | None = None,
    ) -> int:
        validate_positive_cents(amount_cents, "amount_cents")
        with self.connect() as connection:
            context = self._notification_context_for_category(connection, category_id)
            if bool(context["archived"]) or bool(context["group_archived"]):
                raise ValueError("Cannot record spending against an archived category")
            if connection.execute("SELECT reserve_fund_id FROM budget_categories WHERE id=?", (category_id,)).fetchone()[0] is not None:
                raise ValueError("Use Set aside for provision funding, or categorize an actual bank transaction for fund spending")
            return insert_and_return_id(
                connection,
                """
                INSERT INTO manual_spending(budget_category_id, amount_cents, occurred_on, note)
                VALUES (?, ?, ?, ?)
                """,
                (category_id, amount_cents, occurred_on.isoformat(), note),
            )

    def add_expected_bill(
        self,
        *,
        budget_month_id: int,
        name: str,
        amount_cents: int,
        due_on: date,
        paid: bool = False,
        actor_user_id: int | None = None,
        reserve_fund_id: int | None = None,
        budget_category_id: int | None = None,
    ) -> int:
        name = clean_required_text(name, "name")
        validate_positive_cents(amount_cents, "amount_cents")
        with self.connect() as connection:
            context = self._notification_context_for_budget_month(connection, budget_month_id)
            self._validate_bill_budget_link(connection, budget_month_id, budget_category_id, reserve_fund_id)
            if reserve_fund_id is not None:
                fund = self._require_fund(connection, reserve_fund_id, context["household_id"])
                if fund["archived"]:
                    raise ValueError("Cannot link a new bill to an archived provision fund")
            bill_id = insert_and_return_id(
                connection,
                """
                INSERT INTO expected_bills(budget_month_id, name, amount_cents, due_on, paid, reserve_fund_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (budget_month_id, name, amount_cents, due_on.isoformat(), 1 if paid else 0, reserve_fund_id),
            )
            if budget_category_id is not None:
                connection.execute("UPDATE expected_bills SET budget_category_id=? WHERE id=?", (budget_category_id, bill_id))
            self._insert_notification_event(
                connection,
                household_id=context["household_id"],
                budget_month_id=budget_month_id,
                event_type="bill_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="expected_bill",
                affected_entity_id=bill_id,
                title="Bill changed",
                message=f"{name} was added as an expected bill.",
                severity="caution",
                metadata={"bill_id": bill_id, "amount_cents": amount_cents, "due_on": due_on.isoformat(), "action": "created"},
            )
            return bill_id

    def update_expected_bill(
        self,
        *,
        bill_id: int,
        name: str | None = None,
        amount_cents: int | None = None,
        due_on: date | None = None,
        paid: bool | None = None,
        actor_user_id: int | None = None,
        reserve_fund_id=UNCHANGED,
        budget_category_id=UNCHANGED,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        if name is not None:
            name = clean_required_text(name, "name")
            assignments.append("name = ?")
            values.append(name)
        if amount_cents is not None:
            validate_positive_cents(amount_cents, "amount_cents")
            assignments.append("amount_cents = ?")
            values.append(amount_cents)
        if due_on is not None:
            assignments.append("due_on = ?")
            values.append(due_on.isoformat())
        if paid is not None:
            assignments.append("paid = ?")
            values.append(1 if paid else 0)
        if reserve_fund_id is not UNCHANGED:
            assignments.append("reserve_fund_id = ?")
            values.append(reserve_fund_id)
        if budget_category_id is not UNCHANGED:
            assignments.append("budget_category_id = ?")
            values.append(budget_category_id)
        if not assignments:
            return
        values.append(bill_id)
        with self.connect() as connection:
            before = self._notification_context_for_bill(connection, bill_id)
            if budget_category_id is not UNCHANGED or reserve_fund_id is not UNCHANGED:
                self._validate_bill_budget_link(
                    connection, before["budget_month_id"],
                    before["budget_category_id"] if budget_category_id is UNCHANGED else budget_category_id,
                    before["reserve_fund_id"] if reserve_fund_id is UNCHANGED else reserve_fund_id,
                )
            if reserve_fund_id is not UNCHANGED and reserve_fund_id is not None:
                fund = self._require_fund(connection, reserve_fund_id, before["household_id"])
                if fund["archived"]:
                    raise ValueError("Cannot link a bill to an archived provision fund")
            connection.execute(f"UPDATE expected_bills SET {', '.join(assignments)} WHERE id = ?", values)
            self._insert_notification_event(
                connection,
                household_id=before["household_id"],
                budget_month_id=before["budget_month_id"],
                event_type="bill_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="expected_bill",
                affected_entity_id=bill_id,
                title="Bill changed",
                message=f"{name or before['name']} was updated.",
                severity="caution",
                metadata={
                    "bill_id": bill_id,
                    "previous_amount_cents": int(before["amount_cents"]),
                    "previous_due_on": before["due_on"],
                    "action": "updated",
                },
            )

    @staticmethod
    def _validate_bill_budget_link(connection, month_id, category_id, fund_id):
        if category_id is None:
            return
        if fund_id is not None:
            raise ValueError("Choose either a budget category or a Provision Fund for this bill.")
        if connection.execute(
            """SELECT c.id FROM budget_categories c JOIN budget_groups g ON g.id=c.budget_group_id
               WHERE c.id=? AND g.budget_month_id=? AND g.archived=0 AND c.archived=0 AND c.reserve_fund_id IS NULL""",
            (category_id, month_id),
        ).fetchone() is None:
            raise ValueError("Choose an active spending category from this bill's budget month.")

    def match_bill_budget(self, transaction_id, household_id, actor_user_id, confirmed=None):
        from .bill_budget import match_bill_budget
        return match_bill_budget(self, transaction_id, household_id, actor_user_id, confirmed)

    def remove_expected_bill(self, *, bill_id: int, actor_user_id: int | None = None) -> None:
        with self.connect() as connection:
            before = self._notification_context_for_bill(connection, bill_id)
            connection.execute("DELETE FROM expected_bills WHERE id = ?", (bill_id,))
            self._insert_notification_event(
                connection,
                household_id=before["household_id"],
                budget_month_id=before["budget_month_id"],
                event_type="bill_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="expected_bill",
                affected_entity_id=bill_id,
                title="Bill changed",
                message=f"{before['name']} was removed from expected bills.",
                severity="caution",
                metadata={"bill_id": bill_id, "action": "removed"},
            )

    def add_payday(
        self,
        *,
        household_id: int,
        payday_date: date,
        actor_user_id: int | None = None,
    ) -> int:
        with self.connect() as connection:
            self._require_household(connection, household_id)
            existing = connection.execute(
                "SELECT id FROM paydays WHERE household_id = ? AND payday_date = ?",
                (household_id, payday_date.isoformat()),
            ).fetchone()
            if existing is not None:
                return int(existing["id"])
            payday_id = insert_and_return_id(
                connection,
                "INSERT INTO paydays(household_id, payday_date) VALUES (?, ?)",
                (household_id, payday_date.isoformat()),
            )
            self._insert_notification_event(
                connection,
                household_id=household_id,
                budget_month_id=None,
                event_type="payday_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="payday",
                affected_entity_id=payday_id,
                title="Payday changed",
                message=f"{payday_date.isoformat()} was added as a payday.",
                severity="caution",
                metadata={"payday_id": payday_id, "payday_date": payday_date.isoformat(), "action": "created"},
            )
            return payday_id

    def update_payday(
        self,
        *,
        payday_id: int,
        payday_date: date,
        actor_user_id: int | None = None,
    ) -> None:
        with self.connect() as connection:
            before = self._notification_context_for_payday(connection, payday_id)
            connection.execute(
                "UPDATE paydays SET payday_date = ? WHERE id = ?",
                (payday_date.isoformat(), payday_id),
            )
            self._insert_notification_event(
                connection,
                household_id=before["household_id"],
                budget_month_id=None,
                event_type="payday_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="payday",
                affected_entity_id=payday_id,
                title="Payday changed",
                message=f"Payday moved from {before['payday_date']} to {payday_date.isoformat()}.",
                severity="caution",
                metadata={"payday_id": payday_id, "previous_payday_date": before["payday_date"], "payday_date": payday_date.isoformat(), "action": "updated"},
            )

    def remove_payday(self, *, payday_id: int, actor_user_id: int | None = None) -> None:
        with self.connect() as connection:
            before = self._notification_context_for_payday(connection, payday_id)
            connection.execute("DELETE FROM paydays WHERE id = ?", (payday_id,))
            self._insert_notification_event(
                connection,
                household_id=before["household_id"],
                budget_month_id=None,
                event_type="payday_changed",
                actor_user_id=actor_user_id,
                affected_entity_type="payday",
                affected_entity_id=payday_id,
                title="Payday changed",
                message=f"{before['payday_date']} was removed from paydays.",
                severity="caution",
                metadata={"payday_id": payday_id, "action": "removed"},
            )

    def get_summary(self, budget_month_id: int, today: date) -> BudgetSummary:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            snapshot = self._load_snapshot(budget_month_id)
            household_id = snapshot["budget_month"]["household_id"]
            funds = cash_context(connection, household_id, budget_month_id, today)
        paydays = [date.fromisoformat(funds["next_payday"])] if funds["next_payday"] else []
        return summarize_budget(
            budget_month_id=budget_month_id,
            month=snapshot["budget_month"]["month"],
            income_lines=snapshot["income_lines"],
            categories=snapshot["categories"],
            included_account_balance_cents=snapshot["included_account_balance_cents"],
            expected_bills=snapshot["expected_bills"],
            paydays=paydays,
            today=today,
            low_cushion_daily_cents=snapshot["budget_month"]["low_cushion_daily_cents"],
            reserved_cash_cents=funds["reserved_cash_cents"],
            reserve_covered_bills_cents=funds["reserve_covered_bills_cents"],
            reserve_issues=tuple(funds["issues"]),
            overdrawn_fund_issues=funds["overdrawn_issues"],
        )


    def _active_assignments(self, connection: sqlite3.Connection, transaction_id: int) -> list[sqlite3.Row]:
        return connection.execute(
            """
            SELECT *
            FROM transaction_category_assignments
            WHERE transaction_id = ? AND active = 1
            ORDER BY id
            """,
            (transaction_id,),
        ).fetchall()

    def _category_name(self, connection: sqlite3.Connection, category_id: int) -> str:
        row = connection.execute(
            "SELECT name FROM budget_categories WHERE id = ?",
            (category_id,),
        ).fetchone()
        return str(row["name"]) if row is not None else f"Category #{category_id}"

    def _notification_context_for_budget_group(
        self,
        connection: sqlite3.Connection,
        budget_group_id: int,
    ) -> dict[str, Any]:
        row = connection.execute(
            """
            SELECT b.household_id, b.id AS budget_month_id, g.name AS group_name, g.archived AS group_archived
            FROM budget_groups g
            JOIN budget_months b ON b.id = g.budget_month_id
            WHERE g.id = ?
            """,
            (budget_group_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Budget group {budget_group_id} not found")
        return dict(row)

    def _notification_context_for_budget_month(
        self,
        connection: sqlite3.Connection,
        budget_month_id: int,
    ) -> dict[str, Any]:
        row = connection.execute(
            "SELECT household_id, id AS budget_month_id, month FROM budget_months WHERE id = ?",
            (budget_month_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Budget month {budget_month_id} not found")
        return dict(row)

    def _notification_context_for_income(
        self,
        connection: sqlite3.Connection,
        income_id: int,
    ) -> dict[str, Any]:
        row = connection.execute(
            """
            SELECT
                b.household_id,
                b.id AS budget_month_id,
                i.name,
                i.kind,
                i.planned_cents,
                i.received_cents
            FROM income_plan i
            JOIN budget_months b ON b.id = i.budget_month_id
            WHERE i.id = ?
            """,
            (income_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Income {income_id} not found")
        return dict(row)

    def _notification_context_for_bill(
        self,
        connection: sqlite3.Connection,
        bill_id: int,
    ) -> dict[str, Any]:
        row = connection.execute(
            """
            SELECT
                b.household_id,
                b.id AS budget_month_id,
                eb.name,
                eb.amount_cents,
                eb.due_on,
                eb.paid,
                eb.reserve_fund_id,
                eb.budget_category_id
            FROM expected_bills eb
            JOIN budget_months b ON b.id = eb.budget_month_id
            WHERE eb.id = ?
            """,
            (bill_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Expected bill {bill_id} not found")
        return dict(row)

    def _notification_context_for_payday(
        self,
        connection: sqlite3.Connection,
        payday_id: int,
    ) -> dict[str, Any]:
        row = connection.execute(
            "SELECT household_id, payday_date FROM paydays WHERE id = ?",
            (payday_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Payday {payday_id} not found")
        return dict(row)

    def _notification_context_for_category(
        self,
        connection: sqlite3.Connection,
        category_id: int,
    ) -> dict[str, Any]:
        row = connection.execute(
            """
            SELECT
                b.household_id,
                b.id AS budget_month_id,
                c.name AS category_name,
                c.planned_cents,
                c.archived,
                g.archived AS group_archived
            FROM budget_categories c
            JOIN budget_groups g ON g.id = c.budget_group_id
            JOIN budget_months b ON b.id = g.budget_month_id
            WHERE c.id = ?
            """,
            (category_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Category {category_id} not found")
        return dict(row)

    def _notification_context_for_transaction(
        self,
        connection: sqlite3.Connection,
        transaction_id: int,
    ) -> dict[str, Any]:
        row = connection.execute(
            """
            SELECT
                b.household_id,
                (SELECT budget_month_id FROM transaction_budget_months WHERE transaction_id=t.id) AS budget_month_id,
                t.name AS transaction_name
            FROM account_transactions t
            JOIN cash_accounts a ON a.id = t.cash_account_id
            JOIN budget_months b ON b.id = a.budget_month_id
            WHERE t.id = ?
            """,
            (transaction_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Transaction {transaction_id} not found")
        return dict(row)

    def _insert_notification_event(
        self,
        connection: sqlite3.Connection,
        *,
        household_id: int,
        budget_month_id: int | None,
        event_type: str,
        actor_user_id: int | None,
        affected_entity_type: str,
        affected_entity_id: int | None,
        title: str,
        message: str,
        severity: str,
        metadata: dict[str, object] | None = None,
    ) -> int:
        validate_notification_severity(severity)
        if actor_user_id is not None:
            self._validate_user_for_household(connection, household_id, actor_user_id)
        return insert_and_return_id(
            connection,
            """
            INSERT INTO notification_events(
                household_id,
                budget_month_id,
                event_type,
                actor_user_id,
                affected_entity_type,
                affected_entity_id,
                title,
                message,
                severity,
                metadata
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                household_id,
                budget_month_id,
                event_type,
                actor_user_id,
                affected_entity_type,
                affected_entity_id,
                title,
                message,
                severity,
                json_dumps(sanitize_notification_metadata(metadata or {})),
            ),
        )

    def _validate_user_for_household(
        self,
        connection: sqlite3.Connection,
        household_id: int,
        user_id: int,
    ) -> None:
        row = connection.execute(
            "SELECT id FROM users WHERE id = ? AND household_id = ? AND removed_at IS NULL",
            (user_id, household_id),
        ).fetchone()
        if row is None:
            raise ValueError("actor_user_id must belong to the household")

    def _require_household(self, connection: sqlite3.Connection, household_id: int) -> None:
        row = connection.execute(
            "SELECT id FROM households WHERE id = ?",
            (household_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Household {household_id} not found")

    def _require_budget_month(self, connection: sqlite3.Connection, budget_month_id: int) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM budget_months WHERE id = ?",
            (budget_month_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Budget month {budget_month_id} not found")
        return row

    def _copy_budget_month_structure(
        self,
        connection: sqlite3.Connection,
        *,
        source_budget_month_id: int,
        target_budget_month_id: int,
        target_month: str,
    ) -> None:
        income_rows = connection.execute(
            "SELECT * FROM income_plan WHERE budget_month_id = ? ORDER BY id",
            (source_budget_month_id,),
        ).fetchall()
        for row in income_rows:
            connection.execute(
                """
                INSERT INTO income_plan(budget_month_id, name, kind, planned_cents, received_cents)
                VALUES (?, ?, ?, ?, ?)
                """,
                (target_budget_month_id, row["name"], row["kind"], row["planned_cents"], 0),
            )

        group_id_map: dict[int, int] = {}
        group_rows = connection.execute(
            "SELECT * FROM budget_groups WHERE budget_month_id = ? AND archived = 0 ORDER BY display_order, id",
            (source_budget_month_id,),
        ).fetchall()
        for row in group_rows:
            new_group_id = insert_and_return_id(
                connection,
                "INSERT INTO budget_groups(budget_month_id, name, display_order, archived) VALUES (?, ?, ?, 0)",
                (target_budget_month_id, row["name"], row["display_order"]),
            )
            group_id_map[int(row["id"])] = new_group_id

        category_rows = connection.execute(
            """
            SELECT *
            FROM budget_categories
            WHERE budget_group_id IN (
                SELECT id FROM budget_groups WHERE budget_month_id = ?
            )
                AND archived = 0
                AND NOT EXISTS (SELECT 1 FROM reserve_funds f WHERE f.id=budget_categories.reserve_fund_id AND f.archived=1)
            ORDER BY display_order, id
            """,
            (source_budget_month_id,),
        ).fetchall()
        category_id_map = {}
        for row in category_rows:
            new_group_id = group_id_map.get(int(row["budget_group_id"]))
            if new_group_id is None:
                continue
            category_id_map[row["id"]] = insert_and_return_id(
                connection,
                """
                INSERT INTO budget_categories(budget_group_id, name, planned_cents, archived, display_order, reserve_fund_id)
                VALUES (?, ?, ?, 0, ?, ?)
                """,
                (new_group_id, row["name"], row["planned_cents"], row["display_order"], row["reserve_fund_id"]),
            )

        bill_rows = connection.execute(
            "SELECT * FROM expected_bills WHERE budget_month_id = ? ORDER BY due_on, id",
            (source_budget_month_id,),
        ).fetchall()
        for row in bill_rows:
            connection.execute(
                """
                INSERT INTO expected_bills(budget_month_id, name, amount_cents, due_on, paid, reserve_fund_id, budget_category_id)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    target_budget_month_id,
                    row["name"],
                    row["amount_cents"],
                    same_day_in_month(row["due_on"], target_month),
                    row["reserve_fund_id"],
                    category_id_map.get(row["budget_category_id"]),
                ),
            )

    def _require_notification_event(self, connection: sqlite3.Connection, event_id: int) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM notification_events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Notification event {event_id} not found")
        return row

    def _require_merchant_rule(self, connection: sqlite3.Connection, rule_id: int) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM merchant_category_rules WHERE id = ?",
            (rule_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Merchant rule {rule_id} not found")
        return row

    def _validate_user_for_notification_scope(
        self,
        connection: sqlite3.Connection,
        *,
        user_id: int,
        household_id: int | None,
        budget_month_id: int | None,
    ) -> None:
        if household_id is not None:
            self._validate_user_for_household(connection, household_id, user_id)
            return
        if budget_month_id is not None:
            row = connection.execute(
                """
                SELECT household_id
                FROM budget_months
                WHERE id = ?
                """,
                (budget_month_id,),
            ).fetchone()
            if row is None:
                raise LookupError(f"Budget month {budget_month_id} not found")
            self._validate_user_for_household(connection, int(row["household_id"]), user_id)

    def _transaction_detail_from_row(self, connection: sqlite3.Connection, row: sqlite3.Row) -> TransactionDetail:
        transaction_id = int(row["id"])
        budget = connection.execute("SELECT b.id,b.month FROM transaction_budget_months m JOIN budget_months b ON b.id=m.budget_month_id WHERE m.transaction_id=?", (transaction_id,)).fetchone()
        income = connection.execute("SELECT i.id,i.name FROM transaction_income r JOIN income_plan i ON i.id=r.income_id WHERE r.transaction_id=?", (transaction_id,)).fetchone()
        refund = connection.execute("SELECT budget_category_id FROM transaction_refunds WHERE transaction_id=?", (transaction_id,)).fetchone()
        assignment_rows = connection.execute(
            """
            SELECT *
            FROM transaction_category_assignments
            WHERE transaction_id = ? AND active = 1
            ORDER BY id
            """,
            (transaction_id,),
        ).fetchall()
        event_rows = connection.execute(
            """
            SELECT *
            FROM transaction_categorization_events
            WHERE transaction_id = ?
            ORDER BY created_at, id
            """,
            (transaction_id,),
        ).fetchall()
        suggestion = self._suggestion_for_transaction(connection, row, assignment_rows)
        return TransactionDetail(
            transaction=transaction_from_row(row),
            assignments=tuple(assignment_from_row(item) for item in assignment_rows),
            audit_events=tuple(dict(item) for item in event_rows),
            suggested_category_id=suggestion["category_id"],
            suggestion_source=suggestion["source"],
            suggestion_reason=suggestion["reason"],
            matching_rule_id=suggestion["rule_id"],
            refund_category_id=refund[0] if refund else None,
            budget_month_id=budget['id'] if budget else None,
            budget_month=budget['month'] if budget else None,
            income_id=income['id'] if income else None,
            income_name=income['name'] if income else None,
        )

    def _require_transaction(self, connection: sqlite3.Connection, transaction_id: int) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM account_transactions WHERE id = ?",
            (transaction_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Transaction {transaction_id} not found")
        return row

    def _validate_category_for_transaction(
        self,
        connection: sqlite3.Connection,
        transaction_id: int,
        category_id: int,
    ) -> None:
        row = connection.execute(
            """
            SELECT c.id
            FROM budget_categories c
            JOIN budget_groups g ON g.id = c.budget_group_id
            JOIN transaction_budget_months m ON m.budget_month_id = g.budget_month_id
            JOIN account_transactions t ON t.id = m.transaction_id
            WHERE t.id = ? AND c.id = ? AND c.archived = 0 AND g.archived = 0
                AND NOT EXISTS (SELECT 1 FROM reserve_funds f WHERE f.id=c.reserve_fund_id AND f.archived=1)
            """,
            (transaction_id, category_id),
        ).fetchone()
        if row is None:
            raise ValueError("Category must belong to the transaction budget month and be active")

    def _validate_category_for_household(
        self,
        connection: sqlite3.Connection,
        household_id: int,
        category_id: int,
    ) -> None:
        row = connection.execute(
            """
            SELECT c.id
            FROM budget_categories c
            JOIN budget_groups g ON g.id = c.budget_group_id
            JOIN budget_months b ON b.id = g.budget_month_id
            WHERE b.household_id = ? AND c.id = ? AND c.archived = 0 AND g.archived = 0
                AND NOT EXISTS (SELECT 1 FROM reserve_funds f WHERE f.id=c.reserve_fund_id AND f.archived=1)
            """,
            (household_id, category_id),
        ).fetchone()
        if row is None:
            raise ValueError("Category must belong to the household and be active")

    def _supersede_active_assignments(self, connection: sqlite3.Connection, transaction_id: int) -> None:
        connection.execute(
            """
            UPDATE transaction_category_assignments
            SET active = 0, superseded_at = CURRENT_TIMESTAMP
            WHERE transaction_id = ? AND active = 1
            """,
            (transaction_id,),
        )

    def _insert_assignment(
        self,
        connection: sqlite3.Connection,
        *,
        transaction_id: int,
        category_id: int,
        amount_cents: int,
        source: str,
    ) -> int:
        if amount_cents <= 0:
            raise ValueError("Assignment amount must be positive")
        return insert_and_return_id(
            connection,
            """
            INSERT INTO transaction_category_assignments(
                transaction_id,
                budget_category_id,
                amount_cents,
                source
            )
            VALUES (?, ?, ?, ?)
            """,
            (transaction_id, category_id, amount_cents, source),
        )

    def _suggestion_for_transaction(
        self,
        connection: sqlite3.Connection,
        transaction: sqlite3.Row,
        assignment_rows: Iterable[sqlite3.Row],
    ) -> dict[str, Any]:
        assignments = tuple(assignment_rows)
        if transaction["ignored"]:
            return {"category_id": None, "source": "ignored", "reason": "Ignored transaction", "rule_id": None}
        if len(assignments) == 1:
            assignment = assignments[0]
            return {
                "category_id": int(assignment["budget_category_id"]),
                "source": str(assignment["source"]),
                "reason": f"Saved {assignment['source']} assignment",
                "rule_id": None,
            }
        if len(assignments) > 1:
            return {"category_id": None, "source": "split", "reason": "Split transaction", "rule_id": None}
        rule = self._best_matching_rule_for_transaction(connection, transaction)
        if rule is not None:
            return {
                "category_id": int(rule["budget_category_id"]),
                "source": "rule",
                "reason": f"Matches merchant rule '{rule['merchant_match_text']}'",
                "rule_id": int(rule["id"]),
            }
        if transaction["category_hint"]:
            return {
                "category_id": None,
                "source": "plaid_hint",
                "reason": str(transaction["category_hint"]),
                "rule_id": None,
            }
        return {"category_id": None, "source": None, "reason": None, "rule_id": None}

    def _transaction_match_text(self, transaction: sqlite3.Row) -> str:
        return " ".join(
            value
            for value in (transaction["merchant_name"], transaction["name"])
            if value
        ).casefold()

    def _best_matching_rule_for_transaction(
        self,
        connection: sqlite3.Connection,
        transaction: sqlite3.Row,
    ) -> sqlite3.Row | None:
        if transaction["amount_cents"] >= 0:
            return None
        haystack = self._transaction_match_text(transaction)
        if not haystack:
            return None
        rule_rows = connection.execute(
            """
            SELECT r.*
            FROM merchant_category_rules r
            JOIN budget_categories c ON c.id = r.budget_category_id
            JOIN budget_groups g ON g.id = c.budget_group_id
            JOIN budget_months b ON b.id = g.budget_month_id
            JOIN transaction_budget_months m ON m.budget_month_id = b.id
            WHERE m.transaction_id = ?
                AND r.household_id = b.household_id
                AND r.active = 1
                AND c.archived = 0
                AND g.archived = 0
                AND NOT EXISTS (SELECT 1 FROM reserve_funds f WHERE f.id=c.reserve_fund_id AND f.archived=1)
            ORDER BY r.priority, r.id
            """,
            (transaction["id"],),
        ).fetchall()
        for rule in rule_rows:
            if rule["merchant_match_text"] in haystack:
                return rule
        return None

    def _apply_matching_rule_to_existing_unreviewed(self, connection: sqlite3.Connection, rule_id: int) -> int:
        rule = self._require_merchant_rule(connection, rule_id)
        if not rule["active"]:
            return 0
        rows = connection.execute(
            """
            SELECT t.*, a.name AS account_name
            FROM account_transactions t
            JOIN cash_accounts a ON a.id = t.cash_account_id
            JOIN budget_months b ON b.id = a.budget_month_id
            WHERE b.household_id = ?
                AND t.reviewed = 0
                AND t.ignored = 0
            ORDER BY t.occurred_on, t.id
            """,
            (rule["household_id"],),
        ).fetchall()
        applied_count = 0
        for transaction in rows:
            if rule["merchant_match_text"] not in self._transaction_match_text(transaction):
                continue
            self._apply_best_rule_if_allowed(connection, int(transaction["id"]))
            active = self._active_assignments(connection, int(transaction["id"]))
            if len(active) == 1 and int(active[0]["budget_category_id"]) == int(rule["budget_category_id"]):
                applied_count += 1
        return applied_count

    def _apply_best_rule_if_allowed(self, connection: sqlite3.Connection, transaction_id: int) -> None:
        transaction = self._require_transaction(connection, transaction_id)
        if transaction["ignored"] or transaction["reviewed"] or transaction["amount_cents"] >= 0:
            return
        active_assignments = connection.execute(
            """
            SELECT source
            FROM transaction_category_assignments
            WHERE transaction_id = ? AND active = 1
            """,
            (transaction_id,),
        ).fetchall()
        if any(row["source"] in {"manual", "split"} for row in active_assignments):
            return
        if active_assignments:
            self._supersede_active_assignments(connection, transaction_id)
        rule = self._best_matching_rule_for_transaction(connection, transaction)
        if rule is None:
            return
        amount_cents = budget_amount_cents(transaction["amount_cents"])
        self._insert_assignment(
            connection,
            transaction_id=transaction_id,
            category_id=int(rule["budget_category_id"]),
            amount_cents=amount_cents,
            source="rule",
        )
        self._record_transaction_event(
            connection,
            transaction_id=transaction_id,
            event_type="rule_applied",
            source="rule",
            category_id=int(rule["budget_category_id"]),
            amount_cents=amount_cents,
            metadata={"rule_id": int(rule["id"])},
        )

    def _record_transaction_event(
        self,
        connection: sqlite3.Connection,
        *,
        transaction_id: int,
        event_type: str,
        source: str | None = None,
        category_id: int | None = None,
        amount_cents: int | None = None,
        metadata: dict[str, object] | None = None,
    ) -> int:
        return insert_and_return_id(
            connection,
            """
            INSERT INTO transaction_categorization_events(
                transaction_id,
                event_type,
                source,
                budget_category_id,
                amount_cents,
                metadata
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                transaction_id,
                event_type,
                source,
                category_id,
                amount_cents,
                json_dumps(metadata) if metadata is not None else None,
            ),
        )

    def _load_snapshot(self, budget_month_id: int) -> dict[str, Any]:
        with self.connect() as connection:
            budget_month = connection.execute(
                "SELECT * FROM budget_months WHERE id = ?",
                (budget_month_id,),
            ).fetchone()
            if budget_month is None:
                raise LookupError(f"Budget month {budget_month_id} not found")

            income_rows = connection.execute(
                "SELECT * FROM income_totals WHERE budget_month_id = ? ORDER BY id",
                (budget_month_id,),
            ).fetchall()
            category_rows = connection.execute(
                """
                SELECT
                    c.id,
                    c.name,
                    c.planned_cents,
                    c.archived,
                    c.reserve_fund_id,
                    COALESCE(ms.manual_spent_cents, 0) + COALESCE(ts.transaction_spent_cents, 0)
                    - COALESCE((SELECT SUM(r.amount_cents) FROM transaction_refunds r
                        JOIN account_transactions rt ON rt.id=r.transaction_id
                        JOIN transaction_budget_months rm ON rm.transaction_id=rt.id
                        WHERE r.budget_category_id=c.id AND rt.ignored=0 AND rm.budget_month_id=g.budget_month_id),0) AS spent_cents
                FROM budget_categories c
                JOIN budget_groups g ON g.id = c.budget_group_id
                LEFT JOIN (
                    SELECT budget_category_id, SUM(amount_cents) AS manual_spent_cents
                    FROM manual_spending
                    GROUP BY budget_category_id
                ) ms ON ms.budget_category_id = c.id
                LEFT JOIN (
                    SELECT a.budget_category_id, SUM(a.amount_cents) AS transaction_spent_cents
                    FROM transaction_category_assignments a
                    JOIN account_transactions t ON t.id = a.transaction_id
                    JOIN cash_accounts ca ON ca.id = t.cash_account_id
                    WHERE a.active = 1
                        AND t.ignored = 0
                        AND t.id IN (SELECT transaction_id FROM transaction_budget_months WHERE budget_month_id=?)
                    GROUP BY a.budget_category_id
                ) ts ON ts.budget_category_id = c.id
                WHERE g.budget_month_id = ?
                    AND g.archived = 0
                ORDER BY g.display_order, c.display_order, c.id
                """,
                (budget_month_id, budget_month_id),
            ).fetchall()
            bill_rows = connection.execute(
                """SELECT e.* FROM expected_bills e JOIN budget_months b ON b.id=e.budget_month_id
                   WHERE b.household_id=? ORDER BY e.due_on,e.id""",
                (budget_month["household_id"],),
            ).fetchall()
            account_rows = connection.execute(
                """SELECT a.* FROM cash_accounts a JOIN budget_months anchor ON anchor.id=a.budget_month_id
                   WHERE (a.plaid_item_id IS NULL AND a.budget_month_id=?) OR
                         (a.plaid_item_id IS NOT NULL AND anchor.household_id=(SELECT household_id FROM budget_months WHERE id=?)) ORDER BY a.id""",
                (budget_month_id, budget_month_id),
            ).fetchall()
            funds_by_id = {f["id"]: f for f in fund_rows(connection, budget_month["household_id"], budget_month_id)}

        if account_rows:
            included_account_balance_cents = sum(
                row["balance_cents"]
                for row in account_rows
                if row["included_in_cash_reality"]
            )
        else:
            included_account_balance_cents = budget_month["included_account_balance_cents"]

        return {
            "budget_month": dict(budget_month),
            "included_account_balance_cents": included_account_balance_cents,
            "income_lines": [
                IncomeLine(
                    name=row["name"],
                    kind=row["kind"],
                    planned_cents=row["planned_cents"],
                    received_cents=row["received_cents"] + row["linked_received_cents"],
                )
                for row in income_rows
            ],
            "categories": [
                CategoryLine(
                    id=row["id"],
                    name=row["name"],
                    planned_cents=row["planned_cents"],
                    spent_cents=row["spent_cents"],
                    archived=bool(row["archived"]) or bool(row["reserve_fund_id"] and funds_by_id[row["reserve_fund_id"]]["archived"]),
                    reserve_fund_id=row["reserve_fund_id"],
                    fund_balance_cents=funds_by_id[row["reserve_fund_id"]]["balance_cents"] if row["reserve_fund_id"] else None,
                    contributed_cents=funds_by_id[row["reserve_fund_id"]]["contributed_this_month_cents"] if row["reserve_fund_id"] else 0,
                )
                for row in category_rows
            ],
            "expected_bills": [
                ExpectedBill(
                    name=row["name"],
                    amount_cents=row["amount_cents"],
                    due_on=date.fromisoformat(row["due_on"]),
                    paid=bool(row["paid"]),
                    reserve_fund_id=row["reserve_fund_id"],
                )
                for row in bill_rows
            ],
        }


def insert_and_return_id(connection: sqlite3.Connection, sql: str, values: Iterable[Any]) -> int:
    cursor = connection.execute(sql, tuple(values))
    return int(cursor.lastrowid)


def ensure_column(connection: sqlite3.Connection, table_name: str, column_name: str, definition: str) -> None:
    columns = {
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    if column_name not in columns:
        connection.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")


def normalize_login(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().casefold()
    return cleaned or None


def require_login_value(value: str | None, field_name: str) -> str:
    cleaned = normalize_login(value)
    if cleaned is None:
        raise ValueError(f"{field_name} is required")
    return cleaned


def clean_required_text(value: str | None, field_name: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name} is required")
    return cleaned


def diagnostic_check(name: str, ok: bool, ok_message: str, failure_message: str, count: int) -> dict[str, object]:
    return {
        "name": name,
        "ok": ok,
        "severity": "info" if ok else "important",
        "message": ok_message if ok else failure_message,
        "count": count,
    }


def clean_setup_user(user: dict[str, str]) -> dict[str, str | None]:
    username = require_login_value(user.get("username"), "username")
    password = user.get("password") or ""
    validate_local_password(password, "password")
    return {
        "name": clean_required_text(user.get("name"), "name"),
        "username": username,
        "email": normalize_login(user.get("email")),
        "password": password,
        "role": clean_required_text(user.get("role") or "spouse", "role"),
    }


def validate_local_password(password: str, field_name: str) -> None:
    if not password:
        raise ValueError(f"{field_name} is required")
    if len(password) < 8:
        raise ValueError(f"{field_name} must be at least 8 characters")
    if len(password) > 1024:
        raise ValueError(f"{field_name} must be at most 1024 characters")


def safe_user_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "household_id": int(row["household_id"]),
        "name": row["name"],
        "username": row["username"],
        "email": row["email"],
        "role": row["role"],
    }


def safe_household_from_user_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["household_id"]),
        "name": row["household_name"],
        "timezone": row["timezone"],
        "today": household_today(row["timezone"]).isoformat(),
    }


def safe_household_from_household_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "name": row["name"],
    }


def budget_amount_cents(transaction_amount_cents: int) -> int:
    validate_integer_cents(transaction_amount_cents, "amount_cents")
    if transaction_amount_cents >= 0:
        raise ValueError("Only outgoing transactions can be assigned to spending categories")
    return -transaction_amount_cents


def json_dumps(value: dict[str, object]) -> str:
    return json.dumps(value, sort_keys=True)


def same_day_in_month(source_iso_date: str, target_month: str) -> str:
    source = date.fromisoformat(source_iso_date)
    target_year, target_month_number = (int(part) for part in target_month.split("-", maxsplit=1))
    target_day = min(source.day, calendar.monthrange(target_year, target_month_number)[1])
    return date(target_year, target_month_number, target_day).isoformat()


def validate_budget_month_value(month: str) -> str:
    cleaned = clean_required_text(month, "month")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}", cleaned) is None:
        raise ValueError("month must use YYYY-MM")
    try:
        year, month_number = (int(part) for part in cleaned.split("-", maxsplit=1))
        date(year, month_number, 1)
    except (TypeError, ValueError) as exc:
        raise ValueError("month must use YYYY-MM") from exc
    return cleaned


def validate_nonnegative_cents(value: int, field_name: str) -> None:
    validate_integer_cents(value, field_name)
    if value < 0:
        raise ValueError(f"{field_name} must be zero or more")


def validate_positive_cents(value: int, field_name: str) -> None:
    validate_integer_cents(value, field_name)
    if value <= 0:
        raise ValueError(f"{field_name} must be positive")


def validate_integer_cents(value: int, field_name: str) -> None:
    if type(value) is not int or not -(2**63) < value < 2**63:
        raise ValueError(f"{field_name} must be whole cents within the supported range")


def validate_income_kind(kind: str) -> None:
    if kind not in {"main", "sporadic"}:
        raise ValueError("kind must be main or sporadic")


def validate_account_type(account_type: str) -> None:
    if account_type not in {"checking", "savings"}:
        raise ValueError("Only checking and savings accounts are supported")


def account_from_row(row: sqlite3.Row) -> AccountLine:
    return AccountLine(
        id=row["id"],
        budget_month_id=row["budget_month_id"],
        name=row["name"],
        account_type=row["account_type"],
        balance_cents=row["balance_cents"],
        included_in_cash_reality=bool(row["included_in_cash_reality"]),
        plaid_item_id=row["plaid_item_id"],
        plaid_account_id=row["plaid_account_id"],
        mask=row["mask"],
        official_name=row["official_name"],
        subtype=row["subtype"],
        available_balance_cents=row["available_balance_cents"],
        current_balance_cents=row["current_balance_cents"],
        last_balance_synced_at=row["last_balance_synced_at"],
    )


def plaid_item_from_row(row: sqlite3.Row) -> PlaidItemLine:
    return PlaidItemLine(
        id=row["id"],
        household_id=row["household_id"],
        plaid_item_id=row["plaid_item_id"],
        access_token_ref=row["access_token_ref"],
        institution_id=row["institution_id"],
        institution_name=row["institution_name"],
        sync_cursor=row["sync_cursor"],
        status=row["status"],
        last_error_code=row["last_error_code"],
        last_error_message=row["last_error_message"],
    )


def transaction_from_row(row: sqlite3.Row) -> TransactionLine:
    account_name = row["account_name"] if "account_name" in row.keys() else None
    return TransactionLine(
        id=row["id"],
        cash_account_id=row["cash_account_id"],
        plaid_transaction_id=row["plaid_transaction_id"],
        amount_cents=row["amount_cents"],
        occurred_on=date.fromisoformat(row["occurred_on"]),
        name=row["name"],
        merchant_name=row["merchant_name"],
        pending=bool(row["pending"]),
        category_hint=row["category_hint"],
        reviewed=bool(row["reviewed"]),
        ignored=bool(row["ignored"]),
        ignored_reason=row["ignored_reason"],
        account_name=account_name,
    )


def assignment_from_row(row: sqlite3.Row) -> TransactionCategoryAssignment:
    return TransactionCategoryAssignment(
        id=row["id"],
        transaction_id=row["transaction_id"],
        category_id=row["budget_category_id"],
        amount_cents=row["amount_cents"],
        source=row["source"],
        active=bool(row["active"]),
    )


def notification_from_row(row: sqlite3.Row) -> NotificationEvent:
    return NotificationEvent(
        id=row["id"],
        household_id=row["household_id"],
        budget_month_id=row["budget_month_id"],
        event_type=row["event_type"],
        actor_user_id=row["actor_user_id"],
        affected_entity_type=row["affected_entity_type"],
        affected_entity_id=row["affected_entity_id"],
        title=row["title"],
        message=row["message"],
        severity=row["severity"],
        metadata=sanitize_notification_metadata(json.loads(row["metadata"] or "{}")),
        read_at=row["viewer_read_at"],
        read_by_user_id=row["viewer_read_by_user_id"],
        created_at=row["created_at"],
    )


def merchant_rule_from_row(row: sqlite3.Row) -> MerchantRule:
    return MerchantRule(
        id=int(row["id"]),
        household_id=int(row["household_id"]),
        category_id=int(row["budget_category_id"]),
        merchant_match_text=row["merchant_match_text"],
        priority=int(row["priority"]),
        active=bool(row["active"]),
        category_name=row["category_name"],
        created_at=row["created_at"],
        updated_at=row["updated_at"] if "updated_at" in row.keys() else None,
    )


def summary_to_dict(summary: BudgetSummary) -> dict[str, Any]:
    payload = asdict(summary)
    payload["next_payday"] = summary.next_payday.isoformat() if summary.next_payday is not None else None
    payload["as_of"] = summary.as_of.isoformat() if summary.as_of is not None else None
    payload["forecast_available"] = summary.forecast_available
    payload["categories"] = [asdict(category) | {"remaining_cents": category.remaining_cents} for category in summary.categories]
    total_spent_cents = sum(category.spent_cents for category in summary.categories)
    overspent_categories = [
        {
            "id": category.id,
            "name": category.name,
            "remaining_cents": category.remaining_cents,
        }
        for category in summary.categories
        if category.remaining_cents < 0
    ]
    payload["planned_income_total_cents"] = summary.income_available_cents
    payload["assigned_total_cents"] = summary.planned_cents
    payload["remaining_to_assign_cents"] = summary.unassigned_cents
    payload["total_spent_cents"] = total_spent_cents
    payload["overspent_categories"] = overspent_categories
    return payload


def account_to_dict(account: AccountLine) -> dict[str, Any]:
    payload = asdict(account)
    payload.pop("plaid_account_id")
    return payload


def plaid_item_to_public_dict(item: PlaidItemLine) -> dict[str, Any]:
    return {
        "id": item.id,
        "household_id": item.household_id,
        "institution_name": item.institution_name,
        "status": item.status,
        # Older databases may contain unredacted provider error text.
        "last_error_code": "PLAID_SYNC_FAILED" if item.last_error_code or item.last_error_message else None,
        "last_error_message": "Bank sync failed. Retry or reconnect your bank."
        if item.last_error_code or item.last_error_message else None,
    }


def transaction_to_dict(transaction: TransactionLine) -> dict[str, Any]:
    payload = asdict(transaction)
    payload.pop("plaid_transaction_id")
    payload["occurred_on"] = transaction.occurred_on.isoformat()
    return payload


def assignment_to_dict(assignment: TransactionCategoryAssignment) -> dict[str, Any]:
    return asdict(assignment)


def transaction_detail_to_dict(detail: TransactionDetail) -> dict[str, Any]:
    events = []
    for event in detail.audit_events:
        safe_event = dict(event)
        if safe_event["metadata"]:
            metadata = json.loads(safe_event["metadata"])
            for key in ("plaid_transaction_id", "pending_transaction_id"):
                metadata.pop(key, None)
            safe_event["metadata"] = json_dumps(metadata)
        events.append(safe_event)
    return {
        "transaction": transaction_to_dict(detail.transaction),
        "assignments": [assignment_to_dict(assignment) for assignment in detail.assignments],
        "audit_events": events,
        "final_category_id": detail.final_category_id,
        "categorization_status": detail.categorization_status,
        "needs_review": detail.needs_review,
        "suggested_category_id": detail.suggested_category_id,
        "suggestion_source": detail.suggestion_source,
        "suggestion_reason": detail.suggestion_reason,
        "matching_rule_id": detail.matching_rule_id,
        "budget_month_id": detail.budget_month_id,
        "budget_month": detail.budget_month,
        "income_id": detail.income_id,
        "income_name": detail.income_name,
    }


def merchant_rule_to_dict(rule: MerchantRule) -> dict[str, Any]:
    return asdict(rule)


def notification_event_to_dict(event: NotificationEvent) -> dict[str, Any]:
    return asdict(event) | {"metadata": sanitize_notification_metadata(event.metadata)}


def validate_notification_severity(severity: str) -> None:
    if severity not in {"info", "caution", "important"}:
        raise ValueError("severity must be info, caution, or important")


def sanitize_notification_metadata(metadata: dict[str, object]) -> dict[str, object]:
    sanitized: dict[str, object] = {}
    for key, value in metadata.items():
        key_text = str(key)
        if is_forbidden_metadata_text(key_text):
            continue
        sanitized[key_text] = sanitize_notification_metadata_value(value)
    return sanitized


def sanitize_notification_metadata_value(value: object) -> object:
    if isinstance(value, dict):
        return sanitize_notification_metadata(value)
    if isinstance(value, list):
        return [sanitize_notification_metadata_value(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_notification_metadata_value(item) for item in value]
    if isinstance(value, str) and is_forbidden_metadata_text(value):
        return "[redacted]"
    return value


def is_forbidden_metadata_text(value: str) -> bool:
    lowered = value.casefold()
    return any(term in lowered for term in FORBIDDEN_METADATA_TERMS)
