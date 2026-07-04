"""
Export ready hints and their statuses to a JSON backup file.
"""

from __future__ import annotations

import json
from pathlib import Path

import database


BACKUP_PATH = Path(__file__).with_name("hints_backup.json")


def main() -> None:
    database.init_db()
    hints = database.list_hints()
    BACKUP_PATH.write_text(
        json.dumps(hints, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Hints backup saved to: {BACKUP_PATH.resolve()}")


if __name__ == "__main__":
    main()
