import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot

from database import Database, make_message_fingerprint
from ivasms_client import IvasmsApiError, IvasmsClient
from otp_utils import extract_otp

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


async def poll_messages_loop(
    bot: Bot,
    db: Database,
    client: IvasmsClient,
    interval_seconds: int = 12,
) -> None:
    """
    Centralized background poller.
    Respects iVASMS 10 req/min limit by polling /messages once every interval_seconds
    for all active orders at once.
    """
    cleanup_counter = 0
    while True:
        try:
            # 1. Expire timed-out orders and notify users
            expired_orders = await db.expire_stale_orders()
            for order in expired_orders:
                try:
                    await bot.send_message(
                        chat_id=order["user_id"],
                        text=(
                            f"⏰ <b>انتهت مهلة الطلب #{order['id']}</b>\n"
                            f"الرقم: <code>{order['number']}</code>\n"
                            f"لم يتم استلام أي كود، ولم يتم خصم أي رصيد من حسابك."
                        ),
                        parse_mode="HTML",
                    )
                except Exception as e:
                    logger.warning("Failed to notify user %s on expiry: %s", order["user_id"], e)

            # 2. Only poll iVASMS API if there is at least 1 active order
            active_orders = await db.get_active_orders()
            if active_orders:
                yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
                res = await client.get_messages(start_date=yesterday, per_page=200)
                messages = res.get("data", [])

                # Map active orders by normalized number
                orders_by_number: dict[str, list[dict]] = {}
                for order in active_orders:
                    num = str(order["number"]).lstrip("+").strip()
                    orders_by_number.setdefault(num, []).append(order)

                # Process oldest first so chronological order is preserved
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
                        # Deliver only messages received at/after order creation (with 30s clock tolerance)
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
                            otp_line = f"🔑 <b>الكود:</b> <code>{otp}</code>\n" if otp else ""
                            try:
                                await bot.send_message(
                                    chat_id=order["user_id"],
                                    text=(
                                        f"✅ <b>وصلت رسالة جديدة للطلب #{order['id']}</b>\n\n"
                                        f"📱 <b>الرقم:</b> <code>{order['number']}</code>\n"
                                        f"🏷 <b>المصدر:</b> {source}\n"
                                        f"{otp_line}"
                                        f"💬 <b>نص الرسالة:</b>\n<code>{text_body}</code>\n\n"
                                        f"💰 تم خصم <b>{order['price']:.2f}</b> من رصيدك."
                                    ),
                                    parse_mode="HTML",
                                )
                            except Exception as e:
                                logger.warning(
                                    "Failed to deliver OTP to user %s: %s", order["user_id"], e
                                )
                        break

            cleanup_counter += 1
            if cleanup_counter >= 300:
                await db.cleanup_seen_messages(days=5)
                cleanup_counter = 0

        except IvasmsApiError as e:
            logger.warning("iVASMS API error in poller: %s", e)
            if e.status == 429 and e.retry_after:
                await asyncio.sleep(e.retry_after)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Unexpected error in poller: %s", e)

        await asyncio.sleep(interval_seconds)
