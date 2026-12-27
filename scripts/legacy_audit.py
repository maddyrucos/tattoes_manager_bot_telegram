"""Read-only aggregate audit of a COPY of the old aiogram 2 SQLite database."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def audit(path: Path) -> dict:
    if not path.is_file() or path.is_symlink():
        raise ValueError("Select a regular private copy of legacy DB")
    uri = path.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=2) as conn:
        conn.execute("PRAGMA query_only=ON")
        expected = {
            "users": {"user_id", "username", "name", "number"},
            "workers": {"user_id", "username", "name", "photos", "description", "admin"},
            "sessions": {"id", "worker", "client", "date", "time"},
        }
        for table, columns in expected.items():
            found = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if not columns <= found:
                raise ValueError("Not the expected legacy schema")
        queries = {
            "users": "SELECT COUNT(*) FROM users",
            "workers": "SELECT COUNT(*) FROM workers",
            "legacy_session_rows": "SELECT COUNT(*) FROM sessions",
            "legacy_day_off_markers": "SELECT COUNT(*) FROM sessions WHERE client='Выходной'",
            "orphan_worker_rows": "SELECT COUNT(*) FROM sessions s WHERE NOT EXISTS(SELECT 1 FROM workers w WHERE w.username=s.worker)",
            "orphan_client_rows": "SELECT COUNT(*) FROM sessions s WHERE s.client!='Выходной' AND NOT EXISTS(SELECT 1 FROM users u WHERE CAST(u.user_id AS TEXT)=s.client)",
            "duplicate_worker_username_groups": "SELECT COUNT(*) FROM (SELECT lower(trim(username)) FROM workers GROUP BY lower(trim(username)) HAVING COUNT(*)>1)",
            "duplicate_slot_groups": "SELECT COUNT(*) FROM (SELECT worker,date,CASE time WHEN '9:00' THEN '09:00' ELSE time END AS normalized FROM sessions WHERE client!='Выходной' GROUP BY worker,date,normalized HAVING COUNT(*)>1)",
            "unexpected_dates_or_times": "SELECT COUNT(*) FROM sessions WHERE date IS NULL OR date(date) IS NULL OR date(date)!=date OR time IS NULL OR time NOT IN ('9:00','09:00','14:00')",
        }
        return {key: conn.execute(sql).fetchone()[0] for key, sql in queries.items()}


def main():
    p = argparse.ArgumentParser(description="Counts only; no migration or writes")
    p.add_argument("legacy_copy", type=Path)
    args = p.parse_args()
    try:
        print(json.dumps(audit(args.legacy_copy), indent=2))
    except (ValueError, sqlite3.Error, OSError):
        p.exit(1, "Cannot audit selected legacy copy. No changes were made.\n")


if __name__ == "__main__":
    main()
