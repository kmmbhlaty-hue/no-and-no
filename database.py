import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

import aiosqlite


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_message_fingerprint(msg: dict[str, Any]) -> str:
    raw = f"{msg.get('received_at', '')}|{msg.get('number', '')}|{msg.get('source', '')}|{msg.get('message', '')}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


class Database:
    def __init__(self, db_path: str, default_price: float = 1.0):
        self.db_path = db_path
        self.default_price = default_price
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._create_tables()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    async def _create_tables(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                balance REAL NOT NULL DEFAULT 0.0,
                is_banned INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS numbers_cache (
                number TEXT PRIMARY KEY,
                range_name TEXT NOT NULL,
                rate REAL NOT NULL DEFAULT 0.0,
                currency TEXT NOT NULL DEFAULT 'USD',
                assigned_at TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                number TEXT NOT NULL,
                range_name TEXT NOT NULL,
                price REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                otp_code TEXT,
                full_message TEXT,
                source TEXT,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                completed_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
            CREATE INDEX IF NOT EXISTS idx_orders_number ON orders(number, status);

            CREATE TABLE IF NOT EXISTS seen_messages (
                fingerprint TEXT PRIMARY KEY,
                seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        await self.conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES ('default_price', ?)",
            (str(self.default_price),),
        )
        await self.conn.commit()

    # ---------- Settings ----------
    async def get_number_price(self) -> float:
        async with self.conn.execute("SELECT value FROM settings WHERE key = 'default_price'") as cur:
            row = await cur.fetchone()
            return float(row["value"]) if row else self.default_price

    async def set_number_price(self, price: float) -> None:
        await self.conn.execute(
            "INSERT INTO settings(key, value) VALUES ('default_price', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(price),),
        )
        await self.conn.commit()

    # ---------- Users ----------
    async def upsert_user(self, user_id: int, username: str | None, full_name: str) -> dict[str, Any]:
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO users (user_id, username, full_name, balance, is_banned, created_at)
            VALUES (?, ?, ?, 0.0, 0, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name
            """,
            (user_id, username or "", full_name, now),
        )
        await self.conn.commit()
        return await self.get_user(user_id)  # type: ignore[return-value]

    async def get_user(self, user_id: int) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def add_balance(self, user_id: int, amount: float) -> float:
        await self.conn.execute(
            "UPDATE users SET balance = MAX(0.0, balance + ?) WHERE user_id = ?",
            (amount, user_id),
        )
        await self.conn.commit()
        user = await self.get_user(user_id)
        return float(user["balance"]) if user else 0.0

    async def set_banned(self, user_id: int, banned: bool) -> bool:
        cur = await self.conn.execute(
            "UPDATE users SET is_banned = ? WHERE user_id = ?",
            (1 if banned else 0, user_id),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def get_all_user_ids(self) -> list[int]:
        async with self.conn.execute("SELECT user_id FROM users WHERE is_banned = 0") as cur:
            rows = await cur.fetchall()
            return [int(r["user_id"]) for r in rows]

    async def get_bot_stats(self) -> dict[str, int]:
        stats: dict[str, int] = {}
        queries = {
            "users": "SELECT COUNT(*) AS c FROM users",
            "numbers": "SELECT COUNT(*) AS c FROM numbers_cache",
            "active_orders": "SELECT COUNT(*) AS c FROM orders WHERE status = 'active'",
            "completed_orders": "SELECT COUNT(*) AS c FROM orders WHERE status = 'completed'",
        }
        for key, sql in queries.items():
            async with self.conn.execute(sql) as cur:
                row = await cur.fetchone()
                stats[key] = int(row["c"]) if row else 0
        return stats

    # ---------- Numbers Cache ----------
    async def replace_numbers_cache(self, items: list[dict[str, Any]]) -> int:
        now = utc_now_iso()
        await self.conn.execute("DELETE FROM numbers_cache")
        rows = [
            (
                str(item.get("number", "")).strip(),
                str(item.get("range_name", "UNKNOWN")).strip(),
                float(item.get("rate") or 0.0),
                str(item.get("currency") or "USD"),
                item.get("assigned_at"),
                now,
            )
            for item in items
            if item.get("number")
        ]
        await self.conn.executemany(
            """
            INSERT OR REPLACE INTO numbers_cache
                (number, range_name, rate, currency, assigned_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        await self.conn.commit()
        return len(rows)

    async def get_available_ranges(self) -> list[dict[str, Any]]:
        sql = """
            SELECT n.range_name, COUNT(*) AS available_count
            FROM numbers_cache n
            LEFT JOIN orders o
                ON o.number = n.number AND o.status = 'active'
            WHERE o.id IS NULL
            GROUP BY n.range_name
            ORDER BY available_count DESC, n.range_name ASC
        """
        async with self.conn.execute(sql) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def pick_free_number(self, range_name: str) -> dict[str, Any] | None:
        sql = """
            SELECT n.*
            FROM numbers_cache n
            LEFT JOIN orders o
                ON o.number = n.number AND o.status = 'active'
            WHERE n.range_name = ? AND o.id IS NULL
            ORDER BY RANDOM()
            LIMIT 1
        """
        async with self.conn.execute(sql, (range_name,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    # ---------- Orders ----------
    async def create_order(
        self,
        user_id: int,
        number: str,
        range_name: str,
        price: float,
        timeout_minutes: int,
    ) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        expires_dt = now_dt + timedelta(minutes=timeout_minutes)
        cur = await self.conn.execute(
            """
            INSERT INTO orders (user_id, number, range_name, price, status, created_at, expires_at)
            VALUES (?, ?, ?, ?, 'active', ?, ?)
            """,
            (user_id, number, range_name, price, now_dt.isoformat(), expires_dt.isoformat()),
        )
        await self.conn.commit()
        return await self.get_order(cur.lastrowid)  # type: ignore[arg-type, return-value]

    async def get_order(self, order_id: int) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_user_orders(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_active_orders(self) -> list[dict[str, Any]]:
        async with self.conn.execute("SELECT * FROM orders WHERE status = 'active'") as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def cancel_order(self, order_id: int, user_id: int) -> bool:
        cur = await self.conn.execute(
            "UPDATE orders SET status = 'cancelled', completed_at = ? "
            "WHERE id = ? AND user_id = ? AND status = 'active'",
            (utc_now_iso(), order_id, user_id),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def complete_order_and_charge(
        self,
        order_id: int,
        otp_code: str | None,
        full_message: str,
        source: str,
    ) -> dict[str, Any] | None:
        order = await self.get_order(order_id)
        if not order or order["status"] != "active":
            return None

        now = utc_now_iso()
        await self.conn.execute(
            """
            UPDATE orders
            SET status = 'completed',
                otp_code = ?,
                full_message = ?,
                source = ?,
                completed_at = ?
            WHERE id = ? AND status = 'active'
            """,
            (otp_code, full_message, source, now, order_id),
        )
        await self.conn.execute(
            "UPDATE users SET balance = MAX(0.0, balance - ?) WHERE user_id = ?",
            (float(order["price"]), int(order["user_id"])),
        )
        await self.conn.commit()
        return await self.get_order(order_id)

    async def expire_stale_orders(self) -> list[dict[str, Any]]:
        now = utc_now_iso()
        async with self.conn.execute(
            "SELECT * FROM orders WHERE status = 'active' AND expires_at <= ?",
            (now,),
        ) as cur:
            expired = [dict(r) for r in await cur.fetchall()]

        if expired:
            await self.conn.execute(
                "UPDATE orders SET status = 'expired', completed_at = ? "
                "WHERE status = 'active' AND expires_at <= ?",
                (now, now),
            )
            await self.conn.commit()
        return expired

    # ---------- Seen Messages ----------
    async def is_message_seen(self, fingerprint: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM seen_messages WHERE fingerprint = ?", (fingerprint,)
        ) as cur:
            return (await cur.fetchone()) is not None

    async def mark_message_seen(self, fingerprint: str) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO seen_messages (fingerprint, seen_at) VALUES (?, ?)",
            (fingerprint, utc_now_iso()),
        )
        await self.conn.commit()

    async def cleanup_seen_messages(self, days: int = 5) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        await self.conn.execute("DELETE FROM seen_messages WHERE seen_at < ?", (cutoff,))
        await self.conn.commit()
