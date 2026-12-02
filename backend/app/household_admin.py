"""Host operator tools for private enrollment, recovery, and reviewed repairs."""
import argparse
import getpass
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .db import BudgetRepository, normalize_login
from .households import audit
from .migrations import LATEST_VERSION
from .security import RuntimeSettings


PLAN_AMOUNTS = {
    "category": ("budget_categories", "planned_cents", """SELECT r.planned_cents FROM budget_categories r
        JOIN budget_groups g ON g.id=r.budget_group_id JOIN budget_months m ON m.id=g.budget_month_id"""),
    "income": ("income_plan", "planned_cents", """SELECT r.planned_cents FROM income_plan r
        JOIN budget_months m ON m.id=r.budget_month_id"""),
    "bill": ("expected_bills", "amount_cents", """SELECT r.amount_cents FROM expected_bills r
        JOIN budget_months m ON m.id=r.budget_month_id"""),
}
UNRESOLVED_LINK = """(state='exchanging' OR (state='started' AND purpose='connect'
    AND (expires_at<=strftime('%s','now')+0 OR NOT EXISTS (
        SELECT 1 FROM auth_sessions s WHERE s.id=bank_link_attempts.session_id AND s.expires_at>strftime('%s','now')+0))))"""


def repair_plan_amounts(repository, restored_path, household_id, changes):
    """Apply explicitly reviewed historical plan amounts against expected current rows."""
    if restored_path.resolve() == repository.db_path.resolve() or not isinstance(changes, list) or not changes:
        raise ValueError("Use a separate restored database and a nonempty reviewed repair plan")
    with closing(sqlite3.connect(restored_path.resolve().as_uri() + "?mode=ro", uri=True)) as archive:
        archive.execute("BEGIN")
        archived = archive.execute("SELECT created_at FROM households WHERE id=?", (household_id,)).fetchone()
        with repository.connect() as current:
            current.execute("BEGIN IMMEDIATE")
            target = current.execute("""SELECT created_at FROM households WHERE id=?
                AND closed_at IS NULL AND recovery_hold=0""", (household_id,)).fetchone()
            if archived is None or target is None or archived[0] != target[0]:
                raise ValueError("The restored household does not match the current active household")
            for change in changes:
                table, column, lookup = PLAN_AMOUNTS[change["kind"]]
                row_id, expected, replacement = (change[name] for name in ("id", "expected_cents", "replacement_cents"))
                if any(type(value) is not int or value < 0 for value in (row_id, expected, replacement)):
                    raise ValueError("Repair IDs and amounts must be nonnegative integers")
                query = lookup + " WHERE r.id=? AND m.household_id=?"
                values = row_id, household_id
                before, saved = current.execute(query, values).fetchone(), archive.execute(query, values).fetchone()
                if before is None or saved is None or before[0] != expected or saved[0] != replacement:
                    raise ValueError("A reviewed row changed or is outside the intended household")
                current.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (replacement, row_id))
            for row in current.execute("SELECT id FROM users WHERE household_id=?", (household_id,)).fetchall():
                repository._revoke_member_access(current, row["id"])
            current.execute("""UPDATE bank_sync_state SET reconciled_at=NULL WHERE plaid_item_id IN
                (SELECT id FROM plaid_items WHERE household_id=?)""", (household_id,))
            audit(current, "reviewed_plan_repair", household=household_id)


def release_recovery_hold(repository, household_id):
    with repository.connect() as connection:
        updated = connection.execute("""UPDATE households SET recovery_hold=0
            WHERE id=? AND recovery_hold=1 AND closed_at IS NULL""", (household_id,)).rowcount
        if updated != 1:
            raise LookupError("Household recovery hold not found")
        audit(connection, "restore_household_reviewed", household=household_id)


