"""auth.directory: 目录账号建档/部门同步（v0.69）。"""
import sqlite3
import time

from .. import audit, config
from . import schema


def sync_directory_user(username: str, department: str = "") -> str | None:
    """目录认证成功后的用户建档/部门同步；返回 ok/revoked/no_user/local_only。"""
    username = (username or "").strip()
    if not username or len(username) > 64:
        return "no_user"
    department = (department or "").strip()[:64]
    role = (config.LDAP_DEFAULT_ROLE
            if config.LDAP_DEFAULT_ROLE in schema.ROLES else "user")
    created = False
    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        with schema._users_lock:
            row = conn.execute(
                "SELECT username, role, department, revoked, password_hash"
                " FROM api_users WHERE username = ?", (username,)).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT username, role, department, revoked, password_hash"
                    " FROM api_users WHERE lower(username) = lower(?)",
                    (username,)).fetchone()
                if row is not None:
                    username = row["username"]
            if row is not None:
                if row["revoked"]:
                    return "revoked"
                if row["password_hash"]:
                    return "local_only"
                if department and department != (row["department"] or ""):
                    conn.execute(
                        "UPDATE api_users SET department = ? WHERE username = ?",
                        (department, username))
                    conn.commit()
                return "ok"
            if not config.LDAP_AUTO_PROVISION:
                return "no_user"
            conn.execute(
                "INSERT OR IGNORE INTO api_users (username, key_hash, role, created,"
                " expires_at, department) VALUES (?,?,?,?,NULL,?)",
                (username, schema._hash(schema.generate_key()), role,
                 time.time(), department))
            conn.commit()
            created = True
    finally:
        conn.close()
    if created:
        audit.log(username, role, "目录账号建档", target=department)
    return "ok"


def sync_directory_users(dry_run: bool = True) -> dict:
    """批量同步目录用户（只增不删）；dry_run 只报告不落库。"""
    from .. import ldap_auth

    users = ldap_auth.list_directory_users()
    result = {"found": len(users), "created": 0, "updated": 0,
              "skipped": 0, "dry_run": dry_run, "users": []}
    if not users:
        return result
    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        with schema._users_lock:
            rows = {
                r["username"]: dict(r) for r in conn.execute(
                    "SELECT username, role, department, revoked, password_hash"
                    " FROM api_users")
            }
            folded = {name.casefold(): row for name, row in rows.items()}
            for item in users:
                name, department = item["username"], item["department"]
                current = rows.get(name) or folded.get(name.casefold())
                if current is not None:
                    name = current["username"]
                    if current["revoked"]:
                        action = "skipped"
                    elif current["password_hash"]:
                        action = "skipped"
                    elif department and department != (current["department"] or ""):
                        action = "updated"
                        if not dry_run:
                            conn.execute(
                                "UPDATE api_users SET department = ?"
                                " WHERE username = ?", (department, name))
                    else:
                        action = "skipped"
                elif not config.LDAP_AUTO_PROVISION:
                    action = "skipped"
                else:
                    action = "created"
                    if not dry_run:
                        role = (config.LDAP_DEFAULT_ROLE
                                if config.LDAP_DEFAULT_ROLE in schema.ROLES else "user")
                        conn.execute(
                            "INSERT OR IGNORE INTO api_users (username, key_hash, role,"
                            " created, expires_at, department)"
                            " VALUES (?,?,?,?,NULL,?)",
                            (name, schema._hash(schema.generate_key()), role,
                             time.time(), department))
                result[action] += 1
                result["users"].append(
                    {"username": name, "department": department, "action": action})
            if not dry_run:
                conn.commit()
            return result
    finally:
        conn.close()
