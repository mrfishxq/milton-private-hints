"""
SQLite helpers for the hints Telegram bot.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from config import CONTENT_DB_PATH, USER_DB_PATH


USER_TABLES = (
    "custom_orders",
    "private_requests",
    "private_install_codes",
    "private_install_migrations",
    "private_install_meta",
    "ai_access_requests",
    "ai_access_users",
    "channel_access",
    "user_preferences",
    "user_activity",
    "favorite_hints",
    "org_notification_prefs",
    "blacklist_users",
    "admin_notifications",
)

STATELESS_TEST_USERNAMES = {"miltonxq"}


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def get_content_connection() -> sqlite3.Connection:
    return _connect(CONTENT_DB_PATH)


def get_user_connection() -> sqlite3.Connection:
    return _connect(USER_DB_PATH)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def is_stateless_test_username(username: str | None) -> bool:
    return (username or "").strip().lstrip("@").lower() in STATELESS_TEST_USERNAMES


def _init_content_db() -> None:
    conn = get_content_connection()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS hints (
            server_key  TEXT NOT NULL,
            org_key     TEXT NOT NULL,
            file_id     TEXT NOT NULL,
            media_type  TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'actual',
            updated_at  TEXT NOT NULL,
            PRIMARY KEY (server_key, org_key)
        );

        CREATE TABLE IF NOT EXISTS hint_reports (
            server_key   TEXT NOT NULL,
            org_key      TEXT NOT NULL,
            user_id      INTEGER NOT NULL,
            reason       TEXT DEFAULT '',
            created_at   TEXT NOT NULL,
            PRIMARY KEY (server_key, org_key, user_id)
        );

        CREATE TABLE IF NOT EXISTS hint_downloads (
            server_key        TEXT NOT NULL,
            org_key           TEXT NOT NULL,
            user_id           INTEGER NOT NULL,
            download_count    INTEGER NOT NULL DEFAULT 0,
            first_download_at TEXT NOT NULL,
            last_download_at  TEXT NOT NULL,
            PRIMARY KEY (server_key, org_key, user_id)
        );

        CREATE TABLE IF NOT EXISTS ai_sources (
            source_url    TEXT PRIMARY KEY,
            title         TEXT DEFAULT '',
            fetched_at    TEXT NOT NULL,
            raw_text      TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ai_chunks (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            source_url    TEXT NOT NULL,
            source_title  TEXT DEFAULT '',
            chunk_index   INTEGER NOT NULL,
            heading       TEXT DEFAULT '',
            content       TEXT NOT NULL,
            created_at    TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_hint_reports_lookup
            ON hint_reports(server_key, org_key);
        CREATE INDEX IF NOT EXISTS idx_hint_downloads_lookup
            ON hint_downloads(server_key, org_key);
        """
    )
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(hints)").fetchall()
    }
    if "status" not in columns:
        conn.execute(
            "ALTER TABLE hints ADD COLUMN status TEXT NOT NULL DEFAULT 'actual'"
        )
    report_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(hint_reports)").fetchall()
    }
    if "reason" not in report_columns:
        conn.execute("ALTER TABLE hint_reports ADD COLUMN reason TEXT DEFAULT ''")
    conn.commit()
    conn.close()


