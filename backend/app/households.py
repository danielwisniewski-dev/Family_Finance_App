"""Private household enrollment and owner administration."""
import secrets
import sqlite3
import time
from datetime import date

from .auth import hash_password, hash_session_token, new_session_token, verify_password
from .dates import household_today, validate_timezone


CODE_ERROR = "That code could not be used. Check the code or ask for a new one."
PRIVACY_NOTICE = (
    "Every member of a household can see its budgets, balances and imported transactions. "
    "People in other households cannot see them in Ledger. The trusted person who operates "
    "the private Ledger server can access its data and backups."
)


def audit(connection, action, *, household=None, actor=None, subject=None, outcome="success"):
    connection.execute(
        "INSERT INTO access_audit(household_id,actor_user_id,subject_id,action,outcome) VALUES (?,?,?,?,?)",
        (household, actor, str(subject) if subject is not None else None, action, outcome),
    )


def active_member(connection, household_id, user_id, *, owner=False):
    row = connection.execute("""SELECT u.* FROM users u JOIN households h ON h.id=u.household_id
        WHERE u.id=? AND h.id=? AND u.removed_at IS NULL AND h.closed_at IS NULL AND h.recovery_hold=0""",
        (user_id, household_id)).fetchone()
    if row is None or (owner and row["role"] != "owner"):
        raise PermissionError("Household owner access is required" if owner else "Household access is required")
    return row


