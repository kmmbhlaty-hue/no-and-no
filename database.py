import hashlib
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Any

import aiosqlite


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_message_fingerprint(msg: dict[str, Any]) -> str:
    raw = f"{msg.get('received_at', '')}|{msg.get('number', '')}|{msg.get('source', '')}|{msg.get('message', '')}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def get_vip_tier(completed_orders: int) -> tuple[str, float, int | None]:
    """Return (tier_name, cashback_rate, next_tier_threshold)."""
    if completed_orders >= 30:
        return "💎 VIP", 0.12, None
    if completed_orders >= 15:
        return "🥇 ذهبي", 0.07, 30
    if completed_orders >= 5:
        return "🥈 فضي", 0.03, 15
    return "🥉 برونزي", 0.0, 5


ACHIEVEMENTS: list[tuple[str, int, float, int, str]] = [
    ("first_order", 1, 0.15, 0, "🎯 أول طلب ناجح"),
    ("five_orders", 5, 0.50, 1, "🔥 محترف مبتدئ (5 طلبات)"),
    ("fifteen_orders", 15, 1.50, 2, "🚀 خبير الأرقام (15 طلباً)"),
    ("thirty_orders", 30, 3.00, 3, "👑 أسطورة البوت (30 طلباً)"),
]


class Database:
    def __init__(
        self,
        db_path: str,
        default_price: float = 1.0,
        default_referral_reward: float = 0.25,
        default_daily_bonus: float = 0.10,
        default_required_channels: str = "@hhhhhhhhhhhhhxd",
        default_activations_channel: str = "@hhhhhhhhhhhhhxd",
        default_support_username: str = "",
    ):
        self.db_path = db_path
        self.default_price = default_price
        self.default_referral_reward = default_referral_reward
        self.default_daily_bonus = default_daily_bonus
        self.default_required_channels = default_required_channels
        self.default_activations_channel = default_activations_channel
        self.default_support_username = default_support_username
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

    async def _ensure_column(self, table: str, column: str, definition: str) -> None:
        async with self.conn.execute(f"PRAGMA table_info({table})") as cur:
            cols = {row["name"] for row in await cur.fetchall()}
        if column not in cols:
            await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    async def _create_tables(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                balance REAL NOT NULL DEFAULT 0.0,
                is_banned INTEGER NOT NULL DEFAULT 0,
                referred_by INTEGER,
                referrals_count INTEGER NOT NULL DEFAULT 0,
                completed_count INTEGER NOT NULL DEFAULT 0,
                tickets INTEGER NOT NULL DEFAULT 1,
                favorite_range TEXT,
                last_daily_bonus TEXT,
                daily_streak INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS numbers_cache (
                number TEXT PRIMARY KEY,
                range_name TEXT NOT NULL,
                rate REAL NOT NULL DEFAULT 0.0,
                currency TEXT NOT NULL DEFAULT 'USD',
                assigned_at TEXT,
                fail_streak INTEGER NOT NULL DEFAULT 0,
                cooldown_until TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                number TEXT NOT NULL,
                range_name TEXT NOT NULL,
                service TEXT NOT NULL DEFAULT 'عام',
                price REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                otp_code TEXT,
                full_message TEXT,
                source TEXT,
                chat_id INTEGER,
                message_id INTEGER,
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

            CREATE TABLE IF NOT EXISTS range_prices (
                range_name TEXT PRIMARY KEY,
                price REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS vouchers (
                code TEXT PRIMARY KEY,
                amount REAL NOT NULL,
                max_uses INTEGER NOT NULL DEFAULT 1,
                used_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS voucher_redemptions (
                code TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                redeemed_at TEXT NOT NULL,
                PRIMARY KEY (code, user_id)
            );

            CREATE TABLE IF NOT EXISTS stock_alerts (
                user_id INTEGER NOT NULL,
                range_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, range_name)
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                tx_type TEXT NOT NULL,
                amount REAL NOT NULL,
                description TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_tx_user ON transactions(user_id, id DESC);

            CREATE TABLE IF NOT EXISTS user_achievements (
                user_id INTEGER NOT NULL,
                ach_key TEXT NOT NULL,
                unlocked_at TEXT NOT NULL,
                PRIMARY KEY (user_id, ach_key)
            );

            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                added_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS withdrawals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                method TEXT NOT NULL,
                wallet TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                processed_at TEXT
            );
            """
        )
        # Safe migrations for existing DBs
        await self._ensure_column("users", "referred_by", "INTEGER")
        await self._ensure_column("users", "referrals_count", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "completed_count", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "tickets", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("users", "favorite_range", "TEXT")
        await self._ensure_column("users", "last_daily_bonus", "TEXT")
        await self._ensure_column("users", "daily_streak", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "lang", "TEXT NOT NULL DEFAULT 'ar'")

        await self._ensure_column("numbers_cache", "fail_streak", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("numbers_cache", "cooldown_until", "TEXT")
        await self._ensure_column("numbers_cache", "is_custom", "INTEGER NOT NULL DEFAULT 0")

        await self._ensure_column("orders", "service", "TEXT NOT NULL DEFAULT 'عام'")
        await self._ensure_column("orders", "chat_id", "INTEGER")
        await self._ensure_column("orders", "message_id", "INTEGER")

        defaults = {
            "default_price": str(self.default_price),
            "referral_reward": str(self.default_referral_reward),
            "daily_bonus": str(self.default_daily_bonus),
            "required_channels": self.default_required_channels,
            "activations_channel": self.default_activations_channel,
            "publish_activations": "1",
            "admin_log_channel": "",
            "support_username": self.default_support_username,
            "maintenance_mode": "0",
        }
        for k, v in defaults.items():
            await self.conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v)
            )
        await self.conn.commit()

    # ---------- Transactions ----------
    async def log_tx(self, user_id: int, tx_type: str, amount: float, description: str) -> None:
        await self.conn.execute(
            "INSERT INTO transactions (user_id, tx_type, amount, description, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, tx_type, amount, description, utc_now_iso()),
        )

    async def get_user_transactions(self, user_id: int, limit: int = 15) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT * FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # ---------- Settings & Custom Range Pricing ----------
    async def get_setting(self, key: str, default: str = "") -> str:
        async with self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
            return str(row["value"]) if row else default

    async def set_setting(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self.conn.commit()

    async def is_maintenance(self) -> bool:
        return (await self.get_setting("maintenance_mode", "0")) == "1"

    async def get_number_price(self) -> float:
        return float(await self.get_setting("default_price", str(self.default_price)))

    async def set_number_price(self, price: float) -> None:
        await self.set_setting("default_price", str(price))

    async def get_range_price(self, range_name: str) -> float:
        async with self.conn.execute(
            "SELECT price FROM range_prices WHERE range_name = ?", (range_name,)
        ) as cur:
            row = await cur.fetchone()
        if row:
            return float(row["price"])
        return await self.get_number_price()

    async def set_range_price(self, range_name: str, price: float | None) -> None:
        if price is None:
            await self.conn.execute("DELETE FROM range_prices WHERE range_name = ?", (range_name,))
        else:
            await self.conn.execute(
                "INSERT INTO range_prices(range_name, price) VALUES (?, ?) "
                "ON CONFLICT(range_name) DO UPDATE SET price = excluded.price",
                (range_name, price),
            )
        await self.conn.commit()

    async def get_all_custom_prices(self) -> dict[str, float]:
        async with self.conn.execute("SELECT range_name, price FROM range_prices") as cur:
            return {str(r["range_name"]): float(r["price"]) for r in await cur.fetchall()}

    async def get_referral_reward(self) -> float:
        return float(await self.get_setting("referral_reward", str(self.default_referral_reward)))

    async def get_daily_bonus(self) -> float:
        return float(await self.get_setting("daily_bonus", str(self.default_daily_bonus)))

    async def get_required_channels(self) -> list[str]:
        raw = await self.get_setting("required_channels", "")
        return [c.strip() for c in raw.split(",") if c.strip()]

    async def get_support_username(self) -> str:
        return (await self.get_setting("support_username", "")).strip()

    async def get_activations_channel(self) -> str:
        return (await self.get_setting("activations_channel", self.default_activations_channel)).strip()

    async def is_publish_activations(self) -> bool:
        return (await self.get_setting("publish_activations", "1")) == "1"

    async def get_admin_log_channel(self) -> str:
        return (await self.get_setting("admin_log_channel", "")).strip()

    # ---------- Dynamic Admins & User Language ----------
    async def is_admin(self, user_id: int | None, base_admins: tuple[int, ...]) -> bool:
        if not user_id:
            return False
        if user_id in base_admins:
            return True
        async with self.conn.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,)) as cur:
            return (await cur.fetchone()) is not None

    async def add_admin(self, user_id: int) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO admins (user_id, added_at) VALUES (?, ?)",
            (user_id, utc_now_iso()),
        )
        await self.conn.commit()

    async def remove_admin(self, user_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
        await self.conn.commit()
        return cur.rowcount > 0

    async def get_admins(self) -> list[int]:
        async with self.conn.execute("SELECT user_id FROM admins") as cur:
            return [int(r["user_id"]) for r in await cur.fetchall()]

    async def set_user_lang(self, user_id: int, lang: str) -> None:
        await self.conn.execute("UPDATE users SET lang = ? WHERE user_id = ?", (lang, user_id))
        await self.conn.commit()

    async def get_user_lang(self, user_id: int) -> str:
        async with self.conn.execute("SELECT lang FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            return str(row["lang"]) if row and row["lang"] else "ar"

    # ---------- Users, VIP, Tickets & Favorites ----------
    async def upsert_user(
        self,
        user_id: int,
        username: str | None,
        full_name: str,
    ) -> tuple[dict[str, Any], bool]:
        existing = await self.get_user(user_id)
        now = utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO users (user_id, username, full_name, balance, is_banned, tickets, created_at)
            VALUES (?, ?, ?, 0.0, 0, 1, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name
            """,
            (user_id, username or "", full_name, now),
        )
        await self.conn.commit()
        user = await self.get_user(user_id)
        return user, existing is None  # type: ignore[return-value]

    async def get_user(self, user_id: int) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def apply_referral(self, user_id: int, referrer_id: int, reward: float) -> bool:
        if user_id == referrer_id:
            return False
        user = await self.get_user(user_id)
        referrer = await self.get_user(referrer_id)
        if not user or not referrer or user.get("referred_by") is not None:
            return False

        await self.conn.execute(
            "UPDATE users SET referred_by = ? WHERE user_id = ? AND referred_by IS NULL",
            (referrer_id, user_id),
        )
        await self.conn.execute(
            "UPDATE users SET balance = balance + ?, referrals_count = referrals_count + 1, tickets = tickets + 1 "
            "WHERE user_id = ?",
            (reward, referrer_id),
        )
        await self.log_tx(referrer_id, "referral", reward, f"مكافأة إحالة المستخدم {user_id}")
        await self.conn.commit()
        return True

    async def claim_daily_bonus(self, user_id: int, base_amount: float) -> tuple[bool, int, int, float, int]:
        """Claim daily bonus with streak multiplier. Returns (ok, remaining_sec, new_streak, reward, bonus_tickets)."""
        user = await self.get_user(user_id)
        if not user:
            return False, 0, 0, 0.0, 0

        now_dt = datetime.now(timezone.utc)
        last_raw = user.get("last_daily_bonus")
        old_streak = int(user.get("daily_streak") or 0)
        if last_raw:
            last_dt = datetime.fromisoformat(last_raw)
            next_dt = last_dt + timedelta(hours=24)
            if now_dt < next_dt:
                return False, int((next_dt - now_dt).total_seconds()), old_streak, 0.0, 0
            # Reset streak if missed more than 48h
            if now_dt > last_dt + timedelta(hours=48):
                old_streak = 0

        new_streak = 1 if old_streak >= 7 else old_streak + 1
        multiplier = 1.0 + (new_streak - 1) * 0.25  # Day 1: 1.0x ... Day 7: 2.5x
        reward = round(base_amount * multiplier, 2)
        bonus_tickets = 1 if new_streak == 7 else 0

        await self.conn.execute(
            "UPDATE users SET balance = balance + ?, tickets = tickets + ?, last_daily_bonus = ?, daily_streak = ? "
            "WHERE user_id = ?",
            (reward, bonus_tickets, now_dt.isoformat(), new_streak, user_id),
        )
        await self.log_tx(user_id, "daily_bonus", reward, f"الهدية اليومية (سلسلة يوم {new_streak})")
        await self.conn.commit()
        return True, 0, new_streak, reward, bonus_tickets

    async def get_user_detailed_stats(self, user_id: int) -> dict[str, Any]:
        async with self.conn.execute(
            """
            SELECT
                COUNT(*) AS total_orders,
                COALESCE(SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END), 0) AS completed_orders,
                COALESCE(SUM(CASE WHEN status = 'completed' THEN price ELSE 0 END), 0.0) AS total_spent
            FROM orders WHERE user_id = ?
            """,
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
        async with self.conn.execute(
            "SELECT COALESCE(SUM(amount), 0.0) AS cb FROM transactions WHERE user_id = ? AND tx_type = 'cashback'",
            (user_id,),
        ) as cur:
            cb_row = await cur.fetchone()

        total = int((row["total_orders"] or 0)) if row else 0
        comp = int((row["completed_orders"] or 0)) if row else 0
        return {
            "total_orders": total,
            "completed_orders": comp,
            "total_spent": float((row["total_spent"] or 0.0)) if row else 0.0,
            "total_cashback": float((cb_row["cb"] or 0.0)) if cb_row else 0.0,
        }

    async def add_balance(self, user_id: int, amount: float, reason: str = "تعديل إداري") -> float:
        await self.conn.execute(
            "UPDATE users SET balance = MAX(0.0, balance + ?) WHERE user_id = ?",
            (amount, user_id),
        )
        await self.log_tx(user_id, "admin", amount, reason)
        await self.conn.commit()
        user = await self.get_user(user_id)
        return float(user["balance"]) if user else 0.0

    async def add_tickets(self, user_id: int, count: int) -> int:
        await self.conn.execute(
            "UPDATE users SET tickets = MAX(0, tickets + ?) WHERE user_id = ?",
            (count, user_id),
        )
        await self.conn.commit()
        user = await self.get_user(user_id)
        return int(user["tickets"]) if user else 0

    async def consume_ticket_and_add_prize(self, user_id: int, prize: float) -> tuple[bool, float, int]:
        cur = await self.conn.execute(
            "UPDATE users SET tickets = tickets - 1, balance = balance + ? WHERE user_id = ? AND tickets >= 1",
            (prize, user_id),
        )
        if cur.rowcount == 0:
            await self.conn.commit()
            return False, 0.0, 0
        await self.log_tx(user_id, "mystery_box", prize, "جائزة صندوق الحظ")
        await self.conn.commit()
        user = await self.get_user(user_id)
        return True, float(user["balance"]) if user else prize, int(user["tickets"]) if user else 0

    async def set_favorite_range(self, user_id: int, range_name: str | None) -> None:
        await self.conn.execute(
            "UPDATE users SET favorite_range = ? WHERE user_id = ?",
            (range_name, user_id),
        )
        await self.conn.commit()

    async def transfer_balance(self, from_id: int, to_id: int, amount: float) -> tuple[bool, str]:
        if from_id == to_id:
            return False, "لا يمكنك التحويل لنفسك."
        if amount <= 0:
            return False, "يجب أن يكون المبلغ أكبر من صفر."

        sender = await self.get_user(from_id)
        receiver = await self.get_user(to_id)
        if not sender or float(sender["balance"]) < amount:
            return False, "رصيدك غير كافٍ لإتمام التحويل."
        if not receiver:
            return False, "المستخدم المستلم غير مسجل في البوت."

        await self.conn.execute(
            "UPDATE users SET balance = balance - ? WHERE user_id = ? AND balance >= ?",
            (amount, from_id, amount),
        )
        await self.conn.execute(
            "UPDATE users SET balance = balance + ? WHERE user_id = ?",
            (amount, to_id),
        )
        await self.log_tx(from_id, "transfer_out", -amount, f"تحويل إلى {to_id}")
        await self.log_tx(to_id, "transfer_in", amount, f"تحويل من {from_id}")
        await self.conn.commit()
        return True, "تم التحويل بنجاح."

    # ---------- Withdrawals ----------
    async def create_withdrawal(
        self, user_id: int, amount: float, method: str, wallet: str
    ) -> tuple[dict[str, Any] | None, str]:
        if amount <= 0:
            return None, "المبلغ يجب أن يكون أكبر من صفر."
        user = await self.get_user(user_id)
        if not user or float(user["balance"]) < amount:
            return None, "رصيدك غير كافٍ لإتمام طلب السحب."

        await self.conn.execute(
            "UPDATE users SET balance = balance - ? WHERE user_id = ? AND balance >= ?",
            (amount, user_id, amount),
        )
        now = utc_now_iso()
        cur = await self.conn.execute(
            "INSERT INTO withdrawals (user_id, amount, method, wallet, status, created_at) "
            "VALUES (?, ?, ?, ?, 'pending', ?)",
            (user_id, amount, method, wallet, now),
        )
        wid = cur.lastrowid
        await self.log_tx(user_id, "withdraw_hold", -amount, f"طلب سحب #{wid} ({method})")
        await self.conn.commit()
        return await self.get_withdrawal(wid), ""  # type: ignore[arg-type]

    async def get_withdrawal(self, wid: int) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT * FROM withdrawals WHERE id = ?", (wid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def process_withdrawal(self, wid: int, approve: bool) -> dict[str, Any] | None:
        w = await self.get_withdrawal(wid)
        if not w or w["status"] != "pending":
            return None
        new_status = "approved" if approve else "rejected"
        now = utc_now_iso()
        await self.conn.execute(
            "UPDATE withdrawals SET status = ?, processed_at = ? WHERE id = ? AND status = 'pending'",
            (new_status, now, wid),
        )
        if not approve:
            await self.conn.execute(
                "UPDATE users SET balance = balance + ? WHERE user_id = ?",
                (float(w["amount"]), int(w["user_id"])),
            )
            await self.log_tx(
                int(w["user_id"]),
                "withdraw_refund",
                float(w["amount"]),
                f"استرداد طلب سحب مرفوض #{wid}",
            )
        await self.conn.commit()
        return await self.get_withdrawal(wid)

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

    async def get_leaderboard(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT full_name, completed_count, referrals_count FROM users "
            "WHERE is_banned = 0 AND (completed_count > 0 OR referrals_count > 0) "
            "ORDER BY completed_count DESC, referrals_count DESC LIMIT ?",
            (limit,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def get_bot_stats(self) -> dict[str, Any]:
        stats: dict[str, Any] = {}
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
        async with self.conn.execute("SELECT COALESCE(SUM(balance), 0) AS s FROM users") as cur:
            row = await cur.fetchone()
            stats["total_balance"] = float(row["s"]) if row else 0.0
        return stats

    # ---------- Vouchers / Gift Codes ----------
    async def create_voucher(self, amount: float, max_uses: int = 1, prefix: str = "GIFT") -> str:
        rand_part = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
        code = f"{prefix}-{rand_part}"
        await self.conn.execute(
            "INSERT INTO vouchers (code, amount, max_uses, used_count, created_at) VALUES (?, ?, ?, 0, ?)",
            (code, amount, max_uses, utc_now_iso()),
        )
        await self.conn.commit()
        return code

    async def redeem_voucher(self, user_id: int, code: str) -> tuple[bool, str, float]:
        code = code.strip().upper()
        async with self.conn.execute("SELECT * FROM vouchers WHERE code = ?", (code,)) as cur:
            v = await cur.fetchone()
        if not v:
            return False, "❌ كود الهدية غير صحيح.", 0.0
        if int(v["used_count"]) >= int(v["max_uses"]):
            return False, "⚠️ تم استهلاك هذا الكود بالكامل.", 0.0

        async with self.conn.execute(
            "SELECT 1 FROM voucher_redemptions WHERE code = ? AND user_id = ?", (code, user_id)
        ) as cur:
            if await cur.fetchone():
                return False, "⚠️ لقد استخدمت هذا الكود من قبل.", 0.0

        amount = float(v["amount"])
        await self.conn.execute(
            "INSERT INTO voucher_redemptions (code, user_id, redeemed_at) VALUES (?, ?, ?)",
            (code, user_id, utc_now_iso()),
        )
        await self.conn.execute(
            "UPDATE vouchers SET used_count = used_count + 1 WHERE code = ?", (code,)
        )
        await self.conn.execute(
            "UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id)
        )
        await self.log_tx(user_id, "voucher", amount, f"شحن كود {code}")
        await self.conn.commit()
        return True, "✅ تم شحن الكود بنجاح!", amount

    # ---------- Numbers Cache, Custom Combos, Burn-Guard & Stock Alerts ----------
    async def replace_numbers_cache(self, items: list[dict[str, Any]]) -> int:
        now = utc_now_iso()
        await self.conn.execute("DELETE FROM numbers_cache WHERE is_custom = 0")
        rows = [
            (
                str(item.get("number", "")).strip(),
                str(item.get("range_name", "UNKNOWN")).strip(),
                float(item.get("rate") or 0.0),
                str(item.get("currency") or "USD"),
                item.get("assigned_at"),
                0,
                now,
            )
            for item in items
            if item.get("number")
        ]
        await self.conn.executemany(
            """
            INSERT OR REPLACE INTO numbers_cache
                (number, range_name, rate, currency, assigned_at, is_custom, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        await self.conn.commit()
        return len(rows)

    async def add_custom_combo(self, range_name: str, numbers: list[str]) -> int:
        now = utc_now_iso()
        clean_range = range_name.strip()
        rows = [
            (num.strip(), clean_range, 0.0, "USD", now, 1, now)
            for num in numbers
            if num.strip()
        ]
        await self.conn.executemany(
            """
            INSERT OR REPLACE INTO numbers_cache
                (number, range_name, rate, currency, assigned_at, is_custom, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        await self.conn.commit()
        return len(rows)

    async def add_bulk_numbers(self, items: list[dict[str, Any]], is_custom: int = 1) -> int:
        now = utc_now_iso()
        rows = [
            (
                str(it["number"]).strip(),
                str(it["range_name"]).strip(),
                float(it.get("rate") or 0.0),
                "USD",
                now,
                is_custom,
                now,
            )
            for it in items
            if it.get("number") and it.get("range_name")
        ]
        await self.conn.executemany(
            """
            INSERT OR REPLACE INTO numbers_cache
                (number, range_name, rate, currency, assigned_at, is_custom, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        await self.conn.commit()
        return len(rows)

    async def get_custom_ranges(self) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT range_name, COUNT(*) AS cnt FROM numbers_cache WHERE is_custom = 1 GROUP BY range_name"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def delete_custom_range(self, range_name: str) -> int:
        cur = await self.conn.execute(
            "DELETE FROM numbers_cache WHERE range_name = ? AND is_custom = 1", (range_name,)
        )
        await self.conn.commit()
        return cur.rowcount

    async def mark_number_failed(self, number: str) -> None:
        async with self.conn.execute(
            "SELECT fail_streak FROM numbers_cache WHERE number = ?", (number,)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return
        streak = int(row["fail_streak"]) + 1
        cooldown = (
            (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
            if streak >= 3
            else None
        )
        await self.conn.execute(
            "UPDATE numbers_cache SET fail_streak = ?, cooldown_until = ? WHERE number = ?",
            (streak, cooldown, number),
        )
        await self.conn.commit()

    async def reset_number_streak(self, number: str) -> None:
        await self.conn.execute(
            "UPDATE numbers_cache SET fail_streak = 0, cooldown_until = NULL WHERE number = ?",
            (number,),
        )
        await self.conn.commit()

    async def reset_all_burn_guard(self) -> int:
        cur = await self.conn.execute(
            "UPDATE numbers_cache SET fail_streak = 0, cooldown_until = NULL WHERE fail_streak > 0 OR cooldown_until IS NOT NULL"
        )
        await self.conn.commit()
        return cur.rowcount

    async def get_range_metrics(self) -> dict[str, dict[str, Any]]:
        sql = """
            SELECT
                range_name,
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                AVG(
                    CASE WHEN status = 'completed' AND completed_at IS NOT NULL
                    THEN (julianday(completed_at) - julianday(created_at)) * 86400.0
                    ELSE NULL END
                ) AS avg_sec
            FROM orders
            WHERE status IN ('completed', 'expired', 'cancelled')
            GROUP BY range_name
        """
        metrics: dict[str, dict[str, Any]] = {}
        async with self.conn.execute(sql) as cur:
            for r in await cur.fetchall():
                total = int(r["total"])
                comp = int(r["completed"])
                rate = round((comp / total) * 100) if total >= 3 else None
                avg_sec = round(float(r["avg_sec"])) if r["avg_sec"] is not None else None
                metrics[r["range_name"]] = {
                    "success_rate": rate,
                    "avg_sec": avg_sec,
                    "total": total,
                }
        return metrics

    async def get_available_ranges(self, query: str | None = None) -> list[dict[str, Any]]:
        now = utc_now_iso()
        if query:
            sql = """
                SELECT n.range_name, COUNT(*) AS available_count
                FROM numbers_cache n
                LEFT JOIN orders o
                    ON o.number = n.number AND o.status = 'active'
                WHERE o.id IS NULL
                  AND (n.cooldown_until IS NULL OR n.cooldown_until <= ?)
                  AND LOWER(n.range_name) LIKE ?
                GROUP BY n.range_name
                ORDER BY available_count DESC, n.range_name ASC
            """
            params: tuple[Any, ...] = (now, f"%{query.strip().lower()}%")
        else:
            sql = """
                SELECT n.range_name, COUNT(*) AS available_count
                FROM numbers_cache n
                LEFT JOIN orders o
                    ON o.number = n.number AND o.status = 'active'
                WHERE o.id IS NULL
                  AND (n.cooldown_until IS NULL OR n.cooldown_until <= ?)
                GROUP BY n.range_name
                ORDER BY available_count DESC, n.range_name ASC
            """
            params = (now,)

        async with self.conn.execute(sql, params) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

        metrics = await self.get_range_metrics()
        custom_prices = await self.get_all_custom_prices()
        default_p = await self.get_number_price()

        for r in rows:
            m = metrics.get(r["range_name"], {})
            r["success_rate"] = m.get("success_rate")
            r["avg_sec"] = m.get("avg_sec")
            r["price"] = custom_prices.get(r["range_name"], default_p)

        rows.sort(
            key=lambda x: (
                x["success_rate"] if x["success_rate"] is not None else -1,
                x["available_count"],
            ),
            reverse=True,
        )
        return rows

    async def get_all_cached_ranges(self) -> list[str]:
        async with self.conn.execute("SELECT DISTINCT range_name FROM numbers_cache ORDER BY range_name") as cur:
            return [str(r["range_name"]) for r in await cur.fetchall()]

    async def pick_free_number(
        self, range_name: str, exclude_number: str | None = None
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        if exclude_number:
            sql = """
                SELECT n.*
                FROM numbers_cache n
                LEFT JOIN orders o
                    ON o.number = n.number AND o.status = 'active'
                WHERE n.range_name = ?
                  AND n.number != ?
                  AND o.id IS NULL
                  AND (n.cooldown_until IS NULL OR n.cooldown_until <= ?)
                ORDER BY n.fail_streak ASC, RANDOM()
                LIMIT 1
            """
            params: tuple[Any, ...] = (range_name, exclude_number, now)
        else:
            sql = """
                SELECT n.*
                FROM numbers_cache n
                LEFT JOIN orders o
                    ON o.number = n.number AND o.status = 'active'
                WHERE n.range_name = ?
                  AND o.id IS NULL
                  AND (n.cooldown_until IS NULL OR n.cooldown_until <= ?)
                ORDER BY n.fail_streak ASC, RANDOM()
                LIMIT 1
            """
            params = (range_name, now)

        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def pick_multiple_free_numbers(self, range_name: str, count: int) -> list[dict[str, Any]]:
        now = utc_now_iso()
        sql = """
            SELECT n.*
            FROM numbers_cache n
            LEFT JOIN orders o
                ON o.number = n.number AND o.status = 'active'
            WHERE n.range_name = ?
              AND o.id IS NULL
              AND (n.cooldown_until IS NULL OR n.cooldown_until <= ?)
            ORDER BY n.fail_streak ASC, RANDOM()
            LIMIT ?
        """
        async with self.conn.execute(sql, (range_name, now, count)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def add_stock_alert(self, user_id: int, range_name: str) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO stock_alerts (user_id, range_name, created_at) VALUES (?, ?, ?)",
            (user_id, range_name, utc_now_iso()),
        )
        await self.conn.commit()

    async def pop_stock_alerts_for_available_ranges(self) -> list[tuple[int, str]]:
        available = {r["range_name"] for r in await self.get_available_ranges()}
        if not available:
            return []
        async with self.conn.execute("SELECT user_id, range_name FROM stock_alerts") as cur:
            rows = await cur.fetchall()
        matches = [(int(r["user_id"]), str(r["range_name"])) for r in rows if r["range_name"] in available]
        for uid, rname in matches:
            await self.conn.execute(
                "DELETE FROM stock_alerts WHERE user_id = ? AND range_name = ?", (uid, rname)
            )
        if matches:
            await self.conn.commit()
        return matches

    # ---------- Orders & Achievements ----------
    async def create_order(
        self,
        user_id: int,
        number: str,
        range_name: str,
        price: float,
        timeout_minutes: int,
        service: str = "عام",
    ) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        expires_dt = now_dt + timedelta(minutes=timeout_minutes)
        cur = await self.conn.execute(
            """
            INSERT INTO orders (user_id, number, range_name, service, price, status, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (user_id, number, range_name, service, price, now_dt.isoformat(), expires_dt.isoformat()),
        )
        await self.conn.commit()
        return await self.get_order(cur.lastrowid)  # type: ignore[arg-type, return-value]

    async def set_order_message(self, order_id: int, chat_id: int, message_id: int) -> None:
        await self.conn.execute(
            "UPDATE orders SET chat_id = ?, message_id = ? WHERE id = ?",
            (chat_id, message_id, order_id),
        )
        await self.conn.commit()

    async def swap_order_number(
        self,
        order_id: int,
        user_id: int,
        timeout_minutes: int,
    ) -> tuple[dict[str, Any] | None, str]:
        old = await self.get_order(order_id)
        if not old or int(old["user_id"]) != user_id or old["status"] != "active":
            return None, "الطلب غير نشط أو تم استلام الكود بالفعل."

        new_num = await self.pick_free_number(old["range_name"], exclude_number=old["number"])
        if not new_num:
            return None, "لا يوجد رقم آخر متاح في هذا النطاق حالياً."

        await self.cancel_order(order_id, user_id)
        new_order = await self.create_order(
            user_id=user_id,
            number=new_num["number"],
            range_name=old["range_name"],
            price=float(old["price"]),
            timeout_minutes=timeout_minutes,
            service=old.get("service", "عام"),
        )
        return new_order, ""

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
        order = await self.get_order(order_id)
        cur = await self.conn.execute(
            "UPDATE orders SET status = 'cancelled', completed_at = ? "
            "WHERE id = ? AND user_id = ? AND status = 'active'",
            (utc_now_iso(), order_id, user_id),
        )
        await self.conn.commit()
        if cur.rowcount > 0 and order:
            await self.mark_number_failed(order["number"])
        return cur.rowcount > 0

    async def _check_unlock_achievements(self, user_id: int, completed_after: int) -> list[dict[str, Any]]:
        unlocked: list[dict[str, Any]] = []
        now = utc_now_iso()
        for key, target, bonus_usd, bonus_tickets, title in ACHIEVEMENTS:
            if completed_after < target:
                continue
            async with self.conn.execute(
                "SELECT 1 FROM user_achievements WHERE user_id = ? AND ach_key = ?", (user_id, key)
            ) as cur:
                if await cur.fetchone():
                    continue
            await self.conn.execute(
                "INSERT INTO user_achievements (user_id, ach_key, unlocked_at) VALUES (?, ?, ?)",
                (user_id, key, now),
            )
            await self.conn.execute(
                "UPDATE users SET balance = balance + ?, tickets = tickets + ? WHERE user_id = ?",
                (bonus_usd, bonus_tickets, user_id),
            )
            await self.log_tx(user_id, "achievement", bonus_usd, f"إنجاز: {title}")
            unlocked.append(
                {"title": title, "bonus_usd": bonus_usd, "bonus_tickets": bonus_tickets}
            )
        return unlocked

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

        uid = int(order["user_id"])
        user = await self.get_user(uid)
        completed_before = int(user.get("completed_count", 0)) if user else 0
        tier_name, cashback_rate, _ = get_vip_tier(completed_before)
        price = float(order["price"])
        cashback = round(price * cashback_rate, 4)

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
            """
            UPDATE users
            SET balance = MAX(0.0, balance - ? + ?),
                completed_count = completed_count + 1,
                tickets = tickets + 1
            WHERE user_id = ?
            """,
            (price, cashback, uid),
        )
        await self.log_tx(uid, "order_charge", -price, f"طلب رقم #{order_id} ({order['range_name']})")
        if cashback > 0:
            await self.log_tx(uid, "cashback", cashback, f"كاش باك {tier_name} للطلب #{order_id}")

        unlocked_achs = await self._check_unlock_achievements(uid, completed_before + 1)
        await self.conn.commit()
        await self.reset_number_streak(order["number"])

        updated = await self.get_order(order_id)
        if updated:
            updated["cashback"] = cashback
            updated["vip_tier"] = tier_name
            updated["achievements"] = unlocked_achs
        return updated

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
            for o in expired:
                await self.mark_number_failed(o["number"])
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
