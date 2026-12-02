"""Ordered, atomic SQLite upgrades for the known local MVP schema and later releases."""
from __future__ import annotations

import sqlite3
from pathlib import Path

LATEST_VERSION = 11


def add_column(connection, table, column, definition):
    if column not in {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def baseline(connection):
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
        add_column(connection, "users", "username", "TEXT")
    # executescript implicitly commits, so execute complete statements individually.
    statement = ""
    for line in Path(__file__).with_name("schema.sql").read_text(encoding="utf-8").splitlines(True):
        statement += line
        if sqlite3.complete_statement(statement):
            connection.execute(statement)
            statement = ""
    for table, column, definition in [
        ("users", "password_hash", "TEXT"), ("households", "active_budget_month_id", "INTEGER"),
        ("budget_groups", "archived", "INTEGER NOT NULL DEFAULT 0"),
        ("account_transactions", "reviewed", "INTEGER NOT NULL DEFAULT 0"),
        ("account_transactions", "ignored", "INTEGER NOT NULL DEFAULT 0"),
        ("account_transactions", "ignored_reason", "TEXT"), ("merchant_category_rules", "updated_at", "TEXT"),
    ]:
        add_column(connection, table, column, definition)


def private_sessions(connection):
    add_column(connection, "auth_sessions", "expires_at", "INTEGER")
    # Legacy tokens had no expiry. Require a fresh login instead of extending them.
    connection.execute("DELETE FROM auth_sessions WHERE expires_at IS NULL")
    connection.execute("CREATE INDEX IF NOT EXISTS auth_session_expiry ON auth_sessions(expires_at)")
    connection.execute("""CREATE TABLE IF NOT EXISTS auth_attempts (
        bucket TEXT PRIMARY KEY, attempts INTEGER NOT NULL, resets_at INTEGER NOT NULL)""")
    connection.execute("CREATE TABLE IF NOT EXISTS app_secret_checks (name TEXT PRIMARY KEY, sealed_value TEXT NOT NULL)")


def live_bank_data(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS bank_sync_state (
        plaid_item_id INTEGER PRIMARY KEY REFERENCES plaid_items(id),
        environment TEXT NOT NULL CHECK(environment = 'production'),
        balance_checked_at TEXT, transactions_checked_at TEXT,
        transactions_updated_at TEXT, history_complete INTEGER NOT NULL DEFAULT 0,
        reconciled_at TEXT, reconciled_month TEXT,
        balance_error INTEGER NOT NULL DEFAULT 1, transaction_error INTEGER NOT NULL DEFAULT 1)""")
    # Keep the original account and transaction IDs. Account ownership is household-wide;
    # a bank transaction's date determines its budget month, even across a posting change.
    connection.execute("""CREATE VIEW IF NOT EXISTS transaction_budget_months AS
        SELECT t.id AS transaction_id, b.id AS budget_month_id
        FROM account_transactions t JOIN cash_accounts a ON a.id = t.cash_account_id
        JOIN budget_months anchor ON anchor.id = a.budget_month_id
        JOIN budget_months b ON b.household_id = anchor.household_id
            AND ((a.plaid_item_id IS NOT NULL AND b.month = substr(t.occurred_on, 1, 7))
                 OR (a.plaid_item_id IS NULL AND b.id = anchor.id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS transaction_refunds (
        transaction_id INTEGER PRIMARY KEY REFERENCES account_transactions(id),
        budget_category_id INTEGER NOT NULL REFERENCES budget_categories(id),
        amount_cents INTEGER NOT NULL CHECK(amount_cents > 0))""")


def provision_funds(connection):
    connection.execute("""CREATE TABLE reserve_funds (
        id INTEGER PRIMARY KEY, household_id INTEGER NOT NULL REFERENCES households(id),
        name TEXT NOT NULL, backing_account_id INTEGER NOT NULL REFERENCES cash_accounts(id),
        annual_target_cents INTEGER NOT NULL DEFAULT 0 CHECK(annual_target_cents >= 0),
        timing_note TEXT NOT NULL DEFAULT '', breakdown_json TEXT NOT NULL DEFAULT '[]',
        archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(household_id,name))""")
    add_column(connection, "budget_categories", "reserve_fund_id", "INTEGER REFERENCES reserve_funds(id)")
    add_column(connection, "expected_bills", "reserve_fund_id", "INTEGER REFERENCES reserve_funds(id)")
    connection.execute("CREATE INDEX reserve_category_link ON budget_categories(reserve_fund_id)")
    connection.execute("""CREATE TABLE reserve_operations (
        id INTEGER PRIMARY KEY, household_id INTEGER NOT NULL REFERENCES households(id),
        idempotency_key TEXT NOT NULL, payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(household_id,idempotency_key))""")
    connection.execute("""CREATE TABLE reserve_entries (
        id INTEGER PRIMARY KEY, fund_id INTEGER NOT NULL REFERENCES reserve_funds(id),
        operation_id INTEGER NOT NULL REFERENCES reserve_operations(id),
        budget_month_id INTEGER NOT NULL REFERENCES budget_months(id),
        kind TEXT NOT NULL CHECK(kind IN ('contribution','release','transfer_in','transfer_out')),
        amount_cents INTEGER NOT NULL CHECK(amount_cents != 0), occurred_on TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '', actor_user_id INTEGER REFERENCES users(id),
        counterpart_fund_id INTEGER REFERENCES reserve_funds(id),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    connection.execute("CREATE INDEX reserve_entries_fund ON reserve_entries(fund_id)")


def bank_refresh_requests(connection):
    for column, definition in [("refresh_requested_at", "TEXT"), ("refresh_next_allowed_at", "TEXT"), ("refresh_baseline_updated_at", "TEXT"),
            ("refresh_checked_at", "TEXT"), ("refresh_state", "TEXT NOT NULL DEFAULT 'idle'"),
            ("refresh_error_code", "TEXT")]:
        add_column(connection, "bank_sync_state", column, definition)


def transaction_planning(connection):
    add_column(connection, "account_transactions", "budget_month_override_id", "INTEGER REFERENCES budget_months(id)")
    connection.execute("DROP VIEW transaction_budget_months")
    connection.execute("""CREATE VIEW transaction_budget_months AS
        SELECT t.id AS transaction_id, b.id AS budget_month_id
        FROM account_transactions t JOIN cash_accounts a ON a.id=t.cash_account_id
        JOIN budget_months anchor ON anchor.id=a.budget_month_id
        JOIN budget_months b ON b.household_id=anchor.household_id AND
          ((t.budget_month_override_id IS NOT NULL AND b.id=t.budget_month_override_id) OR
           (t.budget_month_override_id IS NULL AND
            ((a.plaid_item_id IS NOT NULL AND b.month=substr(t.occurred_on,1,7)) OR
             (a.plaid_item_id IS NULL AND b.id=anchor.id))))""")
    connection.execute("""CREATE TABLE transaction_income (
        transaction_id INTEGER PRIMARY KEY REFERENCES account_transactions(id) ON DELETE CASCADE,
        income_id INTEGER NOT NULL REFERENCES income_plan(id) ON DELETE CASCADE,
        request_json TEXT NOT NULL DEFAULT '{}')""")
    connection.execute("CREATE INDEX transaction_income_plan ON transaction_income(income_id)")
    # Existing received amounts remain manual receipts. Linked deposits are added
    # at read time, so retries, refunds and bank corrections cannot double-count.
    connection.execute("""CREATE VIEW income_totals AS
        SELECT i.*, COALESCE((SELECT SUM(t.amount_cents) FROM transaction_income r
            JOIN account_transactions t ON t.id=r.transaction_id
            JOIN transaction_budget_months m ON m.transaction_id=t.id
            WHERE r.income_id=i.id AND t.ignored=0 AND t.pending=0 AND t.amount_cents>0
                AND m.budget_month_id=i.budget_month_id),0) AS linked_received_cents
        FROM income_plan i""")


def automatic_bank_sync(connection):
    add_column(connection, "bank_sync_state", "last_successful_sync_at", "TEXT")
    add_column(connection, "bank_sync_state", "auto_sync_attempted_at", "TEXT")
    from .automatic_bank_sync import record_successful_sync
    for row in connection.execute("SELECT plaid_item_id FROM bank_sync_state").fetchall():
        record_successful_sync(connection, row[0])


def payday_schedules(connection):
    connection.execute("""CREATE TABLE payday_schedules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        household_id INTEGER NOT NULL REFERENCES households(id),
        name TEXT COLLATE NOCASE NOT NULL, frequency TEXT NOT NULL, starts_on TEXT NOT NULL,
        day_one INTEGER, day_two INTEGER, UNIQUE(household_id, name))""")
    connection.execute("""CREATE TABLE payday_moves (
        schedule_id INTEGER NOT NULL REFERENCES payday_schedules(id) ON DELETE CASCADE,
        original_date TEXT NOT NULL, moved_to TEXT NOT NULL, PRIMARY KEY(schedule_id, original_date))""")


def bill_budget_links(connection):
    add_column(connection, "expected_bills", "budget_category_id",
               "INTEGER REFERENCES budget_categories(id) ON DELETE SET NULL")
    connection.execute("CREATE UNIQUE INDEX one_bill_per_category ON expected_bills(budget_category_id) WHERE budget_category_id IS NOT NULL")


def household_membership(connection):
    from .dates import default_timezone

    add_column(connection, "households", "timezone", "TEXT NOT NULL DEFAULT ''")
    add_column(connection, "households", "closed_at", "TEXT")
    add_column(connection, "households", "approved_institution_id", "TEXT")
    add_column(connection, "households", "recovery_hold", "INTEGER NOT NULL DEFAULT 0")
    add_column(connection, "users", "removed_at", "TEXT")
    connection.execute("UPDATE households SET timezone=?", (default_timezone(),))
    # The existing spouses both retain full management of their shared household.
    connection.execute("UPDATE users SET role=CASE WHEN role IN ('spouse','owner') THEN 'owner' ELSE 'member' END")
    identifiers = {}
    users = connection.execute("SELECT id,username,email FROM users").fetchall()
    for user_id, username, email in users:
        for value in (username, email):
            normalized = (value or "").strip().casefold()
            if normalized and identifiers.setdefault(normalized, user_id) != user_id:
                raise RuntimeError("Existing login identifiers collide. Resolve credentials before migration.")
    connection.execute("CREATE TABLE login_identifiers (identifier TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE)")
    for user_id, username, email in users:
        connection.execute("UPDATE users SET username=?,email=? WHERE id=?",
                           ((username or "").strip().casefold() or None, (email or "").strip().casefold() or None, user_id))
    connection.executemany("INSERT INTO login_identifiers(identifier,user_id) VALUES (?,?)", identifiers.items())
    for action in ("INSERT", "UPDATE OF username,email"):
        name = action.split()[0].lower()
        connection.execute(f"""CREATE TRIGGER login_identifiers_{name} AFTER {action} ON users BEGIN
            DELETE FROM login_identifiers WHERE user_id=NEW.id;
            INSERT INTO login_identifiers(identifier,user_id)
            SELECT identifier, NEW.id FROM (
                SELECT lower(trim(NEW.username)) AS identifier UNION SELECT lower(trim(NEW.email))
            ) WHERE identifier IS NOT NULL AND identifier <> '';
        END""")
    connection.execute("""CREATE TABLE access_codes (
        id TEXT PRIMARY KEY, secret_hash TEXT NOT NULL UNIQUE,
        purpose TEXT NOT NULL CHECK(purpose IN ('create','join','recover')),
        household_id INTEGER REFERENCES households(id), issuer_user_id INTEGER REFERENCES users(id),
        subject_user_id INTEGER REFERENCES users(id), expires_at INTEGER NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, redeemed_at TEXT, revoked_at TEXT,
        CHECK ((purpose='create' AND household_id IS NULL AND issuer_user_id IS NULL AND subject_user_id IS NULL)
            OR (purpose='join' AND household_id IS NOT NULL AND issuer_user_id IS NOT NULL AND subject_user_id IS NULL)
            OR (purpose='recover' AND household_id IS NOT NULL AND issuer_user_id IS NULL AND subject_user_id IS NOT NULL))
    )""")
    connection.execute("""CREATE TABLE access_audit (
        id INTEGER PRIMARY KEY, household_id INTEGER REFERENCES households(id), actor_user_id INTEGER REFERENCES users(id),
        subject_id TEXT, action TEXT NOT NULL, outcome TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")


def household_bank_connections(connection):
    import os
    add_column(connection, "plaid_items", "authorized_by_user_id", "INTEGER REFERENCES users(id)")
    add_column(connection, "plaid_items", "disconnect_started_at", "TEXT")
    add_column(connection, "plaid_items", "disconnected_at", "TEXT")
    add_column(connection, "plaid_items", "import_from_date", "TEXT")
    add_column(connection, "plaid_items", "recovery_hold", "INTEGER NOT NULL DEFAULT 0")
    add_column(connection, "plaid_items", "expected_institution_id", "TEXT")
    legacy = os.environ.get("PLAID_USAA_INSTITUTION_ID")
    # A pre-existing Item remains usable even with new linking disabled.
    connection.execute("""UPDATE plaid_items SET expected_institution_id=COALESCE(institution_id,?)
        WHERE id IN (SELECT plaid_item_id FROM bank_sync_state)""", (legacy,))
    connection.execute("""UPDATE households SET approved_institution_id=?
        WHERE EXISTS (SELECT 1 FROM plaid_items i JOIN bank_sync_state s ON s.plaid_item_id=i.id
                      WHERE i.household_id=households.id AND i.status<>'disconnected')""", (legacy,))
    connection.execute("""CREATE UNIQUE INDEX one_live_bank_item ON plaid_items(household_id)
        WHERE status<>'disconnected'""")
    connection.execute("""CREATE TABLE bank_link_attempts (
        id TEXT PRIMARY KEY, household_id INTEGER NOT NULL REFERENCES households(id),
        user_id INTEGER NOT NULL REFERENCES users(id), session_id INTEGER NOT NULL,
        purpose TEXT NOT NULL CHECK (purpose IN ('connect','repair')),
        environment TEXT NOT NULL CHECK(environment IN ('production','demo')),
        item_id INTEGER REFERENCES plaid_items(id), institution_id TEXT, sealed_link_token TEXT,
        state TEXT NOT NULL CHECK(state IN ('started','exchanging','complete','cancelled')),
        expires_at INTEGER NOT NULL
    )""")
    connection.execute("""CREATE UNIQUE INDEX one_open_bank_attempt ON bank_link_attempts(household_id)
        WHERE state IN ('started','exchanging')""")
    connection.execute("DROP INDEX idx_account_transactions_plaid_transaction")
    connection.execute("""CREATE UNIQUE INDEX scoped_provider_transaction ON account_transactions(cash_account_id,plaid_transaction_id)
        WHERE plaid_transaction_id IS NOT NULL""")
    for action in ("INSERT", "UPDATE OF budget_month_id,plaid_item_id"):
        name = action.split()[0].lower()
        connection.execute(f"""CREATE TRIGGER cash_account_item_household_{name} BEFORE {action} ON cash_accounts
            WHEN NEW.plaid_item_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM plaid_items i JOIN budget_months b ON b.household_id=i.household_id
                WHERE i.id=NEW.plaid_item_id AND b.id=NEW.budget_month_id
            ) BEGIN SELECT RAISE(ABORT, 'Bank account and budget month belong to different households'); END""")
    if connection.execute("""SELECT 1 FROM cash_accounts a JOIN budget_months b ON b.id=a.budget_month_id
        JOIN plaid_items i ON i.id=a.plaid_item_id WHERE i.household_id<>b.household_id""").fetchone():
        raise RuntimeError("Bank account ownership conflicts. Resolve the legacy links before migration.")
    connection.execute("""CREATE TRIGGER active_budget_household BEFORE UPDATE OF active_budget_month_id ON households
        WHEN NEW.active_budget_month_id IS NOT NULL AND NOT EXISTS
            (SELECT 1 FROM budget_months WHERE id=NEW.active_budget_month_id AND household_id=NEW.id)
        BEGIN SELECT RAISE(ABORT, 'Active budget must belong to the household'); END""")


MIGRATIONS = [(1, "local_mvp_baseline", baseline), (2, "expiring_sessions_and_throttling", private_sessions),
              (3, "live_bank_sync_and_months", live_bank_data), (4, "persistent_provision_funds", provision_funds),
              (5, "explicit_bank_refresh_requests", bank_refresh_requests),
              (6, "transaction_months_and_income", transaction_planning),
              (7, "automatic_bank_sync", automatic_bank_sync), (8, "payday_schedules", payday_schedules),
              (9, "bill_budget_links", bill_budget_links), (10, "household_membership", household_membership),
              (11, "household_bank_connections", household_bank_connections)]


def migrate(connection: sqlite3.Connection, *, before_commit=None) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > LATEST_VERSION:
            raise RuntimeError("Database was created by a newer app version; refusing downgrade")
        connection.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        applied = [row[0] for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
        if applied != list(range(1, version + 1)):
            raise RuntimeError("Database migration history is inconsistent")
        for number, name, apply in MIGRATIONS:
            if number > version:
                apply(connection)
                connection.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (number, name))
                connection.execute(f"PRAGMA user_version = {number}")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RuntimeError("Database has invalid references; migration rolled back")
        if before_commit is not None:
            before_commit(connection)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