def release_bank_hold(repository, household_id, connection_id, *, consent_confirmed):
    if not consent_confirmed:
        raise ValueError("Verify current account-holder consent before releasing this bank")
    with repository.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        updated = connection.execute("""UPDATE plaid_items SET recovery_hold=0 WHERE id=? AND household_id=?
            AND recovery_hold=1 AND disconnect_started_at IS NULL AND status<>'disconnected'
            AND EXISTS (SELECT 1 FROM households h WHERE h.id=plaid_items.household_id
                        AND h.recovery_hold=0 AND h.closed_at IS NULL)""", (connection_id, household_id)).rowcount
        if updated != 1:
            raise LookupError("Bank recovery hold not found")
        audit(connection, "restore_bank_consent_verified", household=household_id, subject=connection_id)


def resolve_bank_exchange(repository, household_id, attempt_id):
    with repository.connect() as connection:
        updated = connection.execute(f"""UPDATE bank_link_attempts SET state='cancelled',sealed_link_token=NULL
            WHERE id=? AND household_id=? AND {UNRESOLVED_LINK} AND item_id IS NULL""",
            (attempt_id, household_id)).rowcount
        if updated != 1:
            raise LookupError("Unresolved exchange not found")
        audit(connection, "bank_exchange_disposition_confirmed", household=household_id, subject=attempt_id)


