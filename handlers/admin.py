import asyncio
import csv
import io
from datetime import datetime, timedelta, timezone

from openpyxl import load_workbook

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import Config
from database import Database
from ivasms_client import IvasmsApiError, IvasmsClient
from poller import dispatch_stock_alerts, publish_stock_announcement

router = Router()


class AdminStates(StatesGroup):
    waiting_user_lookup = State()
    waiting_add_balance = State()
    waiting_direct_msg = State()
    waiting_broadcast_all = State()
    waiting_combo_range = State()
    waiting_combo_file = State()
    waiting_add_admin = State()
    waiting_remove_admin = State()
    waiting_act_channel = State()
    waiting_log_channel = State()
    waiting_sub_channels = State()
    waiting_voucher_params = State()
    waiting_default_price = State()


def admin_keyboard(maint_on: bool = False) -> InlineKeyboardMarkup:
    maint_label = "🟢 إيقاف الصيانة" if maint_on else "🛠 وضع الصيانة"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 مزامنة iVASMS", callback_data="adm:sync"),
                InlineKeyboardButton(text="📥 رفع ملف أرقام", callback_data="adm:combo_add"),
            ],
            [
                InlineKeyboardButton(text="🗑️ حذف كومبو", callback_data="adm:combo_del"),
                InlineKeyboardButton(text="🔥 تصفير الحظر", callback_data="adm:resetburn"),
            ],
            [
                InlineKeyboardButton(text="👤 معلومات مستخدم", callback_data="adm:user_info"),
                InlineKeyboardButton(text="🎫 إنشاء كود شحن", callback_data="adm:genkey"),
            ],
            [
                InlineKeyboardButton(text="📢 إذاعة للجميع", callback_data="adm:broadcast"),
                InlineKeyboardButton(text="📨 رسالة لمستخدم", callback_data="adm:dm_user"),
            ],
            [
                InlineKeyboardButton(text="📊 إحصائيات البوت", callback_data="adm:bot_stats"),
                InlineKeyboardButton(text="📈 أرباح iVASMS", callback_data="adm:iva_stats"),
            ],
            [
                InlineKeyboardButton(text="📄 تقرير شامل", callback_data="adm:full_report"),
                InlineKeyboardButton(text="💲 السعر الافتراضي", callback_data="adm:setprice"),
            ],
            [
                InlineKeyboardButton(text="📢 قنوات الإشعارات", callback_data="adm:channels"),
                InlineKeyboardButton(text="👮 إدارة الأدمنية", callback_data="adm:admins"),
            ],
            [
                InlineKeyboardButton(text="💾 نسخة احتياطية", callback_data="adm:backup"),
                InlineKeyboardButton(text=maint_label, callback_data="adm:toggle_maint"),
            ],
        ]
    )


async def _admin_home_text(db: Database, config: Config) -> str:
    channels = await db.get_required_channels()
    channels_txt = ", ".join(channels) if channels else "غير مفعّل"
    act_ch = await db.get_activations_channel() or "غير محدد"
    pub = "✅ مفعل" if await db.is_publish_activations() else "❌ معطل"
    maint = "🔴 قيد الصيانة" if await db.is_maintenance() else "🟢 يعمل"
    price = await db.get_number_price()
    return (
        "🛠 <b>لوحة تحكم الأدمن المتكاملة</b>\n"
        f"👨‍💻 <b>المطور:</b> <code>{config.developer_name}</code>\n\n"
        f"📡 الحالة: <b>{maint}</b> | 💲 السعر: <b>{price:.2f}$</b>\n"
        f"📢 الاشتراك الإجباري: <code>{channels_txt}</code>\n"
        f"📣 قناة التفعيلات: <code>{act_ch}</code> ({pub})\n\n"
        "اختر من الأزرار بالأسفل أو استخدم الأوامر السريعة:"
    )


