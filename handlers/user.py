import hashlib
import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from config import Config
from database import Database
from otp_utils import get_country_flag

logger = logging.getLogger(__name__)
router = Router()

RANGES_PER_PAGE = 8

SERVICES: dict[str, str] = {
    "wa": "🟢 واتساب",
    "tg": "🔵 تليجرام",
    "fb": "📘 فيسبوك",
    "ig": "📸 إنستجرام",
    "gg": "🔍 جوجل",
    "tt": "🎵 تيك توك",
    "all": "🌐 أي تطبيق",
}


class UserStates(StatesGroup):
    waiting_search_query = State()
    waiting_voucher_code = State()
    waiting_transfer_id = State()
    waiting_transfer_amount = State()


def _range_id(range_name: str) -> str:
    return hashlib.md5(range_name.encode("utf-8")).hexdigest()[:12]


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 طلب رقم جديد"), KeyboardButton(text="💰 رصيدي")],
            [KeyboardButton(text="🎁 الهدية اليومية"), KeyboardButton(text="👥 دعوة الأصدقاء")],
            [KeyboardButton(text="🎫 كود شحن"), KeyboardButton(text="💸 تحويل رصيد")],
            [KeyboardButton(text="📋 طلباتي"), KeyboardButton(text="💳 شحن / دعم")],
        ],
        resize_keyboard=True,
    )


