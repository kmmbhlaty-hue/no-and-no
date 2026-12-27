import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from database import Database, make_message_fingerprint
from ivasms_client import IvasmsApiError, IvasmsClient
from otp_utils import extract_otp, get_country_flag

logger = logging.getLogger(__name__)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def build_progress_bar(created_at: str, expires_at: str) -> str:
    now = datetime.now(timezone.utc)
    start = _parse_iso(created_at) or now
    end = _parse_iso(expires_at) or now
    total = max(1.0, (end - start).total_seconds())
    remaining = max(0.0, (end - now).total_seconds())
    elapsed_ratio = min(1.0, max(0.0, (total - remaining) / total))

    filled = round(elapsed_ratio * 10)
    bar = "▓" * filled + "░" * (10 - filled)
    mins = int(remaining // 60)
    secs = int(remaining % 60)
    return f"[{bar}] ⏳ متبقي {mins:02d}:{secs:02d}"


def format_active_order_text(order: dict) -> str:
    flag = get_country_flag(order["range_name"])
    bar = build_progress_bar(order["created_at"], order["expires_at"])
    return (
        f"📱 <b>طلب رقم نشط #{order['id']}</b>\n\n"
        f"📌 <b>التطبيق:</b> {order.get('service', 'عام')}\n"
        f"{flag} <b>النطاق:</b> {order['range_name']}\n"
        f"📞 <b>الرقم (اضغط للنسخ):</b> <code>{order['number']}</code>\n"
        f"💵 <b>السعر عند وصول الكود:</b> {float(order['price']):.2f}$\n\n"
        f"{bar}"
    )


def active_order_keyboard(order_id: int, number: str = "") -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if number:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"📋 نسخ الرقم: {number}",
                    copy_text=CopyTextButton(text=str(number)),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(text="🔄 تغيير الرقم", callback_data=f"swap:{order_id}"),
            InlineKeyboardButton(text="❌ إلغاء الطلب", callback_data=f"cancel:{order_id}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _styled_button(**kwargs) -> InlineKeyboardButton:
    """Create InlineKeyboardButton with optional Bot API `style` if supported by installed aiogram."""
    style = kwargs.pop("style", None)
    if style:
        try:
            return InlineKeyboardButton(**kwargs, style=style)
        except Exception:
            pass
    return InlineKeyboardButton(**kwargs)


def _mask_number_parts(number: str) -> tuple[str, str]:
    s = str(number).lstrip("+").strip()
    if len(s) <= 6:
        return s[:3], s[-2:]
    return s[:3], s[-3:]


def _detect_sms_lang(text: str) -> str:
    return "AR" if any("\u0600" <= ch <= "\u06FF" for ch in (text or "")) else "EN"


async def _publish_activation_proof(
    bot: Bot,
    db: Database,
    order: dict,
    source: str,
    otp: str | None,
    text_body: str = "",
) -> None:
    try:
        if await db.is_publish_activations():
            ch = await db.get_activations_channel()
            if ch:
                me = await bot.get_me()
                ch_clean = ch.lstrip("@")
                flag = get_country_flag(order["range_name"])
                prefix, suffix = _mask_number_parts(order["number"])
                sms_lang = _detect_sms_lang(text_body)
                otp_display = otp or "—"
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            _styled_button(
                                text="📢 Channel",
                                url=f"https://t.me/{ch_clean}",
                                style="success",
                            ),
                            _styled_button(
                                text="🤖 Panel",
                                url=f"https://t.me/{me.username}",
                                style="success",
                            ),
                        ]
                    ]
                )
                await bot.send_message(
                    chat_id=ch,
                    text=(
                        f"💎 <b><i>NO AND NO</i></b>\n"
                        f"📌 <b>{order.get('service', 'OTP')}</b> — <b>{order['range_name']}</b> {flag}\n\n"
                        f"<blockquote>"
                        f"📞 <code>{prefix}</code> 🐋 <code>{suffix}</code>   |   文 <b>#{sms_lang}</b>\n"
                        f"✔️ Prefix   |   🛡 <code>{otp_display}</code>"
                        f"</blockquote>"
                    ),
                    reply_markup=kb,
                    parse_mode="HTML",
                )
    except Exception as e:
        logger.warning("Failed publishing activation proof: %s", e)

    try:
        log_ch = await db.get_admin_log_channel()
        if log_ch:
            await bot.send_message(
                chat_id=log_ch,
                text=(
                    f"📥 <b>لوج OTP جديد (#{order['id']})</b>\n"
                    f"👤 المستخدم: <code>{order['user_id']}</code>\n"
                    f"📱 الرقم: <code>{order['number']}</code>\n"
                    f"🔑 الكود: <code>{otp or '—'}</code> | المصدر: {source}"
                ),
                parse_mode="HTML",
            )
    except Exception as e:
        logger.warning("Failed sending admin OTP log: %s", e)


