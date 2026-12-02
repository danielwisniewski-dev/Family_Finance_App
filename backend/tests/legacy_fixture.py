"""Seed deliberately old schemas without asking the current app to run on them."""
import time

from backend.app.auth import hash_password, hash_session_token, new_session_token


def legacy_household(repo, name, users=()):
    with repo.connect() as connection:
        household = connection.execute("INSERT INTO households(name) VALUES (?)", (name,)).lastrowid
        for user in users:
            connection.execute("""INSERT INTO users(household_id,name,username,email,password_hash)
                VALUES (?,?,?,?,?)""", (household, user["name"], user.get("username"), user.get("email"),
                                          hash_password(user["password"])))
        return household


def legacy_session(repo, username):
    token = new_session_token()
    with repo.connect() as connection:
        connection.execute("""INSERT INTO auth_sessions(user_id,token_hash,expires_at)
            VALUES ((SELECT id FROM users WHERE username=?),?,?)""",
            (username, hash_session_token(token), int(time.time()) + 86400))
    return token