def build_services_keyboard() -> InlineKeyboardMarkup:
    items = list(SERVICES.items())
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(items), 2):
        row = [
            InlineKeyboardButton(text=label, callback_data=f"srv:{code}")
            for code, label in items[i : i + 2]
        ]
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_ranges_keyboard(
    ranges: list[dict[str, Any]],
    page: int,
    price: float,
    service_code: str,
    search_query: str = "",
) -> InlineKeyboardMarkup:
    total_pages = max(1, (len(ranges) + RANGES_PER_PAGE - 1) // RANGES_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    slice_items = ranges[page * RANGES_PER_PAGE : (page + 1) * RANGES_PER_PAGE]

    buttons: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🔍 بحث عن دولة / نطاق", callback_data=f"srch:{service_code}")]
    ]
    for item in slice_items:
        rname = item["range_name"]
        count = item["available_count"]
        flag = get_country_flag(rname)
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"{flag} {rname} ({count}) - {price:.2f}$",
                    callback_data=f"pick:{service_code}:{_range_id(rname)}",
                )
            ]
        )

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(
                text="⬅️ السابق", callback_data=f"rpage:{service_code}:{page - 1}:{search_query[:20]}"
            )
        )
    nav_row.append(InlineKeyboardButton(text=f"📄 {page + 1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_row.append(
            InlineKeyboardButton(
                text="التالي ➡️", callback_data=f"rpage:{service_code}:{page + 1}:{search_query[:20]}"
            )
        )
    if nav_row:
        buttons.append(nav_row)

    buttons.append([InlineKeyboardButton(text="🔙 رجوع للتطبيقات", callback_data="back_srv")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def _get_missing_channels(
    bot: Bot, db: Database, user_id: int, config: Config
) -> list[str]:
    if user_id in config.admin_ids:
        return []
    channels = await db.get_required_channels()
    missing: list[str] = []
    for ch in channels:
        chat_ref = ch if ch.startswith("@") or ch.lstrip("-").isdigit() else f"@{ch}"
        try:
            member = await bot.get_chat_member(chat_id=chat_ref, user_id=user_id)
            if member.status in ("left", "kicked"):
                missing.append(chat_ref)
        except Exception as e:
            logger.warning("Failed checking membership for %s: %s", chat_ref, e)
    return missing


def _forced_sub_keyboard(channels: list[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for ch in channels:
        clean = ch.lstrip("@")
        url = f"https://t.me/{clean}" if not ch.lstrip("-").isdigit() else "https://t.me/"
        rows.append([InlineKeyboardButton(text=f"📢 اشترك في {ch}", url=url)])
    rows.append([InlineKeyboardButton(text="🔄 تحقق من الاشتراك", callback_data="check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _ensure_access(
    message: Message, bot: Bot, db: Database, config: Config
) -> dict[str, Any] | None:
    if not message.from_user:
        return None
    user, _ = await db.upsert_user(
        user_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
    )
    if user.get("is_banned"):
        await message.answer("🚫 حسابك محظور من استخدام البوت.")
        return None

    missing = await _get_missing_channels(bot, db, user["user_id"], config)
    if missing:
        await message.answer(
            "⚠️ <b>عذراً، يجب الاشتراك في القنوات التالية أولاً لاستخدام البوت:</b>",
            reply_markup=_forced_sub_keyboard(missing),
            parse_mode="HTML",
        )
        return None
    return user


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    bot: Bot,
    db: Database,
    config: Config,
    state: FSMContext,
) -> None:
    await state.clear()
    if not message.from_user:
        return

    user, is_new = await db.upsert_user(
        user_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
    )
    if user.get("is_banned"):
        await message.answer("🚫 حسابك محظور من استخدام البوت.")
        return

    # Handle referral deep link: /start ref_12345
    if is_new and command.args and command.args.startswith("ref_"):
        ref_raw = command.args[4:]
        if ref_raw.isdigit():
            ref_id = int(ref_raw)
            reward = await db.get_referral_reward()
            if reward > 0 and await db.apply_referral(user["user_id"], ref_id, reward):
                try:
                    await bot.send_message(
                        ref_id,
                        f"🎉 <b>إحالة جديدة!</b>\n"
                        f"انضم مستخدم جديد عبر رابطك وحصلت على <b>+{reward:.2f}$</b> مكافأة.",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

    missing = await _get_missing_channels(bot, db, user["user_id"], config)
    if missing:
        await message.answer(
            "⚠️ <b>أهلاً بك!</b>\nيجب الاشتراك في القنوات التالية أولاً لتفعيل البوت:",
            reply_markup=_forced_sub_keyboard(missing),
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"أهلاً بك يا <b>{user['full_name']}</b> في بوت الأرقام الافتراضية 📱\n\n"
        f"🆔 معرفك: <code>{user['user_id']}</code>\n"
        f"💰 رصيدك الحالي: <b>{user['balance']:.2f}$</b>\n\n"
        f"✨ اختر من القائمة بالأسفل لطلب رقم، الحصول على هدية يومية، أو دعوة أصدقائك.",
        reply_markup=main_menu_keyboard(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(callback: CallbackQuery, bot: Bot, db: Database, config: Config) -> None:
    if not callback.from_user:
        return
    missing = await _get_missing_channels(bot, db, callback.from_user.id, config)
    if missing:
        await callback.answer("❌ لم تشترك في جميع القنوات بعد!", show_alert=True)
        return
    if callback.message:
        await callback.message.delete()
        await callback.message.answer(
            "✅ <b>تم التحقق من الاشتراك بنجاح!</b>\nيمكنك الآن استخدام البوت.",
            reply_markup=main_menu_keyboard(),
            parse_mode="HTML",
        )
    await callback.answer("تم التفعيل ✅")


@router.message(F.text == "💰 رصيدي")
async def show_balance(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return
    await message.answer(
        f"💰 <b>رصيدك الحالي:</b> {user['balance']:.2f}$\n"
        f"👥 <b>عدد إحالاتك:</b> {user.get('referrals_count', 0)}\n"
        f"🆔 <b>معرف حسابك للشحن:</b> <code>{user['user_id']}</code>",
        parse_mode="HTML",
    )


@router.message(F.text == "🎁 الهدية اليومية")
async def daily_bonus_handler(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    bonus = await db.get_daily_bonus()
    if bonus <= 0:
        await message.answer("⚠️ الهدية اليومية متوقفة حالياً من الإدارة.")
        return

    ok, remaining = await db.claim_daily_bonus(user["user_id"], bonus)
    if ok:
        updated = await db.get_user(user["user_id"])
        bal = float(updated["balance"]) if updated else bonus
        await message.answer(
            f"🎁 <b>مبروك! حصلت على الهدية اليومية: +{bonus:.2f}$</b>\n"
            f"💰 رصيدك الجديد: <b>{bal:.2f}$</b>",
            parse_mode="HTML",
        )
    else:
        hours = remaining // 3600
        mins = (remaining % 3600) // 60
        await message.answer(
            f"⏳ لقد حصلت على هديتك اليوم بالفعل.\n"
            f"حاول مرة أخرى بعد <b>{hours} ساعة و {mins} دقيقة</b>.",
            parse_mode="HTML",
        )


@router.message(F.text == "👥 دعوة الأصدقاء")
async def referral_handler(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    me = await bot.get_me()
    reward = await db.get_referral_reward()
    link = f"https://t.me/{me.username}?start=ref_{user['user_id']}"
    await message.answer(
        f"👥 <b>نظام دعوة الأصدقاء (الإحالات)</b>\n\n"
        f"🔗 <b>رابط الدعوة الخاص بك:</b>\n<code>{link}</code>\n\n"
        f"💵 <b>مكافأتك لكل صديق جديد:</b> {reward:.2f}$\n"
        f"📊 <b>إجمالي دعواتك:</b> {user.get('referrals_count', 0)} صديق",
        parse_mode="HTML",
    )


@router.message(F.text == "💳 شحن / دعم")
async def support_handler(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    support = await db.get_support_username()
    support_line = f"📞 <b>للتواصل والشحن:</b> {support}\n" if support else ""
    await message.answer(
        f"💳 <b>شحن الرصيد والدعم الفني</b>\n\n"
        f"🆔 <b>معرف حسابك (ID):</b> <code>{user['user_id']}</code>\n"
        f"💰 <b>رصيدك الحالي:</b> {user['balance']:.2f}$\n"
        f"{support_line}\n"
        f"ℹ️ <b>طريقة الاستخدام:</b>\n"
        f"1️⃣ اختر <b>📱 طلب رقم جديد</b> ← التطبيق ← الدولة.\n"
        f"2️⃣ استلم الرقم واستخدمه، وسيصلك الكود خلال {config.otp_timeout_minutes} دقائق.\n"
        f"3️⃣ إذا لم يصلك الكود يمكنك <b>تغيير الرقم</b> أو <b>إلغاء الطلب</b> بدون خصم أي رصيد.",
        parse_mode="HTML",
    )


@router.message(F.text == "📋 طلباتي")
async def show_orders(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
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
            f"• <b>#{o['id']}</b> [{o.get('service', 'عام')}] | <code>{o['number']}</code> ({o['range_name']})\n"
            f"  الحالة: {st}{otp_txt}"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


# ---------- Gift Voucher Redemption ----------
@router.message(F.text == "🎫 كود شحن")
async def voucher_prompt(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return
    await state.set_state(UserStates.waiting_voucher_code)
    await message.answer(
        "🎫 أرسل الآن <b>كود الشحن / الهدية</b> (أو أرسل <code>إلغاء</code> للرجوع):",
        parse_mode="HTML",
    )


@router.message(UserStates.waiting_voucher_code)
async def voucher_process(message: Message, db: Database, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.", reply_markup=main_menu_keyboard())
        return
    if not message.from_user:
        return

    ok, msg, amount = await db.redeem_voucher(message.from_user.id, text)
    await state.clear()
    if ok:
        user = await db.get_user(message.from_user.id)
        bal = float(user["balance"]) if user else amount
        await message.answer(
            f"{msg}\n💵 المبلغ المضاف: <b>+{amount:.2f}$</b>\n💰 رصيدك الحالي: <b>{bal:.2f}$</b>",
            reply_markup=main_menu_keyboard(),
            parse_mode="HTML",
        )
    else:
        await message.answer(msg, reply_markup=main_menu_keyboard())


# ---------- Balance Transfer ----------
@router.message(F.text == "💸 تحويل رصيد")
async def transfer_prompt(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return
    await state.set_state(UserStates.waiting_transfer_id)
    await message.answer(
        f"💸 <b>تحويل رصيد لمستخدم آخر</b>\n"
        f"رصيدك الحالي: <b>{user['balance']:.2f}$</b>\n\n"
        f"أرسل الآن <b>معرف المستخدم (ID)</b> الذي تريد التحويل له (أو اكتب <code>إلغاء</code>):",
        parse_mode="HTML",
    )


@router.message(UserStates.waiting_transfer_id)
async def transfer_target(message: Message, db: Database, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.", reply_markup=main_menu_keyboard())
        return
    if not text.isdigit():
        await message.answer("❌ يرجى إرسال ID رقمي صحيح.")
        return

    target_id = int(text)
    if not await db.get_user(target_id):
        await message.answer("❌ هذا المستخدم غير مسجل في البوت.")
        return

    await state.update_data(target_id=target_id)
    await state.set_state(UserStates.waiting_transfer_amount)
    await message.answer("💵 أرسل الآن <b>المبلغ</b> المراد تحويله:", parse_mode="HTML")


@router.message(UserStates.waiting_transfer_amount)
async def transfer_amount(
    message: Message, bot: Bot, db: Database, state: FSMContext
) -> None:
    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.", reply_markup=main_menu_keyboard())
        return
    try:
        amount = float(text)
    except ValueError:
        await message.answer("❌ أدخل رقماً صحيحاً للمبلغ.")
        return

    data = await state.get_data()
    target_id = int(data["target_id"])
    await state.clear()

    if not message.from_user:
        return
    ok, msg = await db.transfer_balance(message.from_user.id, target_id, amount)
    await message.answer(msg, reply_markup=main_menu_keyboard())
    if ok:
        try:
            await bot.send_message(
                target_id,
                f"💸 <b>وصلك تحويل رصيد!</b>\n"
                f"المبلغ: <b>+{amount:.2f}$</b>\n"
                f"من المستخدم: <code>{message.from_user.id}</code>",
                parse_mode="HTML",
            )
        except Exception:
            pass


# ---------- Order Flow: Service -> Country/Range -> Number ----------
@router.message(F.text == "📱 طلب رقم جديد")
async def start_order_flow(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    ranges = await db.get_available_ranges()
    if not ranges:
        await message.answer(
            "⚠️ لا توجد أرقام متاحة حالياً.\n"
            "لو أنت الأدمن، استخدم /admin واضغط على مزامنة الأرقام."
        )
        return

    await message.answer(
        f"📲 <b>اختر التطبيق المطلوب تفعيله:</b>\n"
        f"💰 رصيدك الحالي: <b>{user['balance']:.2f}$</b>",
        reply_markup=build_services_keyboard(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "back_srv")
async def back_to_services(callback: CallbackQuery) -> None:
    if callback.message:
        await callback.message.edit_text(
            "📲 <b>اختر التطبيق المطلوب تفعيله:</b>",
            reply_markup=build_services_keyboard(),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data.startswith("srv:"))
async def select_service(callback: CallbackQuery, db: Database) -> None:
    service_code = callback.data.split(":", 1)[1]  # type: ignore[union-attr]
    service_label = SERVICES.get(service_code, "🌐 أي تطبيق")
    ranges = await db.get_available_ranges()
    if not ranges:
        await callback.answer("⚠️ لا توجد أرقام متاحة حالياً.", show_alert=True)
        return

    price = await db.get_number_price()
    kb = build_ranges_keyboard(ranges, page=0, price=price, service_code=service_code)
    if callback.message:
        await callback.message.edit_text(
            f"📌 <b>التطبيق:</b> {service_label}\n"
            f"🌍 <b>اختر الدولة / النطاق المطلوب:</b>",
            reply_markup=kb,
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data.startswith("srch:"))
async def search_country_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    service_code = callback.data.split(":", 1)[1]  # type: ignore[union-attr]
    await state.set_state(UserStates.waiting_search_query)
    await state.update_data(service_code=service_code)
    if callback.message:
        await callback.message.answer(
            "🔍 اكتب اسم الدولة أو النطاق بالإنجليزية للبحث (مثال: <code>EGYPT</code> أو <code>MOZAMBIQUE</code>):",
            parse_mode="HTML",
        )
    await callback.answer()


@router.message(UserStates.waiting_search_query)
async def search_country_result(message: Message, db: Database, state: FSMContext) -> None:
    query = (message.text or "").strip()
    data = await state.get_data()
    service_code = str(data.get("service_code", "all"))
    await state.clear()

    ranges = await db.get_available_ranges(query=query)
    if not ranges:
        await message.answer(
            f"❌ لم يتم العثور على نطاقات مطابقة لـ <code>{query}</code>.",
            reply_markup=main_menu_keyboard(),
            parse_mode="HTML",
        )
        return

    price = await db.get_number_price()
    kb = build_ranges_keyboard(
        ranges, page=0, price=price, service_code=service_code, search_query=query
    )
    await message.answer(
        f"🔍 <b>نتائج البحث عن:</b> <code>{query}</code>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("rpage:"))
async def paginate_ranges(callback: CallbackQuery, db: Database) -> None:
    parts = callback.data.split(":", 3)  # type: ignore[union-attr]
    service_code = parts[1]
    page = int(parts[2])
    search_query = parts[3] if len(parts) > 3 else ""

    ranges = await db.get_available_ranges(query=search_query or None)
    if not ranges:
        await callback.answer("لا توجد أرقام متاحة حالياً.", show_alert=True)
        return

    price = await db.get_number_price()
    kb = build_ranges_keyboard(
        ranges, page=page, price=price, service_code=service_code, search_query=search_query
    )
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "noop")
async def noop_callback(callback: CallbackQuery) -> None:
    await callback.answer()


def _order_actions_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 تغيير الرقم", callback_data=f"swap:{order_id}"),
                InlineKeyboardButton(text="❌ إلغاء الطلب", callback_data=f"cancel:{order_id}"),
            ]
        ]
    )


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
            f"❌ رصيدك غير كافٍ! المطلوب {price:.2f}$ ورصيدك {user['balance']:.2f}$",
            show_alert=True,
        )
        return

    _, service_code, target_hash = callback.data.split(":", 2)  # type: ignore[union-attr]
    service_label = SERVICES.get(service_code, "🌐 أي تطبيق")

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
        service=service_label,
    )
    flag = get_country_flag(chosen_range)

    if callback.message:
        await callback.message.answer(
            f"📱 <b>تم حجز الرقم بنجاح! (طلب #{order['id']})</b>\n\n"
            f"📌 <b>التطبيق:</b> {service_label}\n"
            f"{flag} <b>النطاق:</b> {chosen_range}\n"
            f"📞 <b>الرقم (اضغط للنسخ):</b> <code>{order['number']}</code>\n"
            f"💵 <b>السعر عند وصول الكود:</b> {price:.2f}$\n\n"
            f"⏳ في انتظار وصول الكود خلال {config.otp_timeout_minutes} دقائق...",
            reply_markup=_order_actions_keyboard(order["id"]),
            parse_mode="HTML",
        )
    await callback.answer("✅ تم حجز الرقم")


@router.callback_query(F.data.startswith("swap:"))
async def swap_number(callback: CallbackQuery, db: Database, config: Config) -> None:
    if not callback.from_user:
        return
    order_id = int(callback.data.split(":", 1)[1])  # type: ignore[union-attr]
    new_order, err = await db.swap_order_number(
        order_id=order_id,
        user_id=callback.from_user.id,
        timeout_minutes=config.otp_timeout_minutes,
    )
    if not new_order:
        await callback.answer(f"⚠️ {err}", show_alert=True)
        return

    flag = get_country_flag(new_order["range_name"])
    if callback.message:
        await callback.message.edit_text(
            f"🔄 <b>تم تغيير الرقم! (طلب جديد #{new_order['id']})</b>\n\n"
            f"📌 <b>التطبيق:</b> {new_order.get('service', 'عام')}\n"
            f"{flag} <b>النطاق:</b> {new_order['range_name']}\n"
            f"📞 <b>الرقم الجديد:</b> <code>{new_order['number']}</code>\n"
            f"💵 <b>السعر عند وصول الكود:</b> {new_order['price']:.2f}$\n\n"
            f"⏳ في انتظار وصول الكود خلال {config.otp_timeout_minutes} دقائق...",
            reply_markup=_order_actions_keyboard(new_order["id"]),
            parse_mode="HTML",
        )
    await callback.answer("✅ تم تغيير الرقم")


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
            f"❌ <b>تم إلغاء الطلب #{order_id} بنجاح.</b>\nلم يتم خصم أي رصيد.",
            parse_mode="HTML",
        )
    await callback.answer("تم الإلغاء")
