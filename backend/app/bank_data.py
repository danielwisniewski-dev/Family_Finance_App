"""User-visible bank freshness and explicit reconciliation, without provider internals."""
import hashlib
import json
from datetime import datetime, timezone
from .bank_refresh import status_for_row
from .dates import household_date_at
from .db import account_to_dict


class BankSyncRequiredError(ValueError):
    """A contribution was not applied and may be retried after a bank sync."""


def synced_today(value, *, now=None, timezone_name=None):
    if not isinstance(value, str) or not value:
        return False
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        now = now or datetime.now(timezone.utc)
        return stamp <= now and household_date_at(stamp, timezone_name) == household_date_at(now, timezone_name)
    except (ValueError, TypeError, OverflowError):
        return False


def recent(value, seconds):
    if not value:
        return False
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        return 0 <= age <= seconds
    except (ValueError, TypeError):
        return False


def bank_status(repository, month_id, *, auth=None):
    household = repository.household_id_for_budget_month(month_id)
    with repository.connect() as conn:
        month = conn.execute("SELECT month FROM budget_months WHERE id=?", (month_id,)).fetchone()[0]
        metadata = conn.execute("SELECT timezone,approved_institution_id FROM households WHERE id=?", (household,)).fetchone()
        item = conn.execute("""SELECT id,institution_name,status,disconnect_started_at,recovery_hold,import_from_date FROM plaid_items
            WHERE household_id=? AND status<>'disconnected'""", (household,)).fetchone()
        rows = conn.execute("""SELECT s.* FROM bank_sync_state s JOIN plaid_items i ON i.id=s.plaid_item_id
            WHERE i.household_id=? AND i.status<>'disconnected' AND i.disconnect_started_at IS NULL
                AND i.recovery_hold=0""", (household,)).fetchall()
        pending = conn.execute("""SELECT a.state,a.purpose,a.session_id,
                (a.expires_at>strftime('%s','now')+0 AND s.id IS NOT NULL AND s.expires_at>strftime('%s','now')+0) AS resumable
            FROM bank_link_attempts a LEFT JOIN auth_sessions s ON s.id=a.session_id
            WHERE a.household_id=? AND (a.state='exchanging' OR (a.state='started' AND
                (a.expires_at>strftime('%s','now')+0 OR (a.purpose='connect' AND a.sealed_link_token IS NOT NULL))))""",
            (household,)).fetchone()
        txns = conn.execute("SELECT t.id,t.amount_cents,t.pending,t.ignored,t.reviewed,t.updated_at,EXISTS(SELECT 1 FROM transaction_category_assignments a WHERE a.transaction_id=t.id AND a.active=1) AS assigned FROM account_transactions t JOIN transaction_budget_months m ON m.transaction_id=t.id WHERE m.budget_month_id=? ORDER BY t.id", (month_id,)).fetchall()
        plan = [tuple(r) for r in conn.execute("SELECT c.id,c.planned_cents,c.archived,g.archived,c.reserve_fund_id FROM budget_categories c JOIN budget_groups g ON g.id=c.budget_group_id WHERE g.budget_month_id=? ORDER BY c.id", (month_id,))]
        bills = [tuple(r) for r in conn.execute("SELECT e.id,e.amount_cents,e.due_on,e.paid,e.reserve_fund_id FROM expected_bills e JOIN budget_months b ON b.id=e.budget_month_id WHERE b.household_id=? ORDER BY e.id", (household,))]
        allocations = [tuple(r) for r in conn.execute("SELECT a.id,a.budget_category_id,a.amount_cents,a.active FROM transaction_category_assignments a JOIN transaction_budget_months m ON m.transaction_id=a.transaction_id WHERE m.budget_month_id=? ORDER BY a.id", (month_id,))]
        from .funds import fund_rows
        reserves = [(f["id"], f["backing_account_id"], f["balance_cents"], f["archived"], f["contributed_this_month_cents"])
                    for f in fund_rows(conn, household, month_id)]
    accounts = [account for account in repository.list_accounts(month_id)
                if account.plaid_item_id is None or (rows and account.plaid_item_id == rows[0]["plaid_item_id"])]
    enabled = repository.settings.plaid_enabled
    issues = []
    if enabled and not rows:
        issues.append("Connect your bank to load household cash.")
    if enabled and not any(a.plaid_item_id and a.included_in_cash_reality for a in accounts):
        issues.append("Choose which bank accounts fund household spending.")
    if enabled and any(not a.plaid_item_id and a.included_in_cash_reality for a in accounts):
        issues.append("Exclude manually entered accounts that duplicate your connected bank cash.")
    sync_issues = []
    now = datetime.now(timezone.utc)
    for row in rows:
        if row["balance_error"] or not synced_today(row["balance_checked_at"], now=now, timezone_name=metadata["timezone"]):
            sync_issues.append("Sync bank balances; a successful check from today is required.")
        if (row["transaction_error"] or not synced_today(row["transactions_checked_at"], now=now, timezone_name=metadata["timezone"])
                or not recent(row["transactions_updated_at"], 86400) or not row["history_complete"]):
            sync_issues.append("Sync transactions today and wait for complete history. Bank transaction data must be less than 24 hours old.")
    for a in accounts:
        if a.plaid_item_id and a.included_in_cash_reality:
            if a.available_balance_cents is None or not synced_today(a.last_balance_synced_at, now=now, timezone_name=metadata["timezone"]):
                sync_issues.append("An included account lacks an available balance checked today. Sync your bank and retry.")
    issues.extend(sync_issues)
    # Earmarking existing cash does not require a completed review queue or the
    # monthly reconciliation. Available cash and recorded bills still apply.
    funding_issues = list(dict.fromkeys(issues))
    unreviewed = sum(not t["ignored"] and t["amount_cents"] < 0 and (not t["reviewed"] or not t["assigned"]) for t in txns)
    if enabled and unreviewed:
        issues.append("Review imported spending, transfers, and possible manual duplicates before reconciling.")
    # A revision binds the user's confirmation to the values visible when they opened
    # the reconciliation screen. It is not a token and conveys no account access.
    revision = hashlib.sha256(json.dumps({"month": month,
        "accounts": [(a.id, a.balance_cents, a.available_balance_cents, a.current_balance_cents, a.included_in_cash_reality) for a in accounts],
        "transactions": [tuple(t) for t in txns], "plan": plan, "bills": bills, "allocations": allocations,
        "reserves": reserves}, sort_keys=True).encode()).hexdigest()
    reconciled = bool(rows) and all(r["reconciled_month"] == month and r["reconciled_at"] for r in rows)
    from .bank_lifecycle import approved_connection
    can_manage = bool(auth and auth["user"]["role"] == "owner" and enabled)
    can_resume = bool(can_manage and pending and pending["state"] == "started" and pending["resumable"]
                      and pending["session_id"] == auth["session_id"])
    return {"enabled": enabled,
            "can_connect": can_manage and not item and not pending and approved_connection(repository, metadata),
            "can_manage": can_manage,
            "pending_link_purpose": pending["purpose"] if can_resume else None,
            "institution_name": item["institution_name"] if item else None,
            "import_from_date": item["import_from_date"] if item else None,
            "connection_state": ("recovery_hold" if item and item["recovery_hold"] and not item["disconnect_started_at"]
                                 else "disconnecting" if item and item["disconnect_started_at"]
                                 else "attention" if item and item["status"] == "error"
                                 else "connected" if item else "needs_support" if pending and
                                 (pending["state"] == "exchanging" or not pending["resumable"])
                                 else "pending" if pending else "unconnected"), "mode": "production" if enabled else "disabled" if repository.settings.hosted else "sandbox",
            "accounts": [account_to_dict(account) for account in accounts],
            "connected": bool(rows), "can_reconcile": enabled and not issues,
            "connection_id": item["id"] if item else None,
            "ready": enabled and not issues and reconciled, "reconciled": reconciled,
            "revision": revision, "issues": list(dict.fromkeys(issues)), "unreviewed_spending": unreviewed,
            "sync_required": enabled and (not rows or bool(sync_issues)),
            "funding_issues": funding_issues,
            "balance_checked_at": rows[0]["balance_checked_at"] if rows else None,
            "transactions_checked_at": rows[0]["transactions_checked_at"] if rows else None,
            "transactions_updated_at": rows[0]["transactions_updated_at"] if rows else None,
            "last_successful_sync_at": min((r["last_successful_sync_at"] for r in rows), default=None)
                if all(r["last_successful_sync_at"] for r in rows) else None,
            "history_complete": bool(rows and rows[0]["history_complete"]),
            "refresh": status_for_row(rows[0] if rows else None),
            "reconciled_at": rows[0]["reconciled_at"] if rows else None}


def reconcile_bank(repository, month_id, revision):
    # The HTTP user has explicitly compared their bank with the displayed account balances,
    # transaction dates/amounts, transfers/refunds and upcoming bills.
    with repository.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        status = bank_status(repository, month_id)
        if not status["can_reconcile"] or status["revision"] != revision:
            raise ValueError("Bank data changed or needs attention. Refresh and compare your bank again.")
        conn.execute("UPDATE bank_sync_state SET reconciled_at=CURRENT_TIMESTAMP, reconciled_month=(SELECT month FROM budget_months WHERE id=?) WHERE plaid_item_id IN (SELECT id FROM plaid_items WHERE household_id=?)",
                     (month_id, repository.household_id_for_budget_month(month_id)))
    return bank_status(repository, month_id)


def require_funding_bank_ready(repository, month_id):
    """Require usable bank cash without requiring next month's spending plan."""
    if not repository.settings.plaid_enabled:
        return
    status = bank_status(repository, month_id)
    if status["funding_issues"]:
        error = BankSyncRequiredError if status["sync_required"] and status["connected"] else ValueError
        raise error(status["funding_issues"][0])