async def publish_stock_announcement(
    bot: Bot, db: Database, range_name: str, count: int
) -> None:
    """Post a sleek 'تخزين جديد' card to the activations channel."""
    try:
        if not await db.is_publish_activations():
            return
        ch = await db.get_activations_channel()
        if not ch or count <= 0:
            return
        me = await bot.get_me()
        flag = get_country_flag(range_name)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _styled_button(
                        text=f"{flag} {range_name} ↗",
                        url=f"https://t.me/{me.username}?start=buy",
                        style="primary",
                    )
                ]
            ]
        )
        await bot.send_message(
            chat_id=ch,
            text=(
                f"🔻 <b>تخزين جديد — NO AND NO</b>\n\n"
                f"<blockquote>{flag} <b>{range_name}</b>  |  🎉 <b>{count:,}</b> رقم</blockquote>\n"
                f"<i>🎉 أرقام جديدة متاحة الآن، اضغط بالأسفل لتحصل على رقمك!</i>"
            ),
            reply_markup=kb,
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning("Failed publishing stock announcement: %s", e)


async def dispatch_stock_alerts(bot: Bot, db: Database) -> None:
    alerts = await db.pop_stock_alerts_for_available_ranges()
    for uid, rname in alerts:
        flag = get_country_flag(rname)
        try:
            await bot.send_message(
                uid,
                f"🔔 <b>تنبيه توفر أرقام!</b>\n\n"
                f"توفرت الآن أرقام جديدة في النطاق:\n"
                f"{flag} <b>{rname}</b>\n\n"
                f"اضغط على <b>📱 طلب رقم جديد</b> أو <b>⚡ شراء سريع</b> للحصول على رقم قبل نفاد الكمية!",
                parse_mode="HTML",
            )
        except Exception:
            pass


async def poll_messages_loop(
    bot: Bot,
    db: Database,
    client: IvasmsClient,
    interval_seconds: int = 12,
) -> None:
    """
    Centralized background poller.
    Respects iVASMS 10 req/min limit by polling /messages once every interval_seconds
    for all active orders at once, and updates live progress bars.
    """
    cycle = 0
    while True:
        try:
            # 1. Expire timed-out orders and notify users
            expired_orders = await db.expire_stale_orders()
            for order in expired_orders:
                try:
                    if order.get("chat_id") and order.get("message_id"):
                        await bot.edit_message_text(
                            chat_id=order["chat_id"],
                            message_id=order["message_id"],
                            text=(
                                f"⏰ <b>انتهت مهلة الطلب #{order['id']}</b>\n"
                                f"📞 الرقم: <code>{order['number']}</code>\n"
                                f"لم يتم استلام أي كود، ولم يتم خصم أي رصيد من حسابك."
                            ),
                            parse_mode="HTML",
                        )
                    else:
                        await bot.send_message(
                            chat_id=order["user_id"],
                            text=(
                                f"⏰ <b>انتهت مهلة الطلب #{order['id']}</b>\n"
                                f"📞 الرقم: <code>{order['number']}</code>\n"
                                f"لم يتم استلام أي كود، ولم يتم خصم أي رصيد من حسابك."
                            ),
                            parse_mode="HTML",
                        )
                except Exception as e:
                    logger.warning("Failed to notify user %s on expiry: %s", order["user_id"], e)

            if expired_orders:
                await dispatch_stock_alerts(bot, db)

            # 2. Only poll iVASMS API if there is at least 1 active order
            active_orders = await db.get_active_orders()
            if active_orders:
                yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
                res = await client.get_messages(start_date=yesterday, per_page=200)
                messages = res.get("data", [])

                orders_by_number: dict[str, list[dict]] = {}
                for order in active_orders:
                    num = str(order["number"]).lstrip("+").strip()
                    orders_by_number.setdefault(num, []).append(order)

                for msg in reversed(messages):
                    fp = make_message_fingerprint(msg)
                    if await db.is_message_seen(fp):
                        continue

                    msg_num = str(msg.get("number", "")).lstrip("+").strip()
                    matching_orders = orders_by_number.get(msg_num, [])
                    if not matching_orders:
                        continue

                    msg_dt = _parse_iso(msg.get("received_at"))
                    for order in matching_orders:
                        if order["status"] != "active":
                            continue
                        order_dt = _parse_iso(order["created_at"])
                        if msg_dt and order_dt and msg_dt < (order_dt - timedelta(seconds=30)):
                            continue

                        text_body = str(msg.get("message", ""))
                        source = str(msg.get("source", "Unknown"))
                        otp = extract_otp(text_body)

                        completed = await db.complete_order_and_charge(
                            order_id=order["id"],
                            otp_code=otp,
                            full_message=text_body,
                            source=source,
                        )
                        await db.mark_message_seen(fp)

                        if completed:
                            order["status"] = "completed"
                            cashback = float(completed.get("cashback", 0.0))
                            vip_tier = completed.get("vip_tier", "🥉 برونزي")
                            achs = completed.get("achievements", [])
                            otp_line = f"🔑 <b>الكود (اضغط للنسخ):</b> <code>{otp}</code>\n" if otp else ""
                            cb_line = (
                                f"💎 <b>كاش باك ({vip_tier}):</b> +{cashback:.2f}$\n"
                                if cashback > 0
                                else ""
                            )
                            ach_lines = ""
                            for a in achs:
                                t_txt = f" + {a['bonus_tickets']} 🎟" if a["bonus_tickets"] else ""
                                ach_lines += (
                                    f"\n🏆 <b>إنجاز جديد: {a['title']}</b> "
                                    f"(+{a['bonus_usd']:.2f}${t_txt})"
                                )
                            range_hash = hashlib.md5(order["range_name"].encode("utf-8")).hexdigest()[:12]
                            kb_rows: list[list[InlineKeyboardButton]] = []
                            if otp:
                                kb_rows.append(
                                    [
                                        InlineKeyboardButton(
                                            text=f"🔑 نسخ الكود: {otp}",
                                            copy_text=CopyTextButton(text=str(otp)),
                                        )
                                    ]
                                )
                            kb_rows.append(
                                [
                                    InlineKeyboardButton(
                                        text="🔁 رقم آخر من نفس النطاق",
                                        callback_data=f"pick:all:{range_hash}",
                                    )
                                ]
                            )
                            kb_rows.append(
                                [
                                    InlineKeyboardButton(
                                        text="🔙 القائمة الرئيسية",
                                        callback_data="back_to_main",
                                    )
                                ]
                            )
                            repeat_kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
                            try:
                                await bot.send_message(
                                    chat_id=order["user_id"],
                                    text=(
                                        f"✅ <b>وصل الكود للطلب #{order['id']}!</b>\n\n"
                                        f"📌 <b>التطبيق:</b> {order.get('service', 'عام')}\n"
                                        f"📱 <b>الرقم:</b> <code>{order['number']}</code>\n"
                                        f"🏷 <b>المصدر:</b> {source}\n"
                                        f"{otp_line}"
                                        f"💬 <b>الرسالة:</b>\n<code>{text_body}</code>\n\n"
                                        f"💰 تم خصم <b>{order['price']:.2f}$</b>\n"
                                        f"{cb_line}"
                                        f"🎟 حصلت على <b>+1 تذكرة حظ</b>!"
                                        f"{ach_lines}"
                                    ),
                                    reply_markup=repeat_kb,
                                    parse_mode="HTML",
                                )
                            except Exception as e:
                                logger.warning(
                                    "Failed to deliver OTP to user %s: %s", order["user_id"], e
                                )
                            await _publish_activation_proof(bot, db, order, source, otp, text_body)
                        break

                # 3. Update live progress bar every 2nd cycle (~24s) for remaining active orders
                if cycle % 2 == 1:
                    for order in active_orders:
                        if order["status"] != "active":
                            continue
                        if order.get("chat_id") and order.get("message_id"):
                            try:
                                await bot.edit_message_text(
                                    chat_id=order["chat_id"],
                                    message_id=order["message_id"],
                                    text=format_active_order_text(order),
                                    reply_markup=active_order_keyboard(order["id"], order["number"]),
                                    parse_mode="HTML",
                                )
                            except Exception:
                                pass

            cycle += 1
            if cycle >= 300:
                await db.cleanup_seen_messages(days=5)
                cycle = 0

        except IvasmsApiError as e:
            logger.warning("iVASMS API error in poller: %s", e)
            if e.status == 429 and e.retry_after:
                await asyncio.sleep(e.retry_after)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Unexpected error in poller: %s", e)

        await asyncio.sleep(interval_seconds)
