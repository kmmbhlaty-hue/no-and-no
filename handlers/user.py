import hashlib
from typing import Any

from aiogram import F, Router
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup

from config import Config
from database import Database

router = Router()

RANGES_PER_PAGE = 8


def _range_id(range_name: str) -> str:
    return hashlib.md5(range_name.encode("utf-8")).hexdigest()[:12]


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 طلب رقم جديد"), KeyboardButton(text="💰 رصيدي")],
            [KeyboardButton(text="📋 طلباتي"), KeyboardButton(text="ℹ️ مساعدة")],
        ],
        resize_keyboard=True,
    )


def build_ranges_keyboard(ranges: list[dict[str, Any]], page: int, price: float) -> InlineKeyboardMarkup:
    total_pages = max(1, (len(ranges) + RANGES_PER_PAGE - 1) // RANGES_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    slice_items = ranges[page * RANGES_PER_PAGE : (page + 1) * RANGES_PER_PAGE]

    buttons: list[list[InlineKeyboardButton]] = []
    for item in slice_items:
        rname = item["range_name"]
        count = item["available_count"]
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"🌍 {rname} ({count} متاح) - {price:.2f}$",
                    callback_data=f"pick:{_range_id(rname)}",
                )
            ]
        )

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="⬅️ السابق", callback_data=f"rpage:{page - 1}"))
    nav_row.append(InlineKeyboardButton(text=f"📄 {page + 1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="التالي ➡️", callback_data=f"rpage:{page + 1}"))
    if nav_row:
        buttons.append(nav_row)

    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def _ensure_active_user(message: Message, db: Database) -> dict[str, Any] | None:
    if not message.from_user:
        return None
    user = await db.upsert_user(
        user_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
    )
    if user.get("is_banned"):
        await message.answer("🚫 حسابك محظور من استخدام البوت.")
        return None
    return user


@router.message(CommandStart())
async def cmd_start(message: Message, db: Database) -> None:
    user = await _ensure_active_user(message, db)
    if not user:
        return

    await message.answer(
        f"أهلاً بك يا <b>{user['full_name']}</b> في بوت الأرقام الافتراضية 📱\n\n"
        f"🆔 معرفك: <code>{user['user_id']}</code>\n"
        f"💰 رصيدك الحالي: <b>{user['balance']:.2f}</b>\n\n"
        f"استخدم القائمة بالأسفل لطلب رقم واستلام الكود تلقائياً.",
        reply_markup=main_menu_keyboard(),
        parse_mode="HTML",
    )


@router.message(F.text == "💰 رصيدي")
async def show_balance(message: Message, db: Database) -> None:
    user = await _ensure_active_user(message, db)
    if not user:
        return
    await message.answer(
        f"💰 <b>رصيدك الحالي:</b> {user['balance']:.2f}\n"
        f"🆔 <b>معرف حسابك للشحن:</b> <code>{user['user_id']}</code>",
        parse_mode="HTML",
    )


@router.message(F.text == "ℹ️ مساعدة")
async def show_help(message: Message, config: Config) -> None:
    await message.answer(
        "ℹ️ <b>طريقة استخدام البوت:</b>\n"
        "1️⃣ اضغط على <b>📱 طلب رقم جديد</b> واختر الدولة/النطاق.\n"
        "2️⃣ هيظهرلك الرقم فوراً — استخدمه في التطبيق المطلوب.\n"
        f"3️⃣ انتظر وصول الكود (المهلة {config.otp_timeout_minutes} دقائق)، وهيوصلك هنا تلقائياً.\n"
        "4️⃣ لو موصلش كود أو لغيت الطلب، <b>مش هيتخصم منك أي رصيد</b>.",
        parse_mode="HTML",
    )


@router.message(F.text == "📋 طلباتي")
async def show_orders(message: Message, db: Database) -> None:
    user = await _ensure_active_user(message, db)
    if not user:
        return

    orders = await db.get_user_orders(user["user_id"], limit=10)
    if not orders:
        await message.answer("📭 معندكش أي طلبات سابقة حتى الآن.")
        return

    status_map = {
        "active": "⏳ قيد الانتظار",
        "completed": "✅ مكتمل",
        "cancelled": "❌ ملغي",
        "expired": "⏰ منتهي",
    }
    lines = ["📋 <b>آخر 10 طلبات لك:</b>\n"]
    for o in orders:
        st = status_map.get(o["status"], o["status"])
        otp_txt = f" | الكود: <code>{o['otp_code']}</code>" if o.get("otp_code") else ""
        lines.append(
            f"• <b>#{o['id']}</b> | <code>{o['number']}</code> ({o['range_name']})\n"
            f"  الحالة: {st}{otp_txt}"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(F.text == "📱 طلب رقم جديد")
async def list_ranges(message: Message, db: Database) -> None:
    user = await _ensure_active_user(message, db)
    if not user:
        return

    ranges = await db.get_available_ranges()
    if not ranges:
        await message.answer(
            "⚠️ لا توجد أرقام متاحة حالياً.\n"
            "لو أنت الأدمن، استخدم /admin واضغط على مزامنة الأرقام."
        )
        return

    price = await db.get_number_price()
    kb = build_ranges_keyboard(ranges, page=0, price=price)
    await message.answer(
        f"🌍 <b>اختر الدولة / النطاق المطلوب:</b>\n"
        f"💰 رصيدك الحالي: <b>{user['balance']:.2f}</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("rpage:"))
async def paginate_ranges(callback: CallbackQuery, db: Database) -> None:
    page = int(callback.data.split(":", 1)[1])  # type: ignore[union-attr]
    ranges = await db.get_available_ranges()
    if not ranges:
        await callback.answer("لا توجد أرقام متاحة حالياً.", show_alert=True)
        return

    price = await db.get_number_price()
    kb = build_ranges_keyboard(ranges, page=page, price=price)
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "noop")
async def noop_callback(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data.startswith("pick:"))
async def pick_number(callback: CallbackQuery, db: Database, config: Config) -> None:
    if not callback.from_user:
        return

    user = await db.get_user(callback.from_user.id)
    if not user or user.get("is_banned"):
        await callback.answer("غير مصرح لك.", show_alert=True)
        return

    price = await db.get_number_price()
    if float(user["balance"]) < price:
        await callback.answer(
            f"❌ رصيدك غير كافٍ! المطلوب {price:.2f} ورصيدك {user['balance']:.2f}",
            show_alert=True,
        )
        return

    target_hash = callback.data.split(":", 1)[1]  # type: ignore[union-attr]
    ranges = await db.get_available_ranges()
    chosen_range = next((r["range_name"] for r in ranges if _range_id(r["range_name"]) == target_hash), None)
    if not chosen_range:
        await callback.answer("⚠️ هذا النطاق لم يعد متاحاً، حاول التحديث.", show_alert=True)
        return

    number_row = await db.pick_free_number(chosen_range)
    if not number_row:
        await callback.answer("⚠️ نفدت الأرقام المتاحة في هذا النطاق حالياً.", show_alert=True)
        return

    order = await db.create_order(
        user_id=user["user_id"],
        number=number_row["number"],
        range_name=chosen_range,
        price=price,
        timeout_minutes=config.otp_timeout_minutes,
    )

    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ إلغاء الطلب", callback_data=f"cancel:{order['id']}")]
        ]
    )

    if callback.message:
        await callback.message.answer(
            f"📱 <b>تم حجز الرقم بنجاح! (طلب #{order['id']})</b>\n\n"
            f"🌍 <b>النطاق:</b> {chosen_range}\n"
            f"📞 <b>الرقم:</b> <code>{order['number']}</code>\n"
            f"💵 <b>السعر عند وصول الكود:</b> {price:.2f}\n\n"
            f"⏳ في انتظار وصول الكود خلال {config.otp_timeout_minutes} دقائق...\n"
            f"سيتم إرسال الرسالة هنا تلقائياً فور وصولها.",
            reply_markup=cancel_kb,
            parse_mode="HTML",
        )
    await callback.answer("✅ تم حجز الرقم")


@router.callback_query(F.data.startswith("cancel:"))
async def cancel_order(callback: CallbackQuery, db: Database) -> None:
    if not callback.from_user:
        return
    order_id = int(callback.data.split(":", 1)[1])  # type: ignore[union-attr]
    cancelled = await db.cancel_order(order_id, callback.from_user.id)
    if not cancelled:
        await callback.answer("الطلب مكتمل أو ملغي بالفعل.", show_alert=True)
        return

    if callback.message:
        await callback.message.edit_text(
            f"❌ <b>تم إلغاء الطلب #{order_id} بنجاح.</b>\n"
            f"لم يتم خصم أي رصيد.",
            parse_mode="HTML",
        )
    await callback.answer("تم الإلغاء")
