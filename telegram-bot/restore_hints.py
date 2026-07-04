"""
Restore ready hints and their statuses from a JSON backup file.
"""

from __future__ import annotations

import json
from pathlib import Path

import database


BACKUP_PATH = Path(__file__).with_name("hints_backup.json")


def main() -> None:
    if not BACKUP_PATH.exists():
        raise FileNotFoundError(f"Backup file not found: {BACKUP_PATH.resolve()}")

    database.init_db()
    payload = json.loads(BACKUP_PATH.read_text(encoding="utf-8"))

    conn = database.get_content_connection()
    for item in payload:
        conn.execute(
            """
            INSERT INTO hints (server_key, org_key, file_id, media_type, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(server_key, org_key) DO UPDATE SET
                file_id = excluded.file_id,
                media_type = excluded.media_type,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (
                item["server_key"],
                item["org_key"],
                item["file_id"],
                item["media_type"],
                item.get("status", "actual"),
                item.get("updated_at", ""),
            ),
        )
    conn.commit()
    conn.close()
    print(f"Hints restored from: {BACKUP_PATH.resolve()}")


if __name__ == "__main__":
    main()
