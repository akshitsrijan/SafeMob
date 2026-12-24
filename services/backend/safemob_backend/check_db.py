"""Looks at the database in DATABASE_URL and says whether `migrate` will work. It changes nothing.

    python -m safemob_backend.check_db

It is one read-only transaction without session settings or prepared statements, so it also works through a
transaction-mode pooler such as Neon's. The password, the address and the full URL are never printed.
"""
import os
import re
import sys

import psycopg
from psycopg.conninfo import conninfo_to_dict

from .db import MIGRATIONS

MIN_VERSION = 140000
_CREATES = re.compile(r"^CREATE\s+(TABLE|INDEX)\s+(\w+)", re.MULTILINE | re.IGNORECASE)


def created_by(sql: str) -> list[str]:
    """Names of the tables and indexes that a migration makes. PostgreSQL keeps both in one list of names."""
    return [name for _, name in _CREATES.findall(sql)]


def inspect(conn) -> dict:
    """Collect the facts. Every statement is a SELECT, and the transaction is read-only."""
    def one(sql, values=None):
        return conn.execute(sql, values).fetchone()

    number, version, replica, schema = one("""
        SELECT current_setting('server_version_num')::int, current_setting('server_version'), pg_is_in_recovery(),
               current_schema()""")
    superuser, create_tables, create_in_database = one("""
        SELECT r.rolsuper,
               coalesce(has_schema_privilege(current_schema(), 'CREATE'), false),
               has_database_privilege(current_database(), 'CREATE')
        FROM pg_roles r WHERE r.rolname = current_user""")
    installed = one("SELECT extversion FROM pg_extension WHERE extname = 'postgis'")
    available = one("SELECT default_version FROM pg_available_extensions WHERE name = 'postgis'")
    trusted = one("""SELECT coalesce(bool_or(v.trusted), false) FROM pg_available_extension_versions v
                     WHERE v.name = 'postgis'""")[0]
    facts = {
        "version_number": number, "version": version, "replica": replica, "schema": schema,
        "may_create_tables": create_tables,
        "postgis_installed": installed and installed[0], "postgis_available": available and available[0],
        "postgis_usable": one("SELECT to_regtype('geography') IS NOT NULL")[0],
        "may_create_extension": bool(superuser or (trusted and create_in_database)),
    }

    files = {path.name: path.read_text(encoding="utf-8") for path in sorted(MIGRATIONS.glob("*.sql"))}
    has_record = one("SELECT to_regclass('safemob_migrations') IS NOT NULL")[0]
    readable = has_record and one("""
        SELECT has_table_privilege(to_regclass('safemob_migrations'), 'SELECT') AND EXISTS (
            SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('safemob_migrations') AND attname = 'name'
            AND NOT attisdropped)""")[0]
    done = {row[0] for row in conn.execute("SELECT name FROM safemob_migrations")} if readable else set()
    facts["record_unreadable"] = has_record and not readable
    facts["applied"] = sorted(done)
    facts["pending"] = [name for name in files if name not in done]
    wanted = [name for file in facts["pending"] for name in created_by(files[file])]
    facts["clashes"] = [row[0] for row in conn.execute("""
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = current_schema() AND c.relname = ANY(%s::text[]) ORDER BY c.relname""", (wanted,))]
    return facts


def report(facts: dict) -> tuple[list[str], bool]:
    """Return lines for a person to read, and whether migrate should work."""
    lines, notes, problems = [f"PostgreSQL {facts['version']}"], [], []
    if facts["version_number"] < MIN_VERSION:
        problems.append("PostgreSQL 14 or newer is needed.")
    if facts["replica"]:
        problems.append("This is a read-only copy. Use the address of the primary server.")
    pending = facts["pending"]

    if facts["postgis_installed"]:
        lines.append(f"PostGIS {facts['postgis_installed']}: installed")
        if not facts["postgis_usable"]:
            problems.append("PostGIS is in a schema that this user does not search. Add that schema to its search_path.")
    elif not facts["postgis_available"]:
        lines.append("PostGIS: not available on this server")
        problems.append("PostGIS has to be made available by whoever runs the server.")
    else:
        lines.append(f"PostGIS {facts['postgis_available']}: available, not installed. migrate installs it")
        if not facts["may_create_extension"]:
            notes.append("PostgreSQL's own rules do not let this user install PostGIS, but some hosting providers allow it. "
                         "If migrate is refused, it changes nothing: let the administrator run CREATE EXTENSION postgis; "
                         "and run migrate again.")

    lines.append(f"May create tables{' in schema ' + facts['schema'] if facts['schema'] else ''}: "
                 + ("yes" if facts["may_create_tables"] else "no"))
    if pending and not facts["may_create_tables"]:
        problems.append("This user may not create tables here.")
    lines.append("May create extensions: " + ("yes" if facts["may_create_extension"] else "not by PostgreSQL's own rules"))

    lines.append("Migrations applied: " + (", ".join(facts["applied"]) or "none"))
    lines.append("Migrations to apply: " + (", ".join(pending) or "none, up to date"))
    if facts["record_unreadable"]:
        problems.append("A table named safemob_migrations exists, but it is not ours or this user may not read it.")
    lines.append("Existing names that clash with ours: " + (", ".join(facts["clashes"]) or "none"))
    if facts["clashes"]:
        problems.append("migrate would stop and change nothing. Use an empty schema or database, or rename these.")
    return lines + [f"NOTE: {n}" for n in notes] + [f"PROBLEM: {p}" for p in problems], not problems


def why_not_connected(error: Exception) -> str:
    """A fixed sentence. The original message can hold the address, or a piece of a password with special characters."""
    text = str(error).lower()
    for words, meaning in (
        (("password authentication failed", "no password supplied"), "The user name or password is wrong."),
        (("no pg_hba.conf entry",), "The server does not allow this user from this address, or it requires SSL."),
        (("ssl", "certificate"), "The encrypted connection failed. Check sslmode in DATABASE_URL."),
        (("timeout", "timed out"), "The server did not answer in time. Check the address, the port and the firewall."),
        (("refused",), "Nothing is listening at that address and port."),
        (("resolve", "name or service", "getaddrinfo", "nodename"), "The host name was not found."),
        (("does not exist",), "The database or the user does not exist."),
    ):
        if any(word in text for word in words):
            return meaning
    return "The reason is not shown, because it could contain parts of the address."


def main() -> int:
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("Set DATABASE_URL first")
        return 2
    try:
        conninfo_to_dict(url)
    except psycopg.Error:
        print("DATABASE_URL is not a valid address. Special characters in the password must be percent-encoded, "
              "for example @ as %40.")
        return 2
    try:
        with psycopg.connect(url, connect_timeout=15, prepare_threshold=None) as conn:
            conn.read_only = True
            lines, ready = report(inspect(conn))
            conn.rollback()
    except psycopg.OperationalError as error:
        print("Could not use the database. " + why_not_connected(error))
        return 2
    except psycopg.Error as error:
        print(f"The database refused a question (SQLSTATE {error.sqlstate}).")
        return 2
    print("\n".join(lines))
    print("Ready for: python -m safemob_backend.migrate" if ready else "Solve the problems above before running migrate.")
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
