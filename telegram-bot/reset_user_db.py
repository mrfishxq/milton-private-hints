"""
Reset only user-related bot data.

This recreates the separate user database without touching the content
database that stores hints and their statuses.
"""

from pathlib import Path

import database
from config import USER_DB_PATH


def main() -> None:
    user_db_path = Path(USER_DB_PATH)
    if user_db_path.exists():
        user_db_path.unlink()

    database.init_db()
    print(f"User database reset: {user_db_path.resolve()}")


if __name__ == "__main__":
    main()