def purge_closed_household(repository, household_id, *, minimum_days=30):
    with repository.connect() as connection:
        connection.execute("PRAGMA secure_delete=ON")
        connection.execute("BEGIN IMMEDIATE")
        eligible = connection.execute("""SELECT 1 FROM households WHERE id=? AND closed_at<=datetime('now',?)
            AND NOT EXISTS (SELECT 1 FROM plaid_items WHERE household_id=households.id AND status<>'disconnected')
            AND NOT EXISTS (SELECT 1 FROM bank_link_attempts WHERE household_id=households.id AND state='exchanging')
            """, (household_id, f"-{minimum_days} days")).fetchone()
        if eligible is None:
            raise PermissionError("This household is not closed past the retention period or has unresolved bank access")
        month = "SELECT id FROM budget_months WHERE household_id=?"
        items = "SELECT id FROM plaid_items WHERE household_id=?"
        accounts = f"SELECT id FROM cash_accounts WHERE budget_month_id IN ({month})"
        transactions = f"SELECT id FROM account_transactions WHERE cash_account_id IN ({accounts})"
        for statement in (
            "DELETE FROM access_audit WHERE household_id=?",
            "DELETE FROM access_codes WHERE household_id=?",
            "DELETE FROM bank_link_attempts WHERE household_id=?",
            f"DELETE FROM bank_sync_state WHERE plaid_item_id IN ({items})",
            f"DELETE FROM plaid_sync_errors WHERE plaid_item_id IN ({items})",
            """DELETE FROM plaid_access_tokens WHERE token_ref IN
                (SELECT access_token_ref FROM plaid_items WHERE household_id=?)""",
            "DELETE FROM plaid_items WHERE household_id=?",
            "DELETE FROM payday_schedules WHERE household_id=?",
            f"DELETE FROM transaction_refunds WHERE transaction_id IN ({transactions})",
            f"DELETE FROM expected_bills WHERE budget_month_id IN ({month})",
            "DELETE FROM reserve_entries WHERE fund_id IN (SELECT id FROM reserve_funds WHERE household_id=?)",
            "DELETE FROM reserve_operations WHERE household_id=?",
            f"DELETE FROM budget_groups WHERE budget_month_id IN ({month})",
            "DELETE FROM reserve_funds WHERE household_id=?",
            "DELETE FROM households WHERE id=?",
        ):
            connection.execute(statement, (household_id,))
        audit(connection, "closed_household_purged", subject=household_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("issue-invitation")
    commands.add_parser("list-invitations")
    commands.add_parser("revoke-invitation").add_argument("invitation_id")
    commands.add_parser("issue-recovery").add_argument("--identity-verified", action="store_true", required=True)
    approval = commands.add_parser("approve-bank")
    approval.add_argument("household_id", type=int)
    approval.add_argument("institution_id", help="Approved institution ID, or paused")
    restore = commands.add_parser("release-household")
    restore.add_argument("household_id", type=int)
    restore.add_argument("--later-changes-reviewed", action="store_true", required=True)
    bank = commands.add_parser("release-bank")
    bank.add_argument("household_id", type=int)
    bank.add_argument("connection_id", type=int)
    bank.add_argument("--consent-confirmed", action="store_true", required=True)
    resolve = commands.add_parser("resolve-exchange")
    resolve.add_argument("household_id", type=int)
    resolve.add_argument("attempt_id")
    resolve.add_argument("--provider-disposition-confirmed", action="store_true", required=True)
    commands.add_parser("list-unresolved-exchanges").add_argument("household_id", type=int)
    repair = commands.add_parser("repair-plan-amounts")
    repair.add_argument("household_id", type=int)
    repair.add_argument("restored_database", type=Path)
    repair.add_argument("reviewed_plan", type=Path)
    purge = commands.add_parser("purge-closed-household")
    purge.add_argument("household_id", type=int)
    purge.add_argument("--confirm-permanent-deletion", action="store_true", required=True)
    args = parser.parse_args()
    try:
        path = Path(os.environ["FF_DB_PATH"])
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Use the existing absolute database path")
        repository = BudgetRepository(path, RuntimeSettings.from_env())
        with repository.connect() as connection:
            if connection.execute("PRAGMA user_version").fetchone()[0] != LATEST_VERSION:
                raise ValueError("The running service must complete its database upgrade first")
        if args.action == "issue-invitation":
            print(json.dumps(repository.issue_access_code("create")))
        elif args.action == "list-invitations":
            with repository.connect() as connection:
                print(json.dumps([dict(row) for row in connection.execute("""SELECT id,expires_at,redeemed_at,revoked_at
                    FROM access_codes WHERE purpose='create' ORDER BY created_at DESC LIMIT 100""")]))
        elif args.action == "revoke-invitation":
            repository.revoke_access_code(args.invitation_id)
        elif args.action == "issue-recovery":
            identifier = normalize_login(getpass.getpass("Verified username or email: "))
            with repository.connect() as connection:
                user = connection.execute("""SELECT u.id,u.household_id FROM users u JOIN login_identifiers l
                    ON l.user_id=u.id WHERE l.identifier=?""", (identifier,)).fetchone()
            if user is None:
                raise LookupError("Recovery identity not found")
            print(json.dumps(repository.issue_access_code("recover", household_id=user["household_id"], subject=user["id"])))
        elif args.action == "approve-bank":
            repository.set_approved_institution(args.household_id,
                None if args.institution_id == "paused" else args.institution_id)
        elif args.action == "release-household":
            release_recovery_hold(repository, args.household_id)
        elif args.action == "release-bank":
            release_bank_hold(repository, args.household_id, args.connection_id, consent_confirmed=args.consent_confirmed)
        elif args.action == "resolve-exchange":
            resolve_bank_exchange(repository, args.household_id, args.attempt_id)
        elif args.action == "list-unresolved-exchanges":
            with repository.connect() as connection:
                print(json.dumps([dict(row) for row in connection.execute(f"""SELECT id,expires_at FROM bank_link_attempts
                    WHERE household_id=? AND {UNRESOLVED_LINK}""", (args.household_id,))]))
        elif args.action == "repair-plan-amounts":
            changes = json.loads(args.reviewed_plan.read_text(encoding="utf-8"))
            repair_plan_amounts(repository, args.restored_database, args.household_id, changes)
        elif args.action == "purge-closed-household":
            purge_closed_household(repository, args.household_id)
    except (ValueError, LookupError, PermissionError, RuntimeError, TypeError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"Operator action failed ({type(exc).__name__}). Check the runbook and the requested action.\n")


if __name__ == "__main__":
    main()
