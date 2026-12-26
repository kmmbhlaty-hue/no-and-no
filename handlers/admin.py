import asyncio
from datetime import datetime, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import Config
from database import Database
from ivasms_client import IvasmsApiError, IvasmsClient
from poller import dispatch_stock_alerts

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
async def cmd_admin(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return

    channels = await db.get_required_channels()
    channels_txt = ", ".join(channels) if channels else "غير مفعّل"
    support = await db.get_support_username() or "غير محدد"
    price = await db.get_number_price()
    ref_rew = await db.get_referral_reward()
    bonus = await db.get_daily_bonus()

    await message.answer(
        "🛠 <b>لوحة تحكم الأدمن</b>\n\n"
        f"💲 سعر الرقم: <b>{price:.2f}$</b> | 👥 الإحالة: <b>{ref_rew:.2f}$</b> | 🎁 اليومية: <b>{bonus:.2f}$</b>\n"
        f"📢 الاشتراك الإجباري: <code>{channels_txt}</code>\n"
        f"📞 الدعم الفني: <code>{support}</code>\n\n"
        "<b>الأوامر المتاحة:</b>\n"
        "• <code>/addbal USER_ID AMOUNT</code> — شحن/خصم رصيد\n"
        "• <code>/giveticket USER_ID COUNT</code> — منح تذاكر حظ\n"
        "• <code>/genkey AMOUNT USES</code> — إنشاء كود شحن/هدية\n"
        "• <code>/setprice AMOUNT</code> — تغيير السعر الافتراضي\n"
        "• <code>/setrangeprice RANGE PRICE</code> — سعر خاص لنطاق (أو <code>off</code>)\n"
        "• <code>/setref AMOUNT</code> — تغيير مكافأة الإحالة\n"
        "• <code>/setbonus AMOUNT</code> — تغيير الهدية اليومية (0 لإيقافها)\n"
        "• <code>/setchannels @ch1,@ch2</code> — قنوات الاشتراك الإجباري (أو <code>off</code>)\n"
        "• <code>/setsupport @username</code> — تعيين حساب الدعم\n"
        "• <code>/maintenance on|off</code> — تفعيل/إيقاف وضع الصيانة\n"
        "• <code>/resetburn</code> — تصفير حظر الأرقام المحروقة\n"
        "• <code>/setmedia القسم</code> — رد على صورة/فيديو/GIF لتغيير مظهر البوت\n"
        "• <code>/ban USER_ID</code> / <code>/unban USER_ID</code> — حظر/فك حظر\n"
        "• <code>/broadcast النص</code> — إذاعة للجميع",
        reply_markup=admin_keyboard(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm:sync")
async def cb_sync_numbers(
    callback: CallbackQuery, config: Config, db: Database, client: IvasmsClient, bot: Bot
) -> None:
    if not _is_admin(callback.from_user.id if callback.from_user else None, config):
        await callback.answer("غير مصرح", show_alert=True)
        return

    await callback.answer("جاري مزامنة الأرقام...")
    try:
        items = await client.get_all_numbers()
        count = await db.replace_numbers_cache(items)
        await dispatch_stock_alerts(bot, db)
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
            f"💰 إجمالي أرصدة المستخدمين: <b>{stats['total_balance']:.2f}$</b>\n"
            f"📱 الأرقام المخزنة: <b>{stats['numbers']}</b>\n"
            f"⏳ الطلبات النشطة: <b>{stats['active_orders']}</b>\n"
            f"✅ الطلبات المكتملة: <b>{stats['completed_orders']}</b>\n"
            f"💲 سعر الرقم الحالي: <b>{price:.2f}$</b>",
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
        f"💰 الرصيد الجديد: <b>{new_bal:.2f}$</b>",
        parse_mode="HTML",
    )


@router.message(Command("giveticket"))
async def cmd_give_ticket(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("الاستخدام: <code>/giveticket USER_ID COUNT</code>", parse_mode="HTML")
        return
    try:
        target_id = int(parts[1])
        count = int(parts[2])
    except ValueError:
        await message.answer("❌ تأكد من كتابة رقم المستخدم والعدد بشكل صحيح.")
        return

    user = await db.get_user(target_id)
    if not user:
        await message.answer("❌ المستخدم غير مسجل في البوت بعد.")
        return

    new_t = await db.add_tickets(target_id, count)
    await message.answer(
        f"🎟 تم تحديث تذاكر المستخدم <code>{target_id}</code>.\n"
        f"العدد الحالي: <b>{new_t}</b>",
        parse_mode="HTML",
    )


@router.message(Command("genkey"))
async def cmd_genkey(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    parts = (message.text or "").split()
    if len(parts) not in (2, 3):
        await message.answer("الاستخدام: <code>/genkey AMOUNT [USES]</code>", parse_mode="HTML")
        return
    try:
        amount = float(parts[1])
        uses = int(parts[2]) if len(parts) == 3 else 1
        if amount <= 0 or uses <= 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ أدخل قيمة وعدد استخدامات صحيح.")
        return

    code = await db.create_voucher(amount=amount, max_uses=uses)
    await message.answer(
        f"🎫 <b>تم إنشاء كود شحن جديد:</b>\n\n"
        f"🔑 الكود: <code>{code}</code>\n"
        f"💵 القيمة: <b>{amount:.2f}$</b>\n"
        f"👥 عدد الاستخدامات: <b>{uses}</b>",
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
    await message.answer(f"✅ تم تعيين سعر الرقم الجديد إلى <b>{price:.2f}$</b>", parse_mode="HTML")


@router.message(Command("setrangeprice"))
async def cmd_set_range_price(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    raw = (message.text or "").partition(" ")[2].strip()
    parts = raw.rsplit(" ", 1)
    if len(parts) != 2:
        await message.answer(
            "الاستخدام: <code>/setrangeprice MOZAMBIQUE 2950 2.5</code> أو <code>/setrangeprice MOZAMBIQUE 2950 off</code>",
            parse_mode="HTML",
        )
        return
    range_name, val_str = parts[0].strip(), parts[1].strip()
    if val_str.lower() == "off":
        await db.set_range_price(range_name, None)
        await message.answer(f"✅ تم إلغاء السعر الخاص للنطاق <code>{range_name}</code>.", parse_mode="HTML")
        return
    try:
        price = float(val_str)
        if price < 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ أدخل سعراً صحيحاً.")
        return
    await db.set_range_price(range_name, price)
    await message.answer(
        f"✅ تم تعيين سعر <code>{range_name}</code> إلى <b>{price:.2f}$</b>", parse_mode="HTML"
    )


@router.message(Command("maintenance"))
async def cmd_maintenance(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    arg = (message.text or "").partition(" ")[2].strip().lower()
    if arg not in ("on", "off"):
        await message.answer("الاستخدام: <code>/maintenance on</code> أو <code>/maintenance off</code>", parse_mode="HTML")
        return
    await db.set_setting("maintenance_mode", "1" if arg == "on" else "0")
    await message.answer(
        "🛠 تم تفعيل <b>وضع الصيانة</b>." if arg == "on" else "✅ تم إيقاف <b>وضع الصيانة</b> وعاد البوت للعمل.",
        parse_mode="HTML",
    )


@router.message(Command("resetburn"))
async def cmd_reset_burn(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    cleared = await db.reset_all_burn_guard()
    await message.answer(f"✅ تم تصفير حظر الأرقام المحروقة لـ <b>{cleared}</b> رقم.", parse_mode="HTML")


@router.message(Command("setmedia"))
async def cmd_set_media(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    valid_sections = ("welcome", "buy", "box", "vip", "support")
    parts = (message.text or "").split()
    if len(parts) < 2 or parts[1].lower() not in valid_sections:
        await message.answer(
            "🖼 <b>تخصيص صور وفيديوهات الأوامر:</b>\n\n"
            "قم بالرد (Reply) على أي <b>صورة أو فيديو أو GIF</b> بالأمر:\n"
            "<code>/setmedia welcome</code>\n\n"
            f"الأقسام المتاحة: <code>{', '.join(valid_sections)}</code>\n"
            "ولإرجاع الافتراضي: <code>/setmedia welcome reset</code>",
            parse_mode="HTML",
        )
        return

    section = parts[1].lower()
    if len(parts) >= 3 and parts[2].lower() == "reset":
        await db.set_setting(f"media_{section}", "")
        await message.answer(f"✅ تم إرجاع الميديا الافتراضية لقسم <code>{section}</code>.", parse_mode="HTML")
        return

    rep = message.reply_to_message
    if not rep:
        await message.answer("❌ يرجى الرد (Reply) على صورة أو فيديو أو GIF بهذا الأمر.")
        return

    if rep.video:
        val = f"video:{rep.video.file_id}"
    elif rep.animation:
        val = f"animation:{rep.animation.file_id}"
    elif rep.photo:
        val = f"photo:{rep.photo[-1].file_id}"
    else:
        await message.answer("❌ الرسالة المُشار إليها لا تحتوي على صورة أو فيديو أو GIF.")
        return

    await db.set_setting(f"media_{section}", val)
    await message.answer(f"✅ تم حفظ الميديا الجديدة لقسم <code>{section}</code> بنجاح!", parse_mode="HTML")


@router.message(Command("setref"))
async def cmd_set_ref(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("الاستخدام: <code>/setref 0.25</code>", parse_mode="HTML")
        return
    try:
        val = float(parts[1])
        if val < 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ أدخل رقماً صحيحاً.")
        return
    await db.set_setting("referral_reward", str(val))
    await message.answer(f"✅ تم تعيين مكافأة الإحالة إلى <b>{val:.2f}$</b>", parse_mode="HTML")


@router.message(Command("setbonus"))
async def cmd_set_bonus(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("الاستخدام: <code>/setbonus 0.10</code> (أو 0 لإيقافها)", parse_mode="HTML")
        return
    try:
        val = float(parts[1])
        if val < 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ أدخل رقماً صحيحاً.")
        return
    await db.set_setting("daily_bonus", str(val))
    await message.answer(f"✅ تم تعيين الهدية اليومية إلى <b>{val:.2f}$</b>", parse_mode="HTML")


@router.message(Command("setchannels"))
async def cmd_set_channels(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    raw = (message.text or "").partition(" ")[2].strip()
    if not raw:
        await message.answer("الاستخدام: <code>/setchannels @ch1,@ch2</code> أو <code>/setchannels off</code>", parse_mode="HTML")
        return
    val = "" if raw.lower() == "off" else raw
    await db.set_setting("required_channels", val)
    await message.answer(
        "✅ تم إيقاف الاشتراك الإجباري." if not val else f"✅ تم تحديث قنوات الاشتراك الإجباري:\n<code>{val}</code>",
        parse_mode="HTML",
    )


@router.message(Command("setsupport"))
async def cmd_set_support(message: Message, config: Config, db: Database) -> None:
    if not _is_admin(message.from_user.id if message.from_user else None, config):
        return
    raw = (message.text or "").partition(" ")[2].strip()
    await db.set_setting("support_username", "" if raw.lower() == "off" else raw)
    await message.answer("✅ تم تحديث حساب الدعم الفني.", parse_mode="HTML")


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