@router.message(Command("admin"))
async def cmd_admin(message: Message, config: Config, db: Database, state: FSMContext) -> None:
    await state.clear()
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    await message.answer(
        await _admin_home_text(db, config),
        reply_markup=admin_keyboard(await db.is_maintenance()),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm:home")
async def cb_admin_home(
    callback: CallbackQuery, config: Config, db: Database, state: FSMContext
) -> None:
    await state.clear()
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    if callback.message:
        await callback.message.edit_text(
            await _admin_home_text(db, config),
            reply_markup=admin_keyboard(await db.is_maintenance()),
            parse_mode="HTML",
        )
    await callback.answer()


# ---------- Sync, Reset Burn, Maintenance ----------
@router.callback_query(F.data == "adm:sync")
async def cb_sync_numbers(
    callback: CallbackQuery, config: Config, db: Database, client: IvasmsClient, bot: Bot
) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    await callback.answer("جاري مزامنة الأرقام...")
    try:
        items = await client.get_all_numbers()
        count = await db.replace_numbers_cache(items)
        await dispatch_stock_alerts(bot, db)
        if count > 0:
            await publish_stock_announcement(bot, db, "iVASMS Global", count)
        if callback.message:
            await callback.message.answer(
                f"✅ تمت مزامنة iVASMS بنجاح! عدد الأرقام: <b>{count}</b>", parse_mode="HTML"
            )
    except IvasmsApiError as e:
        if callback.message:
            await callback.message.answer(f"❌ خطأ من iVASMS API:\n<code>{e}</code>", parse_mode="HTML")


@router.callback_query(F.data == "adm:resetburn")
async def cb_reset_burn(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    cleared = await db.reset_all_burn_guard()
    await callback.answer(f"✅ تم تصفير الحظر لـ {cleared} رقم.", show_alert=True)


@router.callback_query(F.data == "adm:backup")
async def cb_backup_db(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    await db.conn.commit()
    if callback.message:
        await callback.message.answer_document(
            FSInputFile(config.db_path, filename="bot_data_backup.db"),
            caption="💾 <b>نسخة احتياطية لقاعدة البيانات (#BACKUP)</b>\nلاستعادتها في أي وقت، رد على هذا الملف بالأمر: <code>/restoredb</code>",
            parse_mode="HTML",
        )
    await callback.answer("تم إرسال النسخة الاحتياطية ✅")


@router.message(Command("backup"))
async def cmd_backup_db(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    await db.conn.commit()
    await message.answer_document(
        FSInputFile(config.db_path, filename="bot_data_backup.db"),
        caption="💾 <b>نسخة احتياطية لقاعدة البيانات (#BACKUP)</b>\nلاستعادتها رد على الملف بـ <code>/restoredb</code>",
        parse_mode="HTML",
    )


@router.message(Command("restoredb"))
async def cmd_restore_db(message: Message, config: Config, db: Database, bot: Bot) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    rep = message.reply_to_message
    if not rep or not rep.document:
        await message.answer("❌ يرجى الرد (Reply) على ملف النسخة الاحتياطية <code>.db</code> بالأمر <code>/restoredb</code>.", parse_mode="HTML")
        return

    file_info = await bot.get_file(rep.document.file_id)
    buf = io.BytesIO()
    await bot.download_file(file_info.file_path, buf)  # type: ignore[arg-type]
    raw = buf.getvalue()
    if not raw.startswith(b"SQLite format 3"):
        await message.answer("❌ الملف المرفق ليس قاعدة بيانات SQLite صالحة.")
        return

    await db.close()
    with open(config.db_path, "wb") as f:
        f.write(raw)
    await db.connect()
    stats = await db.get_bot_stats()
    await message.answer(
        f"✅ <b>تمت استعادة قاعدة البيانات بنجاح!</b>\n"
        f"👥 المستخدمين: <b>{stats['users']}</b> | 💰 الأرصدة: <b>{stats['total_balance']:.2f}$</b> | 📱 الأرقام: <b>{stats['numbers']}</b>",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm:toggle_maint")
async def cb_toggle_maint(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    new_val = "0" if await db.is_maintenance() else "1"
    await db.set_setting("maintenance_mode", new_val)
    if callback.message:
        await callback.message.edit_text(
            await _admin_home_text(db, config),
            reply_markup=admin_keyboard(new_val == "1"),
            parse_mode="HTML",
        )
    await callback.answer("تم تحديث وضع الصيانة ✅")


# ---------- Custom Combo (.xlsx / .csv / .txt) Upload & Delete ----------
def _parse_spreadsheet_bytes(filename: str, raw_bytes: bytes) -> list[dict]:
    items: list[dict] = []
    lower = filename.lower()

    def _clean_rate(val) -> float:
        if val is None:
            return 0.0
        s = str(val).replace("$", "").strip()
        try:
            return float(s)
        except ValueError:
            return 0.0

    def _clean_num(val) -> str:
        if val is None:
            return ""
        if isinstance(val, float) and val.is_integer():
            return str(int(val))
        return str(val).strip()

    if lower.endswith(".xlsx"):
        wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        range_idx, num_idx, rate_idx = 0, 1, 2
        for row in rows_iter:
            if not row:
                continue
            cells = [str(c).strip() if c is not None else "" for c in row]
            lowered = [c.lower() for c in cells]
            # Detect header row (e.g. Range | Number | A2P | P2P)
            if "range" in lowered and "number" in lowered:
                range_idx = lowered.index("range")
                num_idx = lowered.index("number")
                rate_idx = lowered.index("a2p") if "a2p" in lowered else 2
                continue
            if len(row) <= max(range_idx, num_idx):
                continue
            rname = str(row[range_idx] or "").strip()
            num = _clean_num(row[num_idx])
            if not rname or not num or "ivas" in rname.lower() or not any(ch.isdigit() for ch in num):
                continue
            rate = _clean_rate(row[rate_idx]) if len(row) > rate_idx else 0.0
            items.append({"range_name": rname, "number": num, "rate": rate})
        wb.close()
    elif lower.endswith(".csv"):
        text = raw_bytes.decode("utf-8", errors="ignore")
        reader = csv.reader(io.StringIO(text))
        range_idx, num_idx, rate_idx = 0, 1, 2
        for row in reader:
            if not row:
                continue
            lowered = [c.strip().lower() for c in row]
            if "range" in lowered and "number" in lowered:
                range_idx = lowered.index("range")
                num_idx = lowered.index("number")
                rate_idx = lowered.index("a2p") if "a2p" in lowered else 2
                continue
            if len(row) <= max(range_idx, num_idx):
                continue
            rname = row[range_idx].strip()
            num = _clean_num(row[num_idx])
            if not rname or not num or "ivas" in rname.lower() or not any(ch.isdigit() for ch in num):
                continue
            rate = _clean_rate(row[rate_idx]) if len(row) > rate_idx else 0.0
            items.append({"range_name": rname, "number": num, "rate": rate})
    return items


@router.callback_query(F.data == "adm:combo_add")
async def cb_combo_add(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_combo_range)
    if callback.message:
        await callback.message.answer(
            "📥 <b>رفع ملف أرقام</b>\n\n"
            "• أرسل ملف <b>Excel (.xlsx)</b> أو <b>CSV</b> من iVASMS مباشرة (هيقرأ كل النطاقات والأرقام تلقائياً).\n"
            "• أو اكتب <b>اسم النطاق</b> أولاً لرفع ملف <code>.txt</code>.\n"
            "• أو اكتب <code>إلغاء</code> للرجوع.",
            parse_mode="HTML",
        )
    await callback.answer()


@router.message(AdminStates.waiting_combo_range)
async def msg_combo_range(message: Message, bot: Bot, db: Database, state: FSMContext) -> None:
    if message.document:
        fname = (message.document.file_name or "").lower()
        if fname.endswith((".xlsx", ".csv")):
            file_info = await bot.get_file(message.document.file_id)
            buf = io.BytesIO()
            await bot.download_file(file_info.file_path, buf)  # type: ignore[arg-type]
            items = _parse_spreadsheet_bytes(fname, buf.getvalue())
            if not items:
                await message.answer("❌ لم يتم العثور على أرقام صالحة في الملف.")
                return
            added = await db.add_bulk_numbers(items, is_custom=1)
            await state.clear()
            await dispatch_stock_alerts(bot, db)
            ranges_count = len({it["range_name"] for it in items})
            first_range = items[0]["range_name"]
            await publish_stock_announcement(
                bot, db, first_range if ranges_count == 1 else f"{first_range} +{ranges_count - 1}", added
            )
            await message.answer(
                f"✅ تم استيراد <b>{added}</b> رقم عبر <b>{ranges_count}</b> نطاق من ملف <code>{message.document.file_name}</code> بنجاح!",
                parse_mode="HTML",
            )
            return

    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.")
        return
    if not text:
        await message.answer("❌ أرسل ملف <code>.xlsx</code> / <code>.csv</code> أو اكتب اسم النطاق لملف <code>.txt</code>.", parse_mode="HTML")
        return
    await state.update_data(combo_range=text)
    await state.set_state(AdminStates.waiting_combo_file)
    await message.answer(
        f"📂 أرسل الآن <b>ملف .txt</b> يحتوي على الأرقام (كل رقم في سطر)، أو الصق الأرقام مباشرة هنا للنطاق <code>{text}</code>:",
        parse_mode="HTML",
    )


@router.message(AdminStates.waiting_combo_file)
async def msg_combo_file(message: Message, bot: Bot, db: Database, state: FSMContext) -> None:
    if message.text and message.text.strip() in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.")
        return

    data = await state.get_data()
    range_name = str(data.get("combo_range", "CUSTOM"))
    raw_text = ""

    if message.document:
        file_info = await bot.get_file(message.document.file_id)
        buf = io.BytesIO()
        await bot.download_file(file_info.file_path, buf)  # type: ignore[arg-type]
        raw_text = buf.getvalue().decode("utf-8", errors="ignore")
    elif message.text:
        raw_text = message.text

    numbers = [line.strip() for line in raw_text.splitlines() if line.strip()]
    if not numbers:
        await message.answer("❌ لم يتم العثور على أرقام صالحة. حاول مرة أخرى أو اكتب <code>إلغاء</code>.", parse_mode="HTML")
        return

    added = await db.add_custom_combo(range_name, numbers)
    await state.clear()
    await dispatch_stock_alerts(bot, db)
    await publish_stock_announcement(bot, db, range_name, added)
    await message.answer(
        f"✅ تم إضافة <b>{added}</b> رقم في النطاق <code>{range_name}</code> بنجاح!",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm:combo_del")
async def cb_combo_del(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    customs = await db.get_custom_ranges()
    if not customs:
        await callback.answer("لا توجد ملفات كومبو مخصصة حالياً.", show_alert=True)
        return
    buttons = [
        [
            InlineKeyboardButton(
                text=f"🗑️ {c['range_name']} ({c['cnt']})",
                callback_data=f"adm:delc:{c['range_name'][:35]}",
            )
        ]
        for c in customs[:15]
    ]
    buttons.append([InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:home")])
    if callback.message:
        await callback.message.edit_text(
            "🗑️ <b>اختر الكومبو المراد حذفه:</b>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:delc:"))
async def cb_combo_del_exec(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    rname = callback.data.split(":", 2)[2]  # type: ignore[union-attr]
    deleted = await db.delete_custom_range(rname)
    await callback.answer(f"تم حذف {deleted} رقم من {rname} ✅", show_alert=True)
    if callback.message:
        await callback.message.edit_text(
            await _admin_home_text(db, config),
            reply_markup=admin_keyboard(await db.is_maintenance()),
            parse_mode="HTML",
        )


# ---------- User Info Lookup & Quick Actions ----------
@router.callback_query(F.data == "adm:user_info")
async def cb_user_info(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_user_lookup)
    if callback.message:
        await callback.message.answer("👤 أرسل <b>ID المستخدم</b> لعرض ملفه والتحكم فيه:", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_user_lookup)
async def msg_user_lookup(message: Message, db: Database, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.")
        return
    if not text.isdigit():
        await message.answer("❌ أرسل ID رقمي صحيح.")
        return

    uid = int(text)
    user = await db.get_user(uid)
    await state.clear()
    if not user:
        await message.answer("❌ المستخدم غير مسجل في البوت.")
        return

    stats = await db.get_user_detailed_stats(uid)
    ban_txt = "🚫 محظور" if user.get("is_banned") else "✅ نشط"
    ban_btn = (
        InlineKeyboardButton(text="✅ فك حظر", callback_data=f"adm:ub:{uid}")
        if user.get("is_banned")
        else InlineKeyboardButton(text="🚫 حظر", callback_data=f"adm:bn:{uid}")
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💵 تعديل الرصيد", callback_data=f"adm:bal:{uid}"),
                InlineKeyboardButton(text="🎟 +1 تذكرة", callback_data=f"adm:tkt:{uid}"),
            ],
            [
                ban_btn,
                InlineKeyboardButton(text="📨 إرسال رسالة", callback_data=f"adm:msg:{uid}"),
            ],
        ]
    )
    await message.answer(
        f"👤 <b>ملف المستخدم:</b>\n\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"📛 الاسم: {user['full_name']} (@{user['username'] or '—'})\n"
        f"📡 الحالة: <b>{ban_txt}</b> | 🌐 اللغة: <b>{user.get('lang', 'ar')}</b>\n"
        f"💰 الرصيد: <b>{user['balance']:.2f}$</b> | 🎟 التذاكر: <b>{user.get('tickets', 0)}</b>\n"
        f"✅ الطلبات الناجحة: <b>{stats['completed_orders']}</b> | 👥 الإحالات: <b>{user.get('referrals_count', 0)}</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("adm:bal:"))
async def cb_adm_bal(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    uid = int(callback.data.split(":", 2)[2])  # type: ignore[union-attr]
    await state.set_state(AdminStates.waiting_add_balance)
    await state.update_data(target_uid=uid)
    if callback.message:
        await callback.message.answer(
            f"💵 أرسل المبلغ لإضافته لـ <code>{uid}</code> (مثال: <code>5</code> أو <code>-2</code> للخصم):",
            parse_mode="HTML",
        )
    await callback.answer()


@router.message(AdminStates.waiting_add_balance)
async def msg_adm_bal(message: Message, db: Database, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.")
        return
    try:
        amount = float(text)
    except ValueError:
        await message.answer("❌ أدخل رقماً صحيحاً.")
        return
    uid = int((await state.get_data())["target_uid"])
    await state.clear()
    new_bal = await db.add_balance(uid, amount)
    await message.answer(f"✅ تم تحديث رصيد <code>{uid}</code> إلى <b>{new_bal:.2f}$</b>", parse_mode="HTML")


@router.callback_query(F.data.startswith("adm:tkt:"))
async def cb_adm_tkt(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    uid = int(callback.data.split(":", 2)[2])  # type: ignore[union-attr]
    new_t = await db.add_tickets(uid, 1)
    await callback.answer(f"✅ أصبح لديه {new_t} تذكرة", show_alert=True)


@router.callback_query(F.data.startswith("adm:bn:"))
async def cb_adm_ban(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    uid = int(callback.data.split(":", 2)[2])  # type: ignore[union-attr]
    await db.set_banned(uid, True)
    await callback.answer("🚫 تم حظر المستخدم", show_alert=True)


@router.callback_query(F.data.startswith("adm:ub:"))
async def cb_adm_unban(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    uid = int(callback.data.split(":", 2)[2])  # type: ignore[union-attr]
    await db.set_banned(uid, False)
    await callback.answer("✅ تم فك الحظر", show_alert=True)


# ---------- Direct Message & Broadcast ----------
@router.callback_query(F.data == "adm:dm_user")
async def cb_dm_prompt(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_direct_msg)
    await state.update_data(target_uid=None)
    if callback.message:
        await callback.message.answer(
            "📨 أرسل الرسالة بالشكل: <code>USER_ID الرسالة</code>", parse_mode="HTML"
        )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:msg:"))
async def cb_dm_target(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    uid = int(callback.data.split(":", 2)[2])  # type: ignore[union-attr]
    await state.set_state(AdminStates.waiting_direct_msg)
    await state.update_data(target_uid=uid)
    if callback.message:
        await callback.message.answer(f"📨 اكتب رسالتك للمستخدم <code>{uid}</code>:", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_direct_msg)
async def msg_dm_send(message: Message, bot: Bot, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.")
        return
    data = await state.get_data()
    uid = data.get("target_uid")
    body = text
    if not uid:
        parts = text.split(" ", 1)
        if len(parts) != 2 or not parts[0].isdigit():
            await message.answer("❌ الصيغة: <code>USER_ID الرسالة</code>", parse_mode="HTML")
            return
        uid, body = int(parts[0]), parts[1]
    await state.clear()
    try:
        await bot.send_message(int(uid), f"📩 <b>رسالة من الإدارة:</b>\n\n{body}", parse_mode="HTML")
        await message.answer("✅ تم إرسال الرسالة بنجاح.")
    except Exception as e:
        await message.answer(f"❌ فشل الإرسال: {e}")


@router.callback_query(F.data == "adm:broadcast")
async def cb_broadcast_prompt(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_broadcast_all)
    if callback.message:
        await callback.message.answer("📢 أرسل نص الإذاعة لجميع المستخدمين (أو اكتب <code>إلغاء</code>):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_broadcast_all)
async def msg_broadcast_exec(message: Message, db: Database, bot: Bot, state: FSMContext) -> None:
    text = (message.text or "").strip()
    await state.clear()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await message.answer("تم الإلغاء.")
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


# ---------- Notification Channels & Admins Management ----------
@router.callback_query(F.data == "adm:channels")
async def cb_channels_menu(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    act_ch = await db.get_activations_channel() or "غير محدد"
    log_ch = await db.get_admin_log_channel() or "غير محدد"
    sub_ch = ", ".join(await db.get_required_channels()) or "غير مفعّل"
    pub = "✅ مفعل" if await db.is_publish_activations() else "❌ معطل"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"نشر التفعيلات: {pub}", callback_data="adm:toggle_pub")],
            [
                InlineKeyboardButton(text="📣 تغيير قناة التفعيلات", callback_data="adm:set_act_ch"),
                InlineKeyboardButton(text="📥 تغيير قناة اللوج", callback_data="adm:set_log_ch"),
            ],
            [InlineKeyboardButton(text="🔗 تعديل الاشتراك الإجباري", callback_data="adm:set_sub_ch")],
            [InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:home")],
        ]
    )
    if callback.message:
        await callback.message.edit_text(
            "📢 <b>إدارة قنوات الإشعارات والاشتراك</b>\n\n"
            f"📣 <b>قناة التفعيلات:</b> <code>{act_ch}</code>\n"
            f"📥 <b>قناة لوج الأدمن:</b> <code>{log_ch}</code>\n"
            f"🔗 <b>الاشتراك الإجباري:</b> <code>{sub_ch}</code>\n\n"
            "⚠️ <i>تأكد أن البوت مشرف (Admin) في القنوات المختارة.</i>",
            reply_markup=kb,
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data == "adm:toggle_pub")
async def cb_toggle_pub(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    new_val = "0" if await db.is_publish_activations() else "1"
    await db.set_setting("publish_activations", new_val)
    await cb_channels_menu(callback, config, db)


@router.callback_query(F.data == "adm:set_act_ch")
async def cb_set_act_ch(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_act_channel)
    if callback.message:
        await callback.message.answer("📣 أرسل معرف قناة التفعيلات (مثال: <code>@hhhhhhhhhhhhhxd</code> أو <code>off</code>):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_act_channel)
async def msg_set_act_ch(message: Message, db: Database, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    await state.clear()
    val = "" if raw.lower() == "off" else raw
    await db.set_setting("activations_channel", val)
    await message.answer(f"✅ تم تحديث قناة التفعيلات إلى: <code>{val or 'معطل'}</code>", parse_mode="HTML")


@router.callback_query(F.data == "adm:set_log_ch")
async def cb_set_log_ch(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_log_channel)
    if callback.message:
        await callback.message.answer("📥 أرسل معرف/ID قناة لوج الأدمن (أو <code>off</code> لإيقافها):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_log_channel)
async def msg_set_log_ch(message: Message, db: Database, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    await state.clear()
    val = "" if raw.lower() == "off" else raw
    await db.set_setting("admin_log_channel", val)
    await message.answer(f"✅ تم تحديث قناة اللوج إلى: <code>{val or 'معطل'}</code>", parse_mode="HTML")


@router.callback_query(F.data == "adm:set_sub_ch")
async def cb_set_sub_ch(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_sub_channels)
    if callback.message:
        await callback.message.answer("🔗 أرسل قنوات الاشتراك الإجباري مفصولة بفاصلة (مثال: <code>@hhhhhhhhhhhhhxd</code> أو <code>off</code>):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_sub_channels)
async def msg_set_sub_ch(message: Message, db: Database, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    await state.clear()
    val = "" if raw.lower() == "off" else raw
    await db.set_setting("required_channels", val)
    await message.answer(f"✅ تم تحديث الاشتراك الإجباري: <code>{val or 'معطل'}</code>", parse_mode="HTML")


@router.callback_query(F.data == "adm:admins")
async def cb_admins_menu(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    dyn = await db.get_admins()
    base_txt = ", ".join(str(x) for x in config.admin_ids) or "—"
    dyn_txt = ", ".join(str(x) for x in dyn) or "لا يوجد"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ إضافة أدمن", callback_data="adm:add_adm"),
                InlineKeyboardButton(text="➖ إزالة أدمن", callback_data="adm:rem_adm"),
            ],
            [InlineKeyboardButton(text="🔙 رجوع", callback_data="adm:home")],
        ]
    )
    if callback.message:
        await callback.message.edit_text(
            f"👮 <b>إدارة الأدمنية</b>\n\n"
            f"🔑 الأساسيين (.env): <code>{base_txt}</code>\n"
            f"➕ المضافين من البوت: <code>{dyn_txt}</code>",
            reply_markup=kb,
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data == "adm:add_adm")
async def cb_add_adm(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_add_admin)
    if callback.message:
        await callback.message.answer("➕ أرسل <b>ID المستخدم</b> المراد ترقيته لأدمن:", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_add_admin)
async def msg_add_adm(message: Message, db: Database, state: FSMContext) -> None:
    text = (message.text or "").strip()
    await state.clear()
    if not text.isdigit():
        await message.answer("❌ أرسل ID رقمي صحيح.")
        return
    await db.add_admin(int(text))
    await message.answer(f"✅ تم ترقية <code>{text}</code> لأدمن.", parse_mode="HTML")


@router.callback_query(F.data == "adm:rem_adm")
async def cb_rem_adm(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_remove_admin)
    if callback.message:
        await callback.message.answer("➖ أرسل <b>ID الأدمن</b> المراد إزالته:", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_remove_admin)
async def msg_rem_adm(message: Message, db: Database, state: FSMContext) -> None:
    text = (message.text or "").strip()
    await state.clear()
    if not text.isdigit():
        await message.answer("❌ أرسل ID رقمي صحيح.")
        return
    ok = await db.remove_admin(int(text))
    await message.answer("✅ تم إزالة الأدمن." if ok else "❌ غير موجود في قائمة الأدمنية المضافين.")


# ---------- Stats, Full Report, Voucher, Default Price ----------
@router.callback_query(F.data == "adm:bot_stats")
async def cb_bot_stats(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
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
async def cb_iva_stats(callback: CallbackQuery, config: Config, db: Database, client: IvasmsClient) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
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


@router.callback_query(F.data == "adm:full_report")
async def cb_full_report(callback: CallbackQuery, config: Config, db: Database) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await callback.answer("جاري تجهيز التقرير...")
    stats = await db.get_bot_stats()
    ranges = await db.get_available_ranges()
    lines = [
        f"FULL BOT REPORT - {datetime.now(timezone.utc).isoformat()}",
        f"Developer: {config.developer_name}",
        f"Users: {stats['users']}",
        f"Total User Balances: {stats['total_balance']:.2f}$",
        f"Cached Numbers: {stats['numbers']}",
        f"Active Orders: {stats['active_orders']}",
        f"Completed Orders: {stats['completed_orders']}",
        "",
        "--- Available Ranges ---",
    ]
    for r in ranges:
        sr = f"{r['success_rate']}%" if r.get("success_rate") is not None else "N/A"
        lines.append(f"{r['range_name']} | avail={r['available_count']} | price={r['price']:.2f}$ | success={sr}")

    doc = BufferedInputFile("\n".join(lines).encode("utf-8"), filename="bot_report.txt")
    if callback.message:
        await callback.message.answer_document(doc, caption="📄 تقرير البوت الشامل")


@router.callback_query(F.data == "adm:genkey")
async def cb_genkey_prompt(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_voucher_params)
    if callback.message:
        await callback.message.answer("🎫 أرسل قيمة الكود وعدد الاستخدامات (مثال: <code>5 10</code>):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_voucher_params)
async def msg_genkey_exec(message: Message, db: Database, state: FSMContext) -> None:
    parts = (message.text or "").split()
    await state.clear()
    try:
        amount = float(parts[0])
        uses = int(parts[1]) if len(parts) > 1 else 1
        if amount <= 0 or uses <= 0:
            raise ValueError
    except Exception:
        await message.answer("❌ صيغة غير صحيحة. مثال: <code>5 10</code>", parse_mode="HTML")
        return
    code = await db.create_voucher(amount=amount, max_uses=uses)
    await message.answer(
        f"🎫 <b>تم إنشاء كود شحن:</b>\n🔑 <code>{code}</code>\n💵 {amount:.2f}$ | 👥 {uses} استخدام",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm:setprice")
async def cb_setprice_prompt(callback: CallbackQuery, config: Config, db: Database, state: FSMContext) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        return
    await state.set_state(AdminStates.waiting_default_price)
    if callback.message:
        await callback.message.answer("💲 أرسل السعر الافتراضي الجديد للرقم (مثال: <code>1.5</code>):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_default_price)
async def msg_setprice_exec(message: Message, db: Database, state: FSMContext) -> None:
    await state.clear()
    try:
        price = float((message.text or "").strip())
        if price < 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ أدخل سعراً صحيحاً.")
        return
    await db.set_number_price(price)
    await message.answer(f"✅ تم تعيين السعر الافتراضي إلى <b>{price:.2f}$</b>", parse_mode="HTML")


@router.callback_query(F.data.startswith("adm:w_ok:"))
async def cb_withdraw_approve(
    callback: CallbackQuery, config: Config, db: Database, bot: Bot
) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    wid = int(callback.data.split(":", 2)[2])  # type: ignore[union-attr]
    w = await db.process_withdrawal(wid, approve=True)
    if not w:
        await callback.answer("الطلب تمت معالجته بالفعل.", show_alert=True)
        return
    if callback.message:
        await callback.message.edit_text(
            f"✅ <b>تمت الموافقة على طلب السحب #{wid}</b>\n"
            f"👤 المستخدم: <code>{w['user_id']}</code> | 💵 {w['amount']:.2f}$",
            parse_mode="HTML",
        )
    try:
        await bot.send_message(
            int(w["user_id"]),
            f"✅ <b>تمت الموافقة على طلب السحب #{wid}!</b>\n"
            f"💵 المبلغ: <b>{w['amount']:.2f}$</b>\n"
            f"💳 الوسيلة: {w['method']}\n"
            f"تم التحويل إلى: <code>{w['wallet']}</code>",
            parse_mode="HTML",
        )
    except Exception:
        pass
    await callback.answer("تمت الموافقة ✅")


@router.callback_query(F.data.startswith("adm:w_no:"))
async def cb_withdraw_reject(
    callback: CallbackQuery, config: Config, db: Database, bot: Bot
) -> None:
    if not await db.is_admin(callback.from_user.id, config.admin_ids):
        await callback.answer("غير مصرح", show_alert=True)
        return
    wid = int(callback.data.split(":", 2)[2])  # type: ignore[union-attr]
    w = await db.process_withdrawal(wid, approve=False)
    if not w:
        await callback.answer("الطلب تمت معالجته بالفعل.", show_alert=True)
        return
    if callback.message:
        await callback.message.edit_text(
            f"❌ <b>تم رفض طلب السحب #{wid} وإرجاع الرصيد</b>\n"
            f"👤 المستخدم: <code>{w['user_id']}</code> | 💵 {w['amount']:.2f}$",
            parse_mode="HTML",
        )
    try:
        await bot.send_message(
            int(w["user_id"]),
            f"❌ <b>تم رفض طلب السحب #{wid}.</b>\n"
            f"تم استرداد <b>{w['amount']:.2f}$</b> إلى رصيدك في البوت.",
            parse_mode="HTML",
        )
    except Exception:
        pass
    await callback.answer("تم الرفض والاسترداد ✅")


# ---------- Legacy Slash Commands (kept for convenience) ----------
@router.message(Command("addbal"))
async def cmd_add_balance(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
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
    if not await db.get_user(target_id):
        await message.answer("❌ المستخدم غير مسجل في البوت بعد.")
        return
    new_bal = await db.add_balance(target_id, amount)
    await message.answer(
        f"✅ تم تحديث رصيد <code>{target_id}</code> — الرصيد الجديد: <b>{new_bal:.2f}$</b>",
        parse_mode="HTML",
    )


@router.message(Command("giveticket"))
async def cmd_give_ticket(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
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
    if not await db.get_user(target_id):
        await message.answer("❌ المستخدم غير مسجل في البوت بعد.")
        return
    new_t = await db.add_tickets(target_id, count)
    await message.answer(f"🎟 تذاكر <code>{target_id}</code> الحالية: <b>{new_t}</b>", parse_mode="HTML")


@router.message(Command("genkey"))
async def cmd_genkey(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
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
        f"🎫 الكود: <code>{code}</code>\n💵 {amount:.2f}$ | 👥 {uses} استخدام", parse_mode="HTML"
    )


@router.message(Command("setprice"))
async def cmd_set_price(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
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
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    raw = (message.text or "").partition(" ")[2].strip()
    parts = raw.rsplit(" ", 1)
    if len(parts) != 2:
        await message.answer(
            "الاستخدام: <code>/setrangeprice MOZAMBIQUE 2950 2.5</code> أو <code>off</code>",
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
    await message.answer(f"✅ تم تعيين سعر <code>{range_name}</code> إلى <b>{price:.2f}$</b>", parse_mode="HTML")


@router.message(Command("maintenance"))
async def cmd_maintenance(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    arg = (message.text or "").partition(" ")[2].strip().lower()
    if arg not in ("on", "off"):
        await message.answer("الاستخدام: <code>/maintenance on</code> أو <code>off</code>", parse_mode="HTML")
        return
    await db.set_setting("maintenance_mode", "1" if arg == "on" else "0")
    await message.answer("🛠 وضع الصيانة: " + ("مفعل" if arg == "on" else "متوقف"))


@router.message(Command("resetburn"))
async def cmd_reset_burn(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    cleared = await db.reset_all_burn_guard()
    await message.answer(f"✅ تم تصفير الحظر لـ <b>{cleared}</b> رقم.", parse_mode="HTML")


@router.message(Command("setmedia"))
async def cmd_set_media(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    valid_sections = ("welcome", "buy", "box", "vip", "support")
    parts = (message.text or "").split()
    if len(parts) < 2 or parts[1].lower() not in valid_sections:
        await message.answer(
            "🖼 رد (Reply) على صورة/فيديو/GIF بالأمر:\n"
            "<code>/setmedia welcome</code>\n"
            f"الأقسام: <code>{', '.join(valid_sections)}</code>",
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
        await message.answer("❌ يرجى الرد على صورة أو فيديو أو GIF.")
        return
    if rep.video:
        val = f"video:{rep.video.file_id}"
    elif rep.animation:
        val = f"animation:{rep.animation.file_id}"
    elif rep.photo:
        val = f"photo:{rep.photo[-1].file_id}"
    else:
        await message.answer("❌ الرسالة لا تحتوي على ميديا مدعومة.")
        return
    await db.set_setting(f"media_{section}", val)
    await message.answer(f"✅ تم حفظ الميديا الجديدة لقسم <code>{section}</code>!", parse_mode="HTML")


@router.message(Command("setref"))
async def cmd_set_ref(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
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
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("الاستخدام: <code>/setbonus 0.10</code>", parse_mode="HTML")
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
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    raw = (message.text or "").partition(" ")[2].strip()
    if not raw:
        await message.answer("الاستخدام: <code>/setchannels @ch1,@ch2</code> أو <code>off</code>", parse_mode="HTML")
        return
    val = "" if raw.lower() == "off" else raw
    await db.set_setting("required_channels", val)
    await message.answer("✅ تم تحديث قنوات الاشتراك الإجباري.")


@router.message(Command("setsupport"))
async def cmd_set_support(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    raw = (message.text or "").partition(" ")[2].strip()
    await db.set_setting("support_username", "" if raw.lower() == "off" else raw)
    await message.answer("✅ تم تحديث حساب الدعم الفني.")


@router.message(Command("ban"))
async def cmd_ban(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("الاستخدام: <code>/ban USER_ID</code>", parse_mode="HTML")
        return
    ok = await db.set_banned(int(parts[1]), True)
    await message.answer("✅ تم حظر المستخدم." if ok else "❌ المستخدم غير موجود.")


@router.message(Command("unban"))
async def cmd_unban(message: Message, config: Config, db: Database) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("الاستخدام: <code>/unban USER_ID</code>", parse_mode="HTML")
        return
    ok = await db.set_banned(int(parts[1]), False)
    await message.answer("✅ تم فك حظر المستخدم." if ok else "❌ المستخدم غير موجود.")


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, config: Config, db: Database, bot: Bot) -> None:
    if not await db.is_admin(message.from_user.id if message.from_user else None, config.admin_ids):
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