def _init_user_db() -> None:
    conn = get_user_connection()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS custom_orders (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id              INTEGER NOT NULL,
            username             TEXT DEFAULT '',
            first_name           TEXT DEFAULT '',
            last_name            TEXT DEFAULT '',
            requested_server     TEXT NOT NULL,
            requested_org        TEXT NOT NULL,
            details              TEXT NOT NULL,
            status               TEXT NOT NULL DEFAULT 'pending_review',
            admin_price          TEXT DEFAULT '',
            admin_msg_id         INTEGER DEFAULT 0,
            price_sent_at        TEXT DEFAULT '',
            user_decision_at     TEXT DEFAULT '',
            payment_file_id      TEXT DEFAULT '',
            payment_admin_msg_id INTEGER DEFAULT 0,
            payment_sent_at      TEXT DEFAULT '',
            delivery_file_id     TEXT DEFAULT '',
            work_started_at      TEXT DEFAULT '',
            delivered_at         TEXT DEFAULT '',
            review_rating        INTEGER DEFAULT 0,
            review_comment       TEXT DEFAULT '',
            review_created_at    TEXT DEFAULT '',
            created_at           TEXT NOT NULL,
            updated_at           TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS private_requests (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL,
            username     TEXT DEFAULT '',
            first_name   TEXT DEFAULT '',
            last_name    TEXT DEFAULT '',
            file_id      TEXT NOT NULL,
            status       TEXT NOT NULL DEFAULT 'pending',
            deny_reason  TEXT DEFAULT '',
            admin_msg_id INTEGER DEFAULT 0,
            created_at   TEXT NOT NULL,
            reviewed_at  TEXT DEFAULT '',
            review_rating INTEGER DEFAULT 0,
            review_comment TEXT DEFAULT '',
            review_created_at TEXT DEFAULT ''
        );

        CREATE INDEX IF NOT EXISTS idx_private_requests_user_id
            ON private_requests(user_id);
        CREATE INDEX IF NOT EXISTS idx_private_requests_status
            ON private_requests(status);

        CREATE TABLE IF NOT EXISTS private_install_codes (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id   INTEGER NOT NULL,
            user_id      INTEGER NOT NULL,
            code         TEXT NOT NULL UNIQUE,
            status       TEXT NOT NULL DEFAULT 'active',
            created_at   TEXT NOT NULL,
            assigned_username TEXT DEFAULT '',
            assigned_username_normalized TEXT DEFAULT '',
            used_at      TEXT DEFAULT '',
            block_reason TEXT DEFAULT '',
            blocked_at   TEXT DEFAULT '',
            expires_at   TEXT DEFAULT '',
            generation   INTEGER NOT NULL DEFAULT 1,
            revoked_at   TEXT DEFAULT '',
            revocation_reason TEXT DEFAULT ''
        );

        CREATE INDEX IF NOT EXISTS idx_private_install_codes_user_id
            ON private_install_codes(user_id);
        CREATE INDEX IF NOT EXISTS idx_private_install_codes_code
            ON private_install_codes(code);

        CREATE TABLE IF NOT EXISTS private_install_devices (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            code               TEXT NOT NULL,
            user_id            INTEGER NOT NULL,
            device_fingerprint TEXT NOT NULL,
            computer_name      TEXT DEFAULT '',
            os_user            TEXT DEFAULT '',
            platform           TEXT DEFAULT '',
            install_path       TEXT DEFAULT '',
            first_used_at      TEXT NOT NULL,
            last_used_at       TEXT NOT NULL,
            use_count          INTEGER NOT NULL DEFAULT 1,
            UNIQUE(code, device_fingerprint)
        );

        CREATE INDEX IF NOT EXISTS idx_private_install_devices_code
            ON private_install_devices(code);
        CREATE INDEX IF NOT EXISTS idx_private_install_devices_user_id
            ON private_install_devices(user_id);

        CREATE TABLE IF NOT EXISTS private_install_meta (
            id                  INTEGER PRIMARY KEY CHECK (id = 1),
            current_generation  INTEGER NOT NULL DEFAULT 1,
            last_migration_at   TEXT DEFAULT '',
            last_backup_path    TEXT DEFAULT ''
        );

        INSERT OR IGNORE INTO private_install_meta (id, current_generation)
        VALUES (1, 1);

        CREATE TABLE IF NOT EXISTS private_install_migrations (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            from_generation  INTEGER NOT NULL,
            to_generation    INTEGER NOT NULL,
            revoked_count    INTEGER NOT NULL DEFAULT 0,
            backup_path      TEXT NOT NULL,
            initiated_by     INTEGER NOT NULL DEFAULT 0,
            created_at       TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ai_access_requests (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL,
            username      TEXT DEFAULT '',
            first_name    TEXT DEFAULT '',
            last_name     TEXT DEFAULT '',
            file_id       TEXT NOT NULL,
            status        TEXT NOT NULL DEFAULT 'pending',
            deny_reason   TEXT DEFAULT '',
            admin_msg_id  INTEGER DEFAULT 0,
            created_at    TEXT NOT NULL,
            reviewed_at   TEXT DEFAULT ''
        );

        CREATE INDEX IF NOT EXISTS idx_ai_access_requests_user_id
            ON ai_access_requests(user_id);
        CREATE INDEX IF NOT EXISTS idx_ai_access_requests_status
            ON ai_access_requests(status);

        CREATE TABLE IF NOT EXISTS ai_access_users (
            user_id       INTEGER PRIMARY KEY,
            granted_at    TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS channel_access (
            user_id       INTEGER PRIMARY KEY,
            confirmed_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS user_preferences (
            user_id            INTEGER PRIMARY KEY,
            welcome_seen_at    TEXT DEFAULT '',
            private_demo_seen_at TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS user_activity (
            user_id         INTEGER PRIMARY KEY,
            username        TEXT DEFAULT '',
            first_name      TEXT DEFAULT '',
            last_name       TEXT DEFAULT '',
            first_seen_at   TEXT NOT NULL,
            last_seen_at    TEXT NOT NULL,
            interactions    INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS favorite_hints (
            user_id         INTEGER NOT NULL,
            server_key      TEXT NOT NULL,
            org_key         TEXT NOT NULL,
            created_at      TEXT NOT NULL,
            PRIMARY KEY (user_id, server_key, org_key)
        );

        CREATE TABLE IF NOT EXISTS org_notification_prefs (
            user_id         INTEGER NOT NULL,
            server_key      TEXT NOT NULL,
            org_key         TEXT NOT NULL,
            created_at      TEXT NOT NULL,
            PRIMARY KEY (user_id, server_key, org_key)
        );

        CREATE TABLE IF NOT EXISTS blacklist_users (
            user_id         INTEGER PRIMARY KEY,
            username        TEXT DEFAULT '',
            first_name      TEXT DEFAULT '',
            last_name       TEXT DEFAULT '',
            added_at        TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS admin_notifications (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            kind          TEXT NOT NULL,
            ref_id        INTEGER DEFAULT 0,
            text          TEXT DEFAULT '',
            file_id       TEXT DEFAULT '',
            parse_mode    TEXT DEFAULT '',
            created_at    TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_user_activity_last_seen
            ON user_activity(last_seen_at DESC);
        CREATE INDEX IF NOT EXISTS idx_user_activity_username
            ON user_activity(username);
        CREATE INDEX IF NOT EXISTS idx_favorite_hints_user
            ON favorite_hints(user_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_org_notification_prefs_lookup
            ON org_notification_prefs(server_key, org_key, user_id);
        CREATE INDEX IF NOT EXISTS idx_blacklist_users_user
            ON blacklist_users(user_id);
        """
    )
    admin_notification_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(admin_notifications)").fetchall()
    }
    if "ref_id" not in admin_notification_columns:
        conn.execute(
            "ALTER TABLE admin_notifications ADD COLUMN ref_id INTEGER DEFAULT 0"
        )

    custom_order_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(custom_orders)").fetchall()
    }
    for column_name, definition in (
        ("delivery_file_id", "TEXT DEFAULT ''"),
        ("work_started_at", "TEXT DEFAULT ''"),
        ("delivered_at", "TEXT DEFAULT ''"),
        ("review_rating", "INTEGER DEFAULT 0"),
        ("review_comment", "TEXT DEFAULT ''"),
        ("review_created_at", "TEXT DEFAULT ''"),
    ):
        if column_name not in custom_order_columns:
            conn.execute(
                f"ALTER TABLE custom_orders ADD COLUMN {column_name} {definition}"
            )
    ai_access_request_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(ai_access_requests)").fetchall()
    }
    for column_name, definition in (
        ("deny_reason", "TEXT DEFAULT ''"),
        ("admin_msg_id", "INTEGER DEFAULT 0"),
        ("reviewed_at", "TEXT DEFAULT ''"),
    ):
        if column_name not in ai_access_request_columns:
            conn.execute(
                f"ALTER TABLE ai_access_requests ADD COLUMN {column_name} {definition}"
            )
    private_request_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(private_requests)").fetchall()
    }
    for column_name, definition in (
        ("review_rating", "INTEGER DEFAULT 0"),
        ("review_comment", "TEXT DEFAULT ''"),
        ("review_created_at", "TEXT DEFAULT ''"),
    ):
        if column_name not in private_request_columns:
            conn.execute(
                f"ALTER TABLE private_requests ADD COLUMN {column_name} {definition}"
            )
    private_install_code_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(private_install_codes)").fetchall()
    }
    for column_name, definition in (
        ("assigned_username", "TEXT DEFAULT ''"),
        ("assigned_username_normalized", "TEXT DEFAULT ''"),
        ("block_reason", "TEXT DEFAULT ''"),
        ("blocked_at", "TEXT DEFAULT ''"),
        ("expires_at", "TEXT DEFAULT ''"),
        ("generation", "INTEGER NOT NULL DEFAULT 1"),
        ("revoked_at", "TEXT DEFAULT ''"),
        ("revocation_reason", "TEXT DEFAULT ''"),
    ):
        if column_name not in private_install_code_columns:
            conn.execute(
                f"ALTER TABLE private_install_codes ADD COLUMN {column_name} {definition}"
            )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_private_install_codes_assigned_username
            ON private_install_codes(assigned_username_normalized)
        """
    )
    user_preference_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(user_preferences)").fetchall()
    }
    if "private_demo_seen_at" not in user_preference_columns:
        conn.execute(
            "ALTER TABLE user_preferences ADD COLUMN private_demo_seen_at TEXT DEFAULT ''"
        )
    conn.commit()
    conn.close()


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table' AND name = ?
        """,
        (table_name,),
    ).fetchone()
    return row is not None


def _copy_table_if_needed(
    source_conn: sqlite3.Connection,
    target_conn: sqlite3.Connection,
    table_name: str,
) -> None:
    if not _table_exists(source_conn, table_name):
        return

    source_count = source_conn.execute(
        f"SELECT COUNT(*) FROM {table_name}"
    ).fetchone()[0]
    if source_count == 0:
        return

    target_count = target_conn.execute(
        f"SELECT COUNT(*) FROM {table_name}"
    ).fetchone()[0]
    if target_count > 0:
        return

    rows = source_conn.execute(f"SELECT * FROM {table_name}").fetchall()
    if not rows:
        return

    columns = rows[0].keys()
    quoted_columns = ", ".join(columns)
    placeholders = ", ".join("?" for _ in columns)
    target_conn.executemany(
        f"INSERT INTO {table_name} ({quoted_columns}) VALUES ({placeholders})",
        [tuple(row[column] for column in columns) for row in rows],
    )

    if table_name in {"custom_orders", "private_requests"}:
        sequence_row = source_conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = ?",
            (table_name,),
        ).fetchone()
        if sequence_row:
            target_conn.execute(
                """
                INSERT INTO sqlite_sequence (name, seq)
                VALUES (?, ?)
                ON CONFLICT(name) DO UPDATE SET seq = excluded.seq
                """,
                (table_name, sequence_row["seq"]),
            )


def _clear_legacy_user_tables(content_conn: sqlite3.Connection) -> None:
    for table_name in USER_TABLES:
        if _table_exists(content_conn, table_name):
            content_conn.execute(f"DELETE FROM {table_name}")

    if _table_exists(content_conn, "sqlite_sequence"):
        content_conn.execute(
            "DELETE FROM sqlite_sequence WHERE name IN ('custom_orders', 'private_requests', 'ai_access_requests')"
        )


def _migrate_user_data() -> None:
    content_conn = get_content_connection()
    user_conn = get_user_connection()

    for table_name in USER_TABLES:
        _copy_table_if_needed(content_conn, user_conn, table_name)

    user_conn.commit()
    _clear_legacy_user_tables(content_conn)
    content_conn.commit()

    user_conn.close()
    content_conn.close()


def init_db() -> None:
    _init_content_db()
    _init_user_db()
    _migrate_user_data()


def set_channel_access_confirmed(user_id: int) -> None:
    conn = get_user_connection()
    conn.execute(
        """
        INSERT INTO channel_access (user_id, confirmed_at)
        VALUES (?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            confirmed_at = excluded.confirmed_at
        """,
        (user_id, _now()),
    )
    conn.commit()
    conn.close()


def has_channel_access(user_id: int) -> bool:
    conn = get_user_connection()
    row = conn.execute(
        "SELECT 1 FROM channel_access WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    return row is not None


def has_seen_welcome(user_id: int) -> bool:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT welcome_seen_at
        FROM user_preferences
        WHERE user_id = ? AND welcome_seen_at != ''
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return row is not None


def has_seen_private_demo(user_id: int) -> bool:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT private_demo_seen_at
        FROM user_preferences
        WHERE user_id = ? AND private_demo_seen_at != ''
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return row is not None


def mark_welcome_seen(user_id: int) -> None:
    conn = get_user_connection()
    conn.execute(
        """
        INSERT INTO user_preferences (user_id, welcome_seen_at)
        VALUES (?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            welcome_seen_at = excluded.welcome_seen_at
        """,
        (user_id, _now()),
    )
    conn.commit()
    conn.close()


def mark_private_demo_seen(user_id: int) -> None:
    conn = get_user_connection()
    conn.execute(
        """
        INSERT INTO user_preferences (user_id, private_demo_seen_at)
        VALUES (?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            private_demo_seen_at = excluded.private_demo_seen_at
        """,
        (user_id, _now()),
    )
    conn.commit()
    conn.close()


def touch_user_activity(
    user_id: int,
    username: str = "",
    first_name: str = "",
    last_name: str = "",
) -> None:
    conn = get_user_connection()
    now = _now()
    conn.execute(
        """
        INSERT INTO user_activity (
            user_id, username, first_name, last_name,
            first_seen_at, last_seen_at, interactions
        )
        VALUES (?, ?, ?, ?, ?, ?, 1)
        ON CONFLICT(user_id) DO UPDATE SET
            username = excluded.username,
            first_name = excluded.first_name,
            last_name = excluded.last_name,
            last_seen_at = excluded.last_seen_at,
            interactions = user_activity.interactions + 1
        """,
        (user_id, username, first_name, last_name, now, now),
    )
    conn.commit()
    conn.close()


def get_user_stats() -> dict:
    conn = get_user_connection()
    total_users = conn.execute("SELECT COUNT(*) FROM user_activity").fetchone()[0]
    active_7d = conn.execute(
        """
        SELECT COUNT(*)
        FROM user_activity
        WHERE last_seen_at >= datetime('now', '-7 days')
        """
    ).fetchone()[0]
    active_24h = conn.execute(
        """
        SELECT COUNT(*)
        FROM user_activity
        WHERE last_seen_at >= datetime('now', '-1 day')
        """
    ).fetchone()[0]
    private_paid_users = conn.execute(
        """
        SELECT COUNT(DISTINCT user_id)
        FROM private_requests
        WHERE status = 'approved'
        """
    ).fetchone()[0]
    custom_orders_total = conn.execute(
        "SELECT COUNT(*) FROM custom_orders"
    ).fetchone()[0]
    custom_orders_active = conn.execute(
        """
        SELECT COUNT(*)
        FROM custom_orders
        WHERE status IN (
            'pending_review',
            'waiting_user_decision',
            'waiting_payment',
            'payment_sent',
            'in_progress',
            'delivered'
        )
        """
    ).fetchone()[0]
    reviews_total = conn.execute(
        """
        SELECT
            (SELECT COUNT(*) FROM custom_orders WHERE status = 'completed' AND review_rating > 0) +
            (SELECT COUNT(*) FROM private_requests WHERE status = 'approved' AND review_rating > 0)
        """
    ).fetchone()[0]
    conn.close()
    content_conn = get_content_connection()
    hint_downloads_total = content_conn.execute(
        "SELECT COALESCE(SUM(download_count), 0) FROM hint_downloads"
    ).fetchone()[0]
    content_conn.close()
    return {
        "total_users": total_users,
        "active_7d": active_7d,
        "active_24h": active_24h,
        "private_paid_users": private_paid_users,
        "custom_orders_total": custom_orders_total,
        "custom_orders_active": custom_orders_active,
        "hint_downloads_total": hint_downloads_total,
        "reviews_total": reviews_total,
    }


def get_all_user_ids() -> list[int]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT user_id
        FROM user_activity
        ORDER BY last_seen_at DESC
        """
    ).fetchall()
    conn.close()
    return [row["user_id"] for row in rows]


def get_private_app_user_ids() -> list[int]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT DISTINCT user_id
        FROM (
            SELECT user_id
            FROM private_requests
            WHERE status = 'approved' AND user_id > 0
            UNION
            SELECT user_id
            FROM private_install_codes
            WHERE user_id > 0 AND status != 'revoked'
            UNION
            SELECT user_id
            FROM private_install_devices
            WHERE user_id > 0
        )
        ORDER BY user_id
        """
    ).fetchall()
    conn.close()
    return [int(row["user_id"]) for row in rows]


def add_favorite_hint(user_id: int, server_key: str, org_key: str) -> None:
    conn = get_user_connection()
    conn.execute(
        """
        INSERT INTO favorite_hints (user_id, server_key, org_key, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, server_key, org_key) DO NOTHING
        """,
        (user_id, server_key, org_key, _now()),
    )
    conn.commit()
    conn.close()


def remove_favorite_hint(user_id: int, server_key: str, org_key: str) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        DELETE FROM favorite_hints
        WHERE user_id = ? AND server_key = ? AND org_key = ?
        """,
        (user_id, server_key, org_key),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def is_favorite_hint(user_id: int, server_key: str, org_key: str) -> bool:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT 1
        FROM favorite_hints
        WHERE user_id = ? AND server_key = ? AND org_key = ?
        """,
        (user_id, server_key, org_key),
    ).fetchone()
    conn.close()
    return row is not None


def list_favorite_hints(user_id: int) -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT user_id, server_key, org_key, created_at
        FROM favorite_hints
        WHERE user_id = ?
        ORDER BY created_at DESC
        """,
        (user_id,),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def list_org_notification_prefs(user_id: int, server_key: str) -> list[str]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT org_key
        FROM org_notification_prefs
        WHERE user_id = ? AND server_key = ?
        ORDER BY org_key ASC
        """,
        (user_id, server_key),
    ).fetchall()
    conn.close()
    return [row["org_key"] for row in rows]


def is_org_notification_enabled(user_id: int, server_key: str, org_key: str) -> bool:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT 1
        FROM org_notification_prefs
        WHERE user_id = ? AND server_key = ? AND org_key = ?
        """,
        (user_id, server_key, org_key),
    ).fetchone()
    conn.close()
    return row is not None


def set_org_notification_enabled(
    user_id: int,
    server_key: str,
    org_key: str,
    enabled: bool,
) -> bool:
    conn = get_user_connection()
    changed = False
    if enabled:
        cur = conn.execute(
            """
            INSERT INTO org_notification_prefs (user_id, server_key, org_key, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, server_key, org_key) DO NOTHING
            """,
            (user_id, server_key, org_key, _now()),
        )
        changed = cur.rowcount > 0
    else:
        cur = conn.execute(
            """
            DELETE FROM org_notification_prefs
            WHERE user_id = ? AND server_key = ? AND org_key = ?
            """,
            (user_id, server_key, org_key),
        )
        changed = cur.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def get_user_ids_for_hint_update(server_key: str, org_key: str) -> list[int]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT ua.user_id
        FROM user_activity ua
        LEFT JOIN blacklist_users bl
            ON bl.user_id = ua.user_id
        LEFT JOIN (
            SELECT DISTINCT user_id
            FROM org_notification_prefs
            WHERE server_key = ?
        ) any_pref
            ON any_pref.user_id = ua.user_id
        LEFT JOIN org_notification_prefs exact_pref
            ON exact_pref.user_id = ua.user_id
           AND exact_pref.server_key = ?
           AND exact_pref.org_key = ?
        WHERE bl.user_id IS NULL
          AND (any_pref.user_id IS NULL OR exact_pref.user_id IS NOT NULL)
        ORDER BY ua.last_seen_at DESC
        """,
        (server_key, server_key, org_key),
    ).fetchall()
    conn.close()
    return [row["user_id"] for row in rows]


def find_user_by_username(username: str) -> dict | None:
    normalized = username.lstrip("@").strip().lower()
    if not normalized:
        return None

    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT user_id, username, first_name, last_name
        FROM user_activity
        WHERE lower(username) = ?
        ORDER BY last_seen_at DESC
        LIMIT 1
        """,
        (normalized,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def find_blacklisted_user_by_username(username: str) -> dict | None:
    normalized = username.lstrip("@").strip().lower()
    if not normalized:
        return None

    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT user_id, username, first_name, last_name, added_at
        FROM blacklist_users
        WHERE lower(username) = ?
        LIMIT 1
        """,
        (normalized,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def is_user_blacklisted(user_id: int) -> bool:
    conn = get_user_connection()
    row = conn.execute(
        "SELECT 1 FROM blacklist_users WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    return row is not None


def add_user_to_blacklist(user_id: int, username: str = "", first_name: str = "", last_name: str = "") -> None:
    conn = get_user_connection()
    conn.execute(
        """
        INSERT INTO blacklist_users (user_id, username, first_name, last_name, added_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            username = excluded.username,
            first_name = excluded.first_name,
            last_name = excluded.last_name,
            added_at = excluded.added_at
        """,
        (user_id, username, first_name, last_name, _now()),
    )
    conn.commit()
    conn.close()


def remove_user_from_blacklist(user_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        "DELETE FROM blacklist_users WHERE user_id = ?",
        (user_id,),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def list_blacklisted_users() -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT user_id, username, first_name, last_name, added_at
        FROM blacklist_users
        ORDER BY added_at DESC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def replace_ai_source(source_url: str, title: str, raw_text: str, chunks: list[dict]) -> None:
    conn = get_content_connection()
    conn.execute(
        """
        INSERT INTO ai_sources (source_url, title, fetched_at, raw_text)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(source_url) DO UPDATE SET
            title = excluded.title,
            fetched_at = excluded.fetched_at,
            raw_text = excluded.raw_text
        """,
        (source_url, title, _now(), raw_text),
    )
    conn.execute("DELETE FROM ai_chunks WHERE source_url = ?", (source_url,))
    conn.executemany(
        """
        INSERT INTO ai_chunks (
            source_url, source_title, chunk_index, heading, content, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (
                source_url,
                title,
                chunk["chunk_index"],
                chunk.get("heading", ""),
                chunk["content"],
                _now(),
            )
            for chunk in chunks
        ],
    )
    conn.commit()
    conn.close()


def clear_ai_knowledge() -> None:
    conn = get_content_connection()
    conn.execute("DELETE FROM ai_chunks")
    conn.execute("DELETE FROM ai_sources")
    conn.commit()
    conn.close()


def get_ai_source_stats() -> dict:
    conn = get_content_connection()
    source_count = conn.execute("SELECT COUNT(*) FROM ai_sources").fetchone()[0]
    chunk_count = conn.execute("SELECT COUNT(*) FROM ai_chunks").fetchone()[0]
    last_fetch = conn.execute(
        "SELECT MAX(fetched_at) FROM ai_sources"
    ).fetchone()[0] or ""
    conn.close()
    return {
        "source_count": source_count,
        "chunk_count": chunk_count,
        "last_fetch": last_fetch,
    }


def list_ai_chunks() -> list[dict]:
    conn = get_content_connection()
    rows = conn.execute(
        """
        SELECT source_url, source_title, chunk_index, heading, content
        FROM ai_chunks
        ORDER BY source_title, chunk_index
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def queue_admin_notification(
    kind: str,
    ref_id: int = 0,
    text: str = "",
    file_id: str = "",
    parse_mode: str = "",
) -> None:
    conn = get_user_connection()
    conn.execute(
        """
        INSERT INTO admin_notifications (kind, ref_id, text, file_id, parse_mode, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (kind, ref_id, text, file_id, parse_mode, _now()),
    )
    conn.commit()
    conn.close()


def count_admin_notifications() -> int:
    conn = get_user_connection()
    count = conn.execute(
        "SELECT COUNT(*) FROM admin_notifications"
    ).fetchone()[0]
    conn.close()
    return count


def get_admin_notifications() -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT *
        FROM admin_notifications
        ORDER BY id ASC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def clear_admin_notifications() -> None:
    conn = get_user_connection()
    conn.execute("DELETE FROM admin_notifications")
    conn.commit()
    conn.close()


def upsert_hint(server_key: str, org_key: str, file_id: str, media_type: str) -> None:
    conn = get_content_connection()
    conn.execute(
        """
        INSERT INTO hints (server_key, org_key, file_id, media_type, status, updated_at)
        VALUES (?, ?, ?, ?, 'actual', ?)
        ON CONFLICT(server_key, org_key) DO UPDATE SET
            file_id = excluded.file_id,
            media_type = excluded.media_type,
            status = 'actual',
            updated_at = excluded.updated_at
        """,
        (server_key, org_key, file_id, media_type, _now()),
    )
    conn.execute(
        "DELETE FROM hint_reports WHERE server_key = ? AND org_key = ?",
        (server_key, org_key),
    )
    conn.commit()
    conn.close()


def get_hint(server_key: str, org_key: str) -> dict | None:
    conn = get_content_connection()
    row = conn.execute(
        "SELECT * FROM hints WHERE server_key = ? AND org_key = ?",
        (server_key, org_key),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_hint_status_map(server_key: str) -> dict[str, str]:
    conn = get_content_connection()
    rows = conn.execute(
        """
        SELECT org_key, status
        FROM hints
        WHERE server_key = ?
        """,
        (server_key,),
    ).fetchall()
    conn.close()
    return {row["org_key"]: row["status"] for row in rows}


def list_hints() -> list[dict]:
    conn = get_content_connection()
    rows = conn.execute(
        """
        SELECT
            h.*,
            COALESCE(r.report_count, 0) AS report_count,
            COALESCE(d.download_count, 0) AS download_count
        FROM hints h
        LEFT JOIN (
            SELECT server_key, org_key, COUNT(*) AS report_count
            FROM hint_reports
            GROUP BY server_key, org_key
        ) r
            ON h.server_key = r.server_key
           AND h.org_key = r.org_key
        LEFT JOIN (
            SELECT server_key, org_key, COALESCE(SUM(download_count), 0) AS download_count
            FROM hint_downloads
            GROUP BY server_key, org_key
        ) d
            ON h.server_key = d.server_key
           AND h.org_key = d.org_key
        ORDER BY h.server_key ASC, h.org_key ASC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def increment_hint_download(server_key: str, org_key: str, user_id: int) -> None:
    conn = get_content_connection()
    now = _now()
    conn.execute(
        """
        INSERT INTO hint_downloads (
            server_key, org_key, user_id, download_count, first_download_at, last_download_at
        )
        VALUES (?, ?, ?, 1, ?, ?)
        ON CONFLICT(server_key, org_key, user_id) DO UPDATE SET
            download_count = hint_downloads.download_count + 1,
            last_download_at = excluded.last_download_at
        """,
        (server_key, org_key, user_id, now, now),
    )
    conn.commit()
    conn.close()


def set_hint_status(server_key: str, org_key: str, status: str) -> bool:
    conn = get_content_connection()
    cur = conn.execute(
        "UPDATE hints SET status = ? WHERE server_key = ? AND org_key = ?",
        (status, server_key, org_key),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def get_report_count(server_key: str, org_key: str) -> int:
    conn = get_content_connection()
    count = conn.execute(
        "SELECT COUNT(*) FROM hint_reports WHERE server_key = ? AND org_key = ?",
        (server_key, org_key),
    ).fetchone()[0]
    conn.close()
    return count


def add_stale_report(
    server_key: str,
    org_key: str,
    user_id: int,
    reason: str,
) -> tuple[bool, int, bool]:
    conn = get_content_connection()
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO hint_reports (server_key, org_key, user_id, reason, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (server_key, org_key, user_id, reason, _now()),
    )
    report_added = cur.rowcount > 0
    count = conn.execute(
        "SELECT COUNT(*) FROM hint_reports WHERE server_key = ? AND org_key = ?",
        (server_key, org_key),
    ).fetchone()[0]
    auto_marked = False
    if count >= 15:
        status_row = conn.execute(
            "SELECT status FROM hints WHERE server_key = ? AND org_key = ?",
            (server_key, org_key),
        ).fetchone()
        if status_row and status_row["status"] != "stale":
            conn.execute(
                "UPDATE hints SET status = 'stale' WHERE server_key = ? AND org_key = ?",
                (server_key, org_key),
            )
            auto_marked = True
    conn.commit()
    conn.close()
    return report_added, count, auto_marked


def create_custom_order(
    user_id: int,
    username: str,
    first_name: str,
    last_name: str,
    requested_server: str,
    requested_org: str,
    details: str,
) -> int:
    conn = get_user_connection()
    if is_stateless_test_username(username):
        conn.execute(
            """
            DELETE FROM custom_orders
            WHERE user_id = ?
              AND status IN ('completed', 'declined_by_admin', 'declined_by_user')
            """,
            (user_id,),
        )
    cur = conn.execute(
        """
        INSERT INTO custom_orders (
            user_id, username, first_name, last_name,
            requested_server, requested_org, details,
            status, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'pending_review', ?, ?)
        """,
        (
            user_id,
            username,
            first_name,
            last_name,
            requested_server,
            requested_org,
            details,
            _now(),
            _now(),
        ),
    )
    conn.commit()
    order_id = cur.lastrowid
    conn.close()
    return order_id


def get_custom_order(order_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        "SELECT * FROM custom_orders WHERE id = ?",
        (order_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def delete_custom_order(order_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        "DELETE FROM custom_orders WHERE id = ?",
        (order_id,),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def set_custom_order_admin_msg_id(order_id: int, message_id: int) -> None:
    conn = get_user_connection()
    conn.execute(
        "UPDATE custom_orders SET admin_msg_id = ?, updated_at = ? WHERE id = ?",
        (message_id, _now(), order_id),
    )
    conn.commit()
    conn.close()


def decline_custom_order(order_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET status = 'declined_by_admin', updated_at = ?
        WHERE id = ? AND status = 'pending_review'
        """,
        (_now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def set_custom_order_price(order_id: int, price: str) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET admin_price = ?, status = 'waiting_user_decision',
            price_sent_at = ?, updated_at = ?
        WHERE id = ? AND status = 'pending_review'
        """,
        (price, _now(), _now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def accept_custom_order_price(order_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET status = 'waiting_payment', user_decision_at = ?, updated_at = ?
        WHERE id = ? AND status = 'waiting_user_decision'
        """,
        (_now(), _now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def decline_custom_order_price(order_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET status = 'declined_by_user', user_decision_at = ?, updated_at = ?
        WHERE id = ? AND status = 'waiting_user_decision'
        """,
        (_now(), _now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def attach_custom_order_payment(order_id: int, file_id: str) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET payment_file_id = ?, status = 'payment_sent',
            payment_sent_at = ?, updated_at = ?
        WHERE id = ? AND status = 'waiting_payment'
        """,
        (file_id, _now(), _now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def set_custom_order_payment_admin_msg_id(order_id: int, message_id: int) -> None:
    conn = get_user_connection()
    conn.execute(
        """
        UPDATE custom_orders
        SET payment_admin_msg_id = ?, updated_at = ?
        WHERE id = ?
        """,
        (message_id, _now(), order_id),
    )
    conn.commit()
    conn.close()


def approve_custom_order_payment(order_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET status = 'in_progress', work_started_at = ?, updated_at = ?
        WHERE id = ? AND status = 'payment_sent'
        """,
        (_now(), _now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def reject_custom_order_payment(order_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET status = 'waiting_payment', updated_at = ?
        WHERE id = ? AND status = 'payment_sent'
        """,
        (_now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def get_waiting_payment_order_by_user(user_id: int) -> dict | None:
    cleanup_expired_custom_orders()
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT * FROM custom_orders
        WHERE user_id = ? AND status = 'waiting_payment'
        ORDER BY id DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def cleanup_expired_custom_orders() -> int:
    conn = get_user_connection()
    cur = conn.execute(
        """
        DELETE FROM custom_orders
        WHERE (
            status = 'waiting_user_decision'
            AND price_sent_at != ''
            AND price_sent_at <= datetime('now', '-24 hours')
        ) OR (
            status = 'waiting_payment'
            AND user_decision_at != ''
            AND user_decision_at <= datetime('now', '-24 hours')
        )
        """
    )
    conn.commit()
    deleted = cur.rowcount
    conn.close()
    return deleted


def list_admin_visible_custom_orders() -> list[dict]:
    cleanup_expired_custom_orders()
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT * FROM custom_orders
        WHERE status IN (
            'waiting_payment',
            'payment_sent',
            'in_progress',
            'delivered'
        )
        ORDER BY id DESC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def list_active_custom_orders() -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT * FROM custom_orders
        WHERE status IN (
            'pending_review',
            'waiting_user_decision',
            'waiting_payment',
            'payment_sent',
            'in_progress',
            'delivered'
        )
        ORDER BY id DESC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def mark_custom_order_delivered(order_id: int, file_id: str) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET status = 'delivered',
            delivery_file_id = ?,
            delivered_at = ?,
            updated_at = ?
        WHERE id = ? AND status = 'in_progress'
        """,
        (file_id, _now(), _now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def set_order_review_rating(order_id: int, rating: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET review_rating = ?, updated_at = ?
        WHERE id = ? AND status = 'delivered'
        """,
        (rating, _now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def complete_order_review(order_id: int, comment: str) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE custom_orders
        SET review_comment = ?, review_created_at = ?, status = 'completed', updated_at = ?
        WHERE id = ? AND status = 'delivered' AND review_rating > 0
        """,
        (comment, _now(), _now(), order_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def list_completed_reviews() -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT
            id,
            user_id,
            username,
            first_name,
            last_name,
            review_rating,
            review_comment,
            review_created_at,
            requested_server,
            requested_org
        FROM custom_orders
        WHERE status = 'completed' AND review_rating > 0

        UNION ALL

        SELECT
            id,
            user_id,
            username,
            first_name,
            last_name,
            review_rating,
            review_comment,
            review_created_at,
            'YELLOW' AS requested_server,
            'Готовые от меня' AS requested_org
        FROM private_requests
        WHERE status = 'approved' AND review_rating > 0

        ORDER BY review_created_at DESC, id DESC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def set_private_review_rating(request_id: int, rating: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE private_requests
        SET review_rating = ?
        WHERE id = ? AND status = 'approved'
        """,
        (rating, request_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def complete_private_review(request_id: int, comment: str) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE private_requests
        SET review_comment = ?, review_created_at = ?
        WHERE id = ? AND status = 'approved' AND review_rating > 0
        """,
        (comment, _now(), request_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def create_private_request(
    user_id: int,
    username: str,
    first_name: str,
    last_name: str,
    file_id: str,
) -> int:
    conn = get_user_connection()
    if is_stateless_test_username(username):
        conn.execute(
            """
            DELETE FROM private_requests
            WHERE user_id = ?
              AND status IN ('approved', 'denied')
            """,
            (user_id,),
        )
    cur = conn.execute(
        """
        INSERT INTO private_requests
        (user_id, username, first_name, last_name, file_id, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """,
        (user_id, username, first_name, last_name, file_id, _now()),
    )
    conn.commit()
    request_id = cur.lastrowid
    conn.close()
    return request_id


def get_pending_private_request_by_user(user_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT * FROM private_requests
        WHERE user_id = ? AND status = 'pending'
        ORDER BY id DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_last_approved_private_request(user_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT * FROM private_requests
        WHERE user_id = ? AND status = 'approved'
        ORDER BY id DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_last_private_request_by_user(user_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT * FROM private_requests
        WHERE user_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_private_request_by_id(request_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        "SELECT * FROM private_requests WHERE id = ?",
        (request_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def approve_private_request(request_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE private_requests
        SET status = 'approved', reviewed_at = ?
        WHERE id = ? AND status = 'pending'
        """,
        (_now(), request_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def get_private_install_generation() -> int:
    conn = get_user_connection()
    row = conn.execute(
        "SELECT current_generation FROM private_install_meta WHERE id = 1"
    ).fetchone()
    conn.close()
    return int(row["current_generation"] if row else 1)


def backup_user_database_for_private_migration() -> str:
    source_path = Path(USER_DB_PATH).resolve()
    backup_dir = source_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    destination_path = backup_dir / f"bot_users_before_private_migration_{timestamp}.db"

    source = get_user_connection()
    destination = sqlite3.connect(str(destination_path))
    try:
        source.backup(destination)
        destination.commit()
        integrity = destination.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"backup_integrity_check_failed: {integrity}")
    finally:
        destination.close()
        source.close()
    return str(destination_path)


def revoke_private_install_keys_for_migration(initiated_by: int = 0) -> dict:
    backup_path = backup_user_database_for_private_migration()
    conn = get_user_connection()
    now = _now()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT current_generation FROM private_install_meta WHERE id = 1"
        ).fetchone()
        from_generation = int(row["current_generation"] if row else 1)
        to_generation = from_generation + 1
        cur = conn.execute(
            """
            UPDATE private_install_codes
            SET status = 'revoked',
                revoked_at = ?,
                revocation_reason = 'secure_app_migration'
            WHERE generation <= ? AND status != 'revoked'
            """,
            (now, from_generation),
        )
        revoked_count = cur.rowcount
        conn.execute(
            """
            UPDATE private_install_meta
            SET current_generation = ?, last_migration_at = ?, last_backup_path = ?
            WHERE id = 1
            """,
            (to_generation, now, backup_path),
        )
        conn.execute(
            """
            INSERT INTO private_install_migrations (
                from_generation, to_generation, revoked_count,
                backup_path, initiated_by, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                from_generation,
                to_generation,
                revoked_count,
                backup_path,
                initiated_by,
                now,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {
        "from_generation": from_generation,
        "to_generation": to_generation,
        "revoked_count": revoked_count,
        "backup_path": backup_path,
        "created_at": now,
    }


def get_private_install_migration_status() -> dict:
    conn = get_user_connection()
    meta = conn.execute(
        "SELECT * FROM private_install_meta WHERE id = 1"
    ).fetchone()
    generation = int(meta["current_generation"] if meta else 1)
    current_keys = conn.execute(
        "SELECT COUNT(*) FROM private_install_codes WHERE generation = ?",
        (generation,),
    ).fetchone()[0]
    activated_keys = conn.execute(
        """
        SELECT COUNT(DISTINCT c.id)
        FROM private_install_codes c
        JOIN private_install_devices d ON d.code = c.code
        WHERE c.generation = ? AND c.status != 'revoked'
        """,
        (generation,),
    ).fetchone()[0]
    revoked_keys = conn.execute(
        "SELECT COUNT(*) FROM private_install_codes WHERE status = 'revoked'"
    ).fetchone()[0]
    conn.close()
    return {
        "current_generation": generation,
        "current_keys": int(current_keys),
        "activated_keys": int(activated_keys),
        "revoked_keys": int(revoked_keys),
        "last_migration_at": (meta["last_migration_at"] if meta else "") or "",
        "last_backup_path": (meta["last_backup_path"] if meta else "") or "",
        "migration_ready": generation > 1,
    }


def normalize_telegram_username(username: str | None) -> str:
    return (username or "").strip().lstrip("@").lower()


def create_private_install_code(
    request_id: int,
    user_id: int,
    code: str,
    assigned_username: str = "",
) -> bool:
    normalized_username = normalize_telegram_username(assigned_username)
    display_username = normalized_username
    conn = get_user_connection()
    cur = conn.execute(
        """
        INSERT INTO private_install_codes (
            request_id, user_id, code, status, created_at,
            assigned_username, assigned_username_normalized, generation
        )
        VALUES (
            ?, ?, ?, 'active', ?, ?, ?,
            (SELECT current_generation FROM private_install_meta WHERE id = 1)
        )
        ON CONFLICT(code) DO NOTHING
        """,
        (
            request_id,
            user_id,
            code,
            _now(),
            display_username,
            normalized_username,
        ),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def create_manual_private_install_code(username: str, code: str) -> bool:
    normalized_username = normalize_telegram_username(username)
    if not normalized_username:
        return False
    known_user = find_user_by_username(normalized_username)
    user_id = int(known_user["user_id"]) if known_user else 0
    return create_private_install_code(
        request_id=0,
        user_id=user_id,
        code=code,
        assigned_username=normalized_username,
    )


def get_current_private_install_code_for_user(user_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT c.*
        FROM private_install_codes c
        JOIN private_install_meta m ON m.id = 1
        WHERE c.user_id = ?
          AND c.generation = m.current_generation
          AND c.status != 'revoked'
        ORDER BY c.id DESC
        LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_latest_approved_private_request(user_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT *
        FROM private_requests
        WHERE user_id = ? AND status = 'approved'
        ORDER BY id DESC
        LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_private_install_delivery_status(user_id: int) -> dict | None:
    current = get_current_private_install_code_for_user(user_id)
    if not current:
        return None
    conn = get_user_connection()
    device_count = conn.execute(
        "SELECT COUNT(*) FROM private_install_devices WHERE code = ?",
        (current["code"],),
    ).fetchone()[0]
    conn.close()
    return {**current, "device_count": int(device_count)}


def get_private_install_code(code: str) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT *
        FROM private_install_codes
        WHERE code = ?
        """,
        (code.strip(),),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_private_install_access_status(
    code: str,
    device_fingerprint: str = "",
    require_activated_device: bool = False,
    telegram_username: str = "",
) -> dict:
    normalized_code = code.strip()
    normalized_fingerprint = device_fingerprint.strip()
    normalized_username = normalize_telegram_username(telegram_username)
    conn = get_user_connection()
    code_row = conn.execute(
        "SELECT * FROM private_install_codes WHERE code = ?",
        (normalized_code,),
    ).fetchone()
    if not code_row:
        conn.close()
        return {
            "allowed": False,
            "status": "not_found",
            "reason": "code_not_found",
            "block_reason": "",
            "device_activated": False,
        }

    code_data = dict(code_row)
    generation_row = conn.execute(
        "SELECT current_generation FROM private_install_meta WHERE id = 1"
    ).fetchone()
    current_generation = int(generation_row["current_generation"] if generation_row else 1)
    now = _now()
    if (
        code_data.get("status") == "revoked"
        or int(code_data.get("generation") or 1) != current_generation
    ):
        effective_status = "revoked"
    elif code_data.get("status") == "blocked":
        effective_status = "blocked"
    elif code_data.get("expires_at") and code_data["expires_at"] <= now:
        effective_status = "expired"
    else:
        effective_status = code_data.get("status") or "active"

    assigned_username = normalize_telegram_username(
        code_data.get("assigned_username_normalized")
        or code_data.get("assigned_username")
        or ""
    )
    matching_device = None
    other_device = None
    if normalized_fingerprint:
        matching_device = conn.execute(
            """
            SELECT * FROM private_install_devices
            WHERE code = ? AND device_fingerprint = ?
            LIMIT 1
            """,
            (normalized_code, normalized_fingerprint),
        ).fetchone()
        other_device = conn.execute(
            """
            SELECT 1 FROM private_install_devices
            WHERE code = ? AND device_fingerprint != ?
            LIMIT 1
            """,
            (normalized_code, normalized_fingerprint),
        ).fetchone()
    conn.close()

    reason = "ok"
    allowed = True
    if effective_status == "revoked":
        allowed = False
        reason = "key_revoked"
    elif effective_status == "blocked":
        allowed = False
        reason = "key_blocked"
    elif effective_status == "expired":
        allowed = False
        reason = "key_expired"
    elif assigned_username and not normalized_username:
        allowed = False
        reason = "telegram_username_required"
    elif assigned_username and normalized_username != assigned_username:
        allowed = False
        reason = "telegram_username_mismatch"
    elif other_device and not matching_device:
        allowed = False
        reason = "already_used_on_other_device"
    elif require_activated_device and not matching_device:
        allowed = False
        reason = "device_not_activated"

    return {
        "allowed": allowed,
        "status": effective_status,
        "reason": reason,
        "block_reason": code_data.get("block_reason") or "",
        "expires_at": code_data.get("expires_at") or "",
        "revocation_reason": code_data.get("revocation_reason") or "",
        "generation": int(code_data.get("generation") or 1),
        "current_generation": current_generation,
        "device_activated": matching_device is not None,
        "user_id": code_data.get("user_id"),
        "assigned_username": code_data.get("assigned_username") or "",
    }


def block_private_install_code(code: str, reason: str = "") -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE private_install_codes
        SET status = 'blocked', block_reason = ?, blocked_at = ?
        WHERE code = ?
          AND status != 'revoked'
          AND generation = (
              SELECT current_generation FROM private_install_meta WHERE id = 1
          )
        """,
        (reason.strip(), _now(), code.strip()),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def unblock_private_install_code(code: str) -> bool:
    conn = get_user_connection()
    device_exists = conn.execute(
        "SELECT 1 FROM private_install_devices WHERE code = ? LIMIT 1",
        (code.strip(),),
    ).fetchone()
    restored_status = "used" if device_exists else "active"
    cur = conn.execute(
        """
        UPDATE private_install_codes
        SET status = ?, block_reason = '', blocked_at = ''
        WHERE code = ? AND status = 'blocked'
          AND generation = (
              SELECT current_generation FROM private_install_meta WHERE id = 1
          )
        """,
        (restored_status, code.strip()),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def touch_private_install_device(code: str, device_fingerprint: str) -> None:
    conn = get_user_connection()
    conn.execute(
        """
        UPDATE private_install_devices
        SET last_used_at = ?, use_count = use_count + 1
        WHERE code = ? AND device_fingerprint = ?
        """,
        (_now(), code.strip(), device_fingerprint.strip()),
    )
    conn.commit()
    conn.close()


def mark_private_install_code_used(code: str) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE private_install_codes
        SET status = 'used', used_at = ?
        WHERE code = ? AND status = 'active'
        """,
        (_now(), code.strip()),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def register_private_install_device(
    code: str,
    device_fingerprint: str,
    computer_name: str = "",
    os_user: str = "",
    platform: str = "",
    install_path: str = "",
    telegram_username: str = "",
) -> tuple[bool, str]:
    normalized_code = code.strip()
    access = get_private_install_access_status(
        normalized_code,
        device_fingerprint,
        require_activated_device=False,
        telegram_username=telegram_username,
    )
    if not access["allowed"]:
        return False, access["reason"]

    conn = get_user_connection()
    code_row = conn.execute(
        """
        SELECT code, user_id, status
        FROM private_install_codes
        WHERE code = ?
        """,
        (normalized_code,),
    ).fetchone()
    if not code_row:
        conn.close()
        return False, "code_not_found"

    now = _now()
    conn.execute(
        """
        INSERT INTO private_install_devices (
            code, user_id, device_fingerprint, computer_name, os_user,
            platform, install_path, first_used_at, last_used_at, use_count
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        ON CONFLICT(code, device_fingerprint) DO UPDATE SET
            computer_name = excluded.computer_name,
            os_user = excluded.os_user,
            platform = excluded.platform,
            install_path = excluded.install_path,
            last_used_at = excluded.last_used_at,
            use_count = private_install_devices.use_count + 1
        """,
        (
            normalized_code,
            code_row["user_id"],
            device_fingerprint,
            computer_name,
            os_user,
            platform,
            install_path,
            now,
            now,
        ),
    )
    conn.execute(
        """
        UPDATE private_install_codes
        SET status = 'used', used_at = COALESCE(NULLIF(used_at, ''), ?)
        WHERE code = ?
        """,
        (now, normalized_code),
    )
    conn.commit()
    conn.close()
    return True, "ok"


def list_private_install_codes() -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT
            c.id,
            c.request_id,
            c.user_id,
            c.code,
            c.status AS stored_status,
            CASE
                WHEN c.status = 'blocked' THEN 'blocked'
                WHEN c.expires_at != '' AND c.expires_at <= datetime('now') THEN 'expired'
                ELSE c.status
            END AS status,
            c.created_at,
            c.used_at,
            c.block_reason,
            c.blocked_at,
            c.expires_at,
            c.generation,
            c.revoked_at,
            c.revocation_reason,
            COALESCE(NULLIF(r.username, ''), c.assigned_username) AS username,
            c.assigned_username,
            r.first_name,
            r.last_name,
            COUNT(d.id) AS device_count,
            MAX(d.last_used_at) AS last_device_used_at,
            GROUP_CONCAT(DISTINCT d.computer_name) AS device_names
        FROM private_install_codes c
        LEFT JOIN private_requests r
            ON r.id = c.request_id
        LEFT JOIN private_install_devices d
            ON d.code = c.code
        WHERE c.generation = (
            SELECT current_generation FROM private_install_meta WHERE id = 1
        )
        GROUP BY c.id
        ORDER BY c.id DESC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def list_private_install_devices() -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT
            d.*,
            COALESCE(NULLIF(r.username, ''), c.assigned_username) AS username,
            c.assigned_username,
            r.first_name,
            r.last_name
        FROM private_install_devices d
        LEFT JOIN private_install_codes c
            ON c.code = d.code
        LEFT JOIN private_requests r
            ON r.id = c.request_id
        WHERE c.generation = (
            SELECT current_generation FROM private_install_meta WHERE id = 1
        )
        ORDER BY d.last_used_at DESC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def deny_private_request(request_id: int, reason: str = "") -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE private_requests
        SET status = 'denied', deny_reason = ?, reviewed_at = ?
        WHERE id = ? AND status = 'pending'
        """,
        (reason, _now(), request_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def set_private_request_admin_msg_id(request_id: int, message_id: int) -> None:
    conn = get_user_connection()
    conn.execute(
        "UPDATE private_requests SET admin_msg_id = ? WHERE id = ?",
        (message_id, request_id),
    )
    conn.commit()
    conn.close()


def get_all_pending_private_requests() -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT * FROM private_requests
        WHERE status = 'pending'
        ORDER BY id ASC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_private_stats() -> dict:
    conn = get_user_connection()
    total = conn.execute("SELECT COUNT(*) FROM private_requests").fetchone()[0]
    pending = conn.execute(
        "SELECT COUNT(*) FROM private_requests WHERE status = 'pending'"
    ).fetchone()[0]
    approved = conn.execute(
        "SELECT COUNT(*) FROM private_requests WHERE status = 'approved'"
    ).fetchone()[0]
    denied = conn.execute(
        "SELECT COUNT(*) FROM private_requests WHERE status = 'denied'"
    ).fetchone()[0]
    conn.close()
    return {
        "total": total,
        "pending": pending,
        "approved": approved,
        "denied": denied,
    }


def create_ai_access_request(
    user_id: int,
    username: str,
    first_name: str,
    last_name: str,
    file_id: str,
) -> int:
    conn = get_user_connection()
    cur = conn.execute(
        """
        INSERT INTO ai_access_requests
        (user_id, username, first_name, last_name, file_id, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """,
        (user_id, username, first_name, last_name, file_id, _now()),
    )
    conn.commit()
    request_id = cur.lastrowid
    conn.close()
    return request_id


def get_pending_ai_request_by_user(user_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT * FROM ai_access_requests
        WHERE user_id = ? AND status = 'pending'
        ORDER BY id DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_last_ai_request_by_user(user_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        """
        SELECT * FROM ai_access_requests
        WHERE user_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_ai_request_by_id(request_id: int) -> dict | None:
    conn = get_user_connection()
    row = conn.execute(
        "SELECT * FROM ai_access_requests WHERE id = ?",
        (request_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def set_ai_request_admin_msg_id(request_id: int, message_id: int) -> None:
    conn = get_user_connection()
    conn.execute(
        "UPDATE ai_access_requests SET admin_msg_id = ? WHERE id = ?",
        (message_id, request_id),
    )
    conn.commit()
    conn.close()


def approve_ai_request(request_id: int) -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE ai_access_requests
        SET status = 'approved', reviewed_at = ?
        WHERE id = ? AND status = 'pending'
        """,
        (_now(), request_id),
    )
    if cur.rowcount > 0:
        user_row = conn.execute(
            "SELECT user_id FROM ai_access_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        if user_row:
            conn.execute(
                """
                INSERT INTO ai_access_users (user_id, granted_at)
                VALUES (?, ?)
                ON CONFLICT(user_id) DO UPDATE SET granted_at = excluded.granted_at
                """,
                (user_row["user_id"], _now()),
            )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def deny_ai_request(request_id: int, reason: str = "") -> bool:
    conn = get_user_connection()
    cur = conn.execute(
        """
        UPDATE ai_access_requests
        SET status = 'denied', deny_reason = ?, reviewed_at = ?
        WHERE id = ? AND status = 'pending'
        """,
        (reason, _now(), request_id),
    )
    conn.commit()
    changed = cur.rowcount > 0
    conn.close()
    return changed


def has_ai_access(user_id: int) -> bool:
    conn = get_user_connection()
    row = conn.execute(
        "SELECT 1 FROM ai_access_users WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    conn.close()
    return row is not None


def list_pending_ai_requests() -> list[dict]:
    conn = get_user_connection()
    rows = conn.execute(
        """
        SELECT * FROM ai_access_requests
        WHERE status = 'pending'
        ORDER BY id ASC
        """
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_ai_access_stats() -> dict:
    conn = get_user_connection()
    total = conn.execute("SELECT COUNT(*) FROM ai_access_requests").fetchone()[0]
    pending = conn.execute(
        "SELECT COUNT(*) FROM ai_access_requests WHERE status = 'pending'"
    ).fetchone()[0]
    approved = conn.execute(
        "SELECT COUNT(*) FROM ai_access_requests WHERE status = 'approved'"
    ).fetchone()[0]
    denied = conn.execute(
        "SELECT COUNT(*) FROM ai_access_requests WHERE status = 'denied'"
    ).fetchone()[0]
    granted = conn.execute("SELECT COUNT(*) FROM ai_access_users").fetchone()[0]
    conn.close()
    return {
        "total": total,
        "pending": pending,
        "approved": approved,
        "denied": denied,
        "granted": granted,
    }
