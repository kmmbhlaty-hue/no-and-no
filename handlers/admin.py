import asyncio
from datetime import datetime, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import Config
from database import Database
from ivasms_client import IvasmsApiError, IvasmsClient

router = Router()


def _is_admin(user_id: int | None, config: Config) -> bool:
    return bool(user_id and user_id in config.admin_ids)


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 مزامنة الأرقام من iVASMS", callback_data="adm:sync")],
            [
                InlineKeyboardButton(text="📊 إحصائيات البوت", callback_data="adm:bot_stats"),
                InlineKeyboardButton(text="📈 أرباح iVASMS (7 أيام)", callback_data="adm:iva_stats"),
            ],
        ]
    )


@router.message(Command("admin"))
async def cmd_admin(message: Message, config: Config) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return

    await message.answer(
        "🛠 <b>لوحة تحكم الأدمن</b>\n\n"
        "<b>أوامر سريعة:</b>\n"
        "• <code>/addbal USER_ID AMOUNT</code> — إضافة أو خصم رصيد\n"
        "• <code>/setprice AMOUNT</code> — تغيير سعر الرقم الافتراضي\n"
        "• <code>/ban USER_ID</code> / <code>/unban USER_ID</code> — حظر/فك حظر\n"
        "• <code>/broadcast النص</code> — إرسال رسالة لجميع المستخدمين",
        reply_markup=admin_keyboard(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm:sync")
async def cb_sync_numbers(callback: CallbackQuery, config: Config, db: Database, client: IvasmsClient) -> None:
    if not _is_admin(callback.from_user.id if callback.from_user else None, config):
        await callback.answer("غير مصرح", show_alert=True)
        return

    await callback.answer("جاري مزامنة الأرقام...")
    try:
        items = await client.get_all_numbers()
        count = await db.replace_numbers_cache(items)
        if callback.message:
            await callback.message.answer(f"✅ تمت المزامنة بنجاح! عدد الأرقام المحفوظة: <b>{count}</b>", parse_mode="HTML")
    except IvasmsApiError as e:
        if callback.message:
            await callback.message.answer(f"❌ خطأ من iVASMS API:\n<code>{e}</code>", parse_mode="HTML")


@router.callback_query(F.data == "adm:bot_stats")
async def cb_bot_stats(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not _is_admin(callback.from_user.id if callback.from_user else None, config):
        await callback.answer("غير مصرح", show_alert=True)
        return

    stats = await db.get_bot_stats()
    price = await db.get_number_price()
    if callback.message:
        await callback.message.answer(
            "📊 <b>إحصائيات البوت:</b>\n\n"
            f"👥 عدد المستخدمين: <b>{stats['users']}</b>\n"
            f"📱 الأرقام المخزنة: <b>{stats['numbers']}</b>\n"
            f"⏳ الطلبات النشطة: <b>{stats['active_orders']}</b>\n"
            f"✅ الطلبات المكتملة: <b>{stats['completed_orders']}</b>\n"
            f"💲 سعر الرقم الحالي: <b>{price:.2f}</b>",
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data == "adm:iva_stats")
async def cb_iva_stats(callback: CallbackQuery, config: Config, client: IvasmsClient) -> None:
    if not _is_admin(callback.from_user.id if callback.from_user else None, config):
        await callback.answer("غير مصرح", show_alert=True)
        return

    await callback.answer("جاري جلب الإحصائيات...")
    end_dt = datetime.now(timezone.utc)
    start_dt = end_dt - timedelta(days=6)
    try:
        res = await client.get_statistics(
            start_date=start_dt.strftime("%Y-%m-%d"),
            end_date=end_dt.strftime("%Y-%m-%d"),
            group_by="day",
        )
        data = res.get("data", {})
        earnings = data.get("earnings", {})
        earnings_str = ", ".join(f"{val} {cur}" for cur, val in earnings.items()) or "0"
        if callback.message:
            await callback.message.answer(
                "📈 <b>إحصائيات iVASMS (آخر 7 أيام):</b>\n\n"
                f"✉️ إجمالي الرسائل: <b>{data.get('total_messages', 0)}</b>\n"
                f"🔹 A2P: <b>{data.get('a2p_messages', 0)}</b> | P2P: <b>{data.get('p2p_messages', 0)}</b>\n"
                f"💵 الأرباح: <b>{earnings_str}</b>",
                parse_mode="HTML",
            )
    except IvasmsApiError as e:
        if callback.message:
            await callback.message.answer(f"❌ تعذر جلب الإحصائيات:\n<code>{e}</code>", parse_mode="HTML")


@router.message(Command("addbal"))
async def cmd_add_balance(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("الاستخدام: <code>/addbal USER_ID AMOUNT</code>", parse_mode="HTML")
        return
    try:
        target_id = int(parts[1])
        amount = float(parts[2])
    except ValueError:
        await message.answer("❌ تأكد من كتابة رقم المستخدم والمبلغ بشكل صحيح.")
        return

    user = await db.get_user(target_id)
    if not user:
        await message.answer("❌ المستخدم غير مسجل في البوت بعد (يجب أن يضغط /start أولاً).")
        return

    new_bal = await db.add_balance(target_id, amount)
    await message.answer(
        f"✅ تم تحديث رصيد المستخدم <code>{target_id}</code>.\n"
        f"💰 الرصيد الجديد: <b>{new_bal:.2f}</b>",
        parse_mode="HTML",
    )


@router.message(Command("setprice"))
async def cmd_set_price(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("الاستخدام: <code>/setprice 1.5</code>", parse_mode="HTML")
        return
    try:
        price = float(parts[1])
        if price < 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ أدخل سعراً صحيحاً.")
        return

    await db.set_number_price(price)
    await message.answer(f"✅ تم تعيين سعر الرقم الجديد إلى <b>{price:.2f}</b>", parse_mode="HTML")


@router.message(Command("ban"))
async def cmd_ban(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("الاستخدام: <code>/ban USER_ID</code>", parse_mode="HTML")
        return
    ok = await db.set_banned(int(parts[1]), True)
    await message.answer("✅ تم حظر المستخدم." if ok else "❌ المستخدم غير موجود.")


@router.message(Command("unban"))
async def cmd_unban(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("الاستخدام: <code>/unban USER_ID</code>", parse_mode="HTML")
        return
    ok = await db.set_banned(int(parts[1]), False)
    await message.answer("✅ تم فك حظر المستخدم." if ok else "❌ المستخدم غير موجود.")


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, config: Config, db: Database, bot: Bot) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    text = (message.text or "").partition(" ")[2].strip()
    if not text:
        await message.answer("الاستخدام: <code>/broadcast رسالتك هنا</code>", parse_mode="HTML")
        return

    user_ids = await db.get_all_user_ids()
    sent, failed = 0, 0
    for uid in user_ids:
        try:
            await bot.send_message(uid, text)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await message.answer(f"📢 تم الإرسال إلى <b>{sent}</b> مستخدم (فشل: {failed}).", parse_mode="HTML")