class HouseholdRepositoryMixin:
    def record_access_rejection(self, purpose):
        with self.connect() as connection:
            audit(connection, purpose, outcome="rejected")

    def issue_access_code(self, purpose, *, household_id=None, actor=None, subject=None):
        if purpose not in {"join", "create", "recover"}:
            raise ValueError("Choose an invitation or recovery purpose")
        if purpose in {"join", "create"} and not self.settings.enrollment_enabled:
            raise PermissionError("Invitations are paused")
        expires_at = int(time.time()) + (15 * 60 if purpose == "recover" else 48 * 60 * 60)
        identifier, secret = secrets.token_hex(12), new_session_token()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if purpose == "join":
                active_member(connection, household_id, actor, owner=True)
            elif purpose == "recover":
                active_member(connection, household_id, subject)
                connection.execute("""UPDATE access_codes SET revoked_at=CURRENT_TIMESTAMP
                    WHERE purpose='recover' AND subject_user_id=? AND redeemed_at IS NULL AND revoked_at IS NULL""",
                    (subject,))
            connection.execute("""INSERT INTO access_codes
                (id,secret_hash,purpose,household_id,issuer_user_id,subject_user_id,expires_at)
                VALUES (?,?,?,?,?,?,?)""",
                (identifier, hash_session_token(secret), purpose, household_id, actor, subject, expires_at))
            audit(connection, purpose + "_issued", household=household_id, actor=actor, subject=identifier)
        return {"id": identifier, "code": secret, "expires_at": expires_at}

    def revoke_access_code(self, identifier, *, household_id=None, actor=None):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if actor is not None:
                active_member(connection, household_id, actor, owner=True)
            updated = connection.execute("""UPDATE access_codes SET revoked_at=CURRENT_TIMESTAMP
                WHERE id=? AND redeemed_at IS NULL AND revoked_at IS NULL AND
                    ((? IS NULL AND purpose='create') OR (household_id=? AND purpose='join'))""",
                (identifier, actor, household_id)).rowcount
            if not updated:
                raise LookupError("Invitation not found")
            audit(connection, "invite_revoked", household=household_id, actor=actor, subject=identifier)

    def _lookup_access_code(self, connection, code, *, recovery=False):
        if not isinstance(code, str) or len(code) > 128 or not code.strip():
            raise PermissionError(CODE_ERROR)
        if not recovery and not self.settings.enrollment_enabled:
            raise PermissionError(CODE_ERROR)
        row = connection.execute("""SELECT c.*,h.name AS household_name FROM access_codes c
            LEFT JOIN households h ON h.id=c.household_id
            WHERE c.secret_hash=? AND c.expires_at>? AND c.revoked_at IS NULL AND c.redeemed_at IS NULL
            AND h.closed_at IS NULL AND COALESCE(h.recovery_hold,0)=0 AND (c.purpose='recover')=?""",
            (hash_session_token(code.strip()), int(time.time()), recovery)).fetchone()
        if row is None:
            raise PermissionError(CODE_ERROR)
        return row

    def preview_invitation(self, code):
        with self.connect() as connection:
            invite = self._lookup_access_code(connection, code)
        return {"purpose": invite["purpose"], "household_name": invite["household_name"], "privacy": PRIVACY_NOTICE}

    def redeem_invitation(self, payload):
        from .db import clean_setup_user, clean_required_text

        if payload.get("confirm_sharing") is not True:
            raise ValueError("Confirm the household privacy and sharing terms")
        user = clean_setup_user({key: payload.get(key) for key in ("name", "username", "email", "password")})
        if len(user["username"]) > 254 or len(user["email"] or "") > 254 or len(user["password"]) < 12:
            raise ValueError("Use a login of at most 254 characters and a password of at least 12 characters")
        password_hash = hash_password(user["password"])
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            invite = self._lookup_access_code(connection, payload.get("code"))
            if payload.get("purpose") != invite["purpose"]:
                raise PermissionError(CODE_ERROR)
            household_id, role = invite["household_id"], "member"
            if invite["purpose"] == "create":
                timezone = validate_timezone(payload.get("timezone"))
                name = clean_required_text(payload.get("household_name"), "household_name")
                household_id = connection.execute("INSERT INTO households(name,timezone) VALUES (?,?)",
                                                  (name, timezone)).lastrowid
                role = "owner"
            try:
                user_id = connection.execute("""INSERT INTO users(household_id,name,username,email,password_hash,role)
                    VALUES (?,?,?,?,?,?)""", (household_id, user["name"], user["username"], user["email"],
                                               password_hash, role)).lastrowid
            except sqlite3.IntegrityError:
                raise PermissionError("Those enrollment details could not be used.") from None
            if role == "owner":
                payday = date.fromisoformat(payload["next_payday"]) if payload.get("next_payday") else None
                self.create_starter_budget_for_current_month(household_id=household_id, actor_user_id=user_id,
                    today=household_today(timezone), next_payday=payday, _connection=connection)
            connection.execute("UPDATE access_codes SET redeemed_at=CURRENT_TIMESTAMP WHERE id=?", (invite["id"],))
            audit(connection, "invite_redeemed", household=household_id, actor=user_id, subject=invite["id"])
            row = connection.execute("""SELECT u.*,h.name AS household_name,h.timezone FROM users u
                JOIN households h ON h.id=u.household_id WHERE u.id=?""", (user_id,)).fetchone()
            return self._new_login_session(connection, row)

    def redeem_recovery(self, code, password):
        from .db import validate_local_password
        validate_local_password(password, "password")
        if len(password) < 12:
            raise ValueError("Use a password with at least 12 characters")
        password_hash = hash_password(password)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            invite = self._lookup_access_code(connection, code, recovery=True)
            household_id, user_id = invite["household_id"], invite["subject_user_id"]
            active_member(connection, household_id, user_id)
            connection.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash, user_id))
            connection.execute("UPDATE access_codes SET redeemed_at=CURRENT_TIMESTAMP WHERE id=?", (invite["id"],))
            self._revoke_member_access(connection, user_id)
            audit(connection, "recovery_redeemed", household=household_id, actor=user_id, subject=invite["id"])

    @staticmethod
    def _revoke_member_access(connection, user_id):
        connection.execute("DELETE FROM auth_sessions WHERE user_id=?", (user_id,))
        connection.execute("""UPDATE access_codes SET revoked_at=CURRENT_TIMESTAMP
            WHERE (issuer_user_id=? OR subject_user_id=?) AND redeemed_at IS NULL AND revoked_at IS NULL""",
            (user_id, user_id))
        connection.execute("""UPDATE bank_link_attempts SET state='cancelled',sealed_link_token=NULL
            WHERE user_id=? AND state='started' AND (purpose='repair' OR sealed_link_token IS NULL)""", (user_id,))

    def update_login_identifiers(self, household_id, user_id, username, email, password):
        from .db import normalize_login, require_login_value
        username, email = require_login_value(username, "username"), normalize_login(email)
        if len(username) > 254 or len(email or "") > 254:
            raise ValueError("Use a login of at most 254 characters")
        self.consume_auth_attempt("profile:" + str(user_id))
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = active_member(connection, household_id, user_id)
            if not verify_password(password, row["password_hash"]):
                raise PermissionError("Current password is incorrect")
            connection.execute("UPDATE users SET username=?,email=? WHERE id=?", (username, email, user_id))
            audit(connection, "identifiers_changed", household=household_id, actor=user_id)

    def list_household_management(self, household_id, user_id):
        with self.connect() as connection:
            active_member(connection, household_id, user_id, owner=True)
            members = connection.execute("""SELECT id,name,role FROM users
                WHERE household_id=? AND removed_at IS NULL ORDER BY id""", (household_id,))
            invites = connection.execute("""SELECT id,expires_at FROM access_codes
                WHERE household_id=? AND purpose='join' AND revoked_at IS NULL AND redeemed_at IS NULL
                AND expires_at>? ORDER BY created_at""", (household_id, int(time.time())))
            return {"members": [dict(row) for row in members], "invitations": [dict(row) for row in invites],
                    "enrollment_enabled": self.settings.enrollment_enabled}

    def change_membership(self, household_id, user_id, target_id, action):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            active_member(connection, household_id, user_id, owner=True)
            try:
                target = active_member(connection, household_id, target_id)
            except PermissionError:
                raise LookupError("Member not found") from None
            if action == "transfer" and target_id != user_id:
                connection.execute("UPDATE users SET role='owner' WHERE id=?", (target_id,))
                connection.execute("UPDATE users SET role='member' WHERE id=?", (user_id,))
                self._revoke_member_access(connection, user_id)
            elif action == "remove":
                if target["role"] == "owner" and connection.execute("""SELECT COUNT(*) FROM users
                    WHERE household_id=? AND role='owner' AND removed_at IS NULL""", (household_id,)).fetchone()[0] == 1:
                    raise ValueError("Transfer ownership before removing the last owner")
                connection.execute("""UPDATE users SET removed_at=CURRENT_TIMESTAMP,
                    username=NULL,email=NULL,password_hash=NULL WHERE id=?""", (target_id,))
                self._revoke_member_access(connection, target_id)
            else:
                raise ValueError("Choose a different member to receive ownership")
            audit(connection, "membership_" + action, household=household_id, actor=user_id, subject=target_id)

    def revoke_member_sessions(self, household_id, user_id):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            active_member(connection, household_id, user_id)
            self._revoke_member_access(connection, user_id)
            audit(connection, "sessions_revoked", household=household_id, actor=user_id)

    def close_household(self, household_id, user_id, password):
        self.consume_auth_attempt("closure:" + str(user_id))
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            owner = active_member(connection, household_id, user_id, owner=True)
            if not verify_password(password, owner["password_hash"]):
                raise PermissionError("Current password is incorrect")
            if connection.execute("""SELECT 1 FROM users WHERE household_id=? AND id<>?
                AND role='owner' AND removed_at IS NULL""", (household_id, user_id)).fetchone():
                raise ValueError("Only the last owner can close the household")
            if connection.execute("SELECT 1 FROM plaid_items WHERE household_id=? AND status<>'disconnected'",
                                  (household_id,)).fetchone() or connection.execute("""SELECT 1 FROM bank_link_attempts
                                  WHERE household_id=? AND state IN ('started','exchanging') AND purpose='connect'""",
                                  (household_id,)).fetchone():
                raise ValueError("Resolve or disconnect the bank connection before closing the household")
            connection.execute("UPDATE households SET closed_at=CURRENT_TIMESTAMP,approved_institution_id=NULL WHERE id=?",
                               (household_id,))
            for row in connection.execute("SELECT id FROM users WHERE household_id=?", (household_id,)).fetchall():
                self._revoke_member_access(connection, row["id"])
            connection.execute("""UPDATE users SET removed_at=CURRENT_TIMESTAMP,username=NULL,email=NULL,password_hash=NULL
                WHERE household_id=? AND removed_at IS NULL""", (household_id,))
            audit(connection, "household_closed", household=household_id, actor=user_id)

    def set_approved_institution(self, household_id, institution_id):
        if institution_id is not None and institution_id not in self.settings.approved_institutions:
            raise ValueError("Institution is outside the deployment allowlist")
        with self.connect() as connection:
            updated = connection.execute("""UPDATE households SET approved_institution_id=?
                WHERE id=? AND closed_at IS NULL AND recovery_hold=0""", (institution_id, household_id)).rowcount
            if not updated:
                raise LookupError("Household not found")
            audit(connection, "bank_eligibility_changed", household=household_id)

    def export_household(self, household_id, user_id):
        """Read a consistent copy of this household's financial records."""
        with self.connect() as connection:
            connection.execute("BEGIN")
            active_member(connection, household_id, user_id, owner=True)
            queries = {
                "households": "SELECT id,name,timezone,active_budget_month_id FROM households WHERE id=?",
                "budget_months": "SELECT * FROM budget_months WHERE household_id=?",
                "paydays": "SELECT * FROM paydays WHERE household_id=?",
                "payday_schedules": "SELECT * FROM payday_schedules WHERE household_id=?",
                "payday_moves": """SELECT d.* FROM payday_moves d JOIN payday_schedules s ON s.id=d.schedule_id
                    WHERE s.household_id=?""",
                "merchant_category_rules": "SELECT * FROM merchant_category_rules WHERE household_id=?",
                "reserve_funds": "SELECT * FROM reserve_funds WHERE household_id=?",
                "reserve_entries": """SELECT e.* FROM reserve_entries e JOIN reserve_funds f ON f.id=e.fund_id
                    WHERE f.household_id=?""",
                "bank_connections": """SELECT id,institution_name,status FROM plaid_items WHERE household_id=?""",
            }
            month_tables = {
                "income_plan": "r.*", "budget_groups": "r.*", "expected_bills": "r.*",
                "cash_accounts": """r.id,r.budget_month_id,r.plaid_item_id,r.name,r.account_type,r.mask,
                    r.balance_cents,r.available_balance_cents,r.current_balance_cents,r.included_in_cash_reality""",
            }
            for table, columns in month_tables.items():
                queries[table] = (f"SELECT {columns} FROM {table} r JOIN budget_months m ON m.id=r.budget_month_id "
                                  "WHERE m.household_id=?")
            queries["budget_categories"] = """SELECT c.* FROM budget_categories c
                JOIN budget_groups g ON g.id=c.budget_group_id JOIN budget_months m ON m.id=g.budget_month_id
                WHERE m.household_id=?"""
            queries["manual_spending"] = """SELECT x.* FROM manual_spending x JOIN budget_categories c ON c.id=x.budget_category_id
                JOIN budget_groups g ON g.id=c.budget_group_id JOIN budget_months m ON m.id=g.budget_month_id
                WHERE m.household_id=?"""
            transaction_scope = """JOIN cash_accounts a ON a.id=t.cash_account_id
                JOIN budget_months m ON m.id=a.budget_month_id WHERE m.household_id=?"""
            queries["account_transactions"] = """SELECT t.id,t.cash_account_id,t.amount_cents,t.occurred_on,t.name,
                t.merchant_name,t.pending,t.reviewed,t.ignored,t.ignored_reason,t.budget_month_override_id
                FROM account_transactions t """ + transaction_scope
            for table in ("transaction_category_assignments", "transaction_refunds", "transaction_income"):
                queries[table] = (f"SELECT r.* FROM {table} r JOIN account_transactions t ON t.id=r.transaction_id "
                                  + transaction_scope)
            return {"format_version": 1, "records": {
                table: [dict(row) for row in connection.execute(query, (household_id,))]
                for table, query in queries.items()
            }}
