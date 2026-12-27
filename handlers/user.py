import asyncio
import hashlib
import logging
import random
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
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
from database import Database, get_vip_tier
from media_utils import send_section_media
from otp_utils import get_country_flag
from poller import active_order_keyboard, dispatch_stock_alerts, format_active_order_text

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
    waiting_withdraw_amount = State()
    waiting_withdraw_method = State()
    waiting_withdraw_wallet = State()


def _range_id(range_name: str) -> str:
    return hashlib.md5(range_name.encode("utf-8")).hexdigest()[:12]


def main_menu_keyboard(lang: str = "ar") -> ReplyKeyboardMarkup:
    if lang == "en":
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="📱 Buy Number"), KeyboardButton(text="⚡ Quick Buy")],
                [KeyboardButton(text="💰 Profile & VIP"), KeyboardButton(text="🎰 Mystery Box")],
                [KeyboardButton(text="🎁 Daily Bonus"), KeyboardButton(text="👥 Referrals")],
            [KeyboardButton(text="🎫 Redeem Code"), KeyboardButton(text="💸 Transfer")],
            [KeyboardButton(text="🏦 Withdraw"), KeyboardButton(text="📋 My Orders")],
            [KeyboardButton(text="🧾 Transactions"), KeyboardButton(text="🏆 Leaderboard")],
            [KeyboardButton(text="🔔 Stock Alerts"), KeyboardButton(text="💳 Topup / Support")],
            [KeyboardButton(text="🌐 اللغة / Language")],
        ],
        resize_keyboard=True,
    )
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 طلب رقم جديد"), KeyboardButton(text="⚡ شراء سريع")],
            [KeyboardButton(text="💰 حسابي و VIP"), KeyboardButton(text="🎰 صندوق الحظ")],
            [KeyboardButton(text="🎁 الهدية اليومية"), KeyboardButton(text="👥 دعوة الأصدقاء")],
            [KeyboardButton(text="🎫 كود شحن"), KeyboardButton(text="💸 تحويل رصيد")],
            [KeyboardButton(text="🏦 سحب الرصيد"), KeyboardButton(text="📋 طلباتي")],
            [KeyboardButton(text="🧾 سجل المعاملات"), KeyboardButton(text="🏆 المتصدرين")],
            [KeyboardButton(text="🔔 تنبيهات التوفر"), KeyboardButton(text="💳 شحن / دعم")],
            [KeyboardButton(text="🌐 اللغة / Language")],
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


def _format_range_button(item: dict[str, Any], default_price: float) -> str:
    rname = item["range_name"]
    count = item["available_count"]
    price = float(item.get("price", default_price))
    flag = get_country_flag(rname)
    sr = item.get("success_rate")
    avg_sec = item.get("avg_sec")
    badge = ""
    if sr is not None:
        speed = f" ⚡{avg_sec}ث" if avg_sec is not None else ""
        badge = f" 🔥{sr}%{speed}"
    return f"{flag} {rname} ({count}){badge} - {price:.2f}$"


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
        buttons.append(
            [
                InlineKeyboardButton(
                    text=_format_range_button(item, price),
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


def _order_keyboard_with_fav(
    order_id: int, range_name: str, service_code: str = "all"
) -> InlineKeyboardMarkup:
    base = active_order_keyboard(order_id).inline_keyboard
    r_hash = _range_id(range_name)
    base.append(
        [
            InlineKeyboardButton(text="⭐ حفظ كمفضل", callback_data=f"fav:{r_hash}"),
            InlineKeyboardButton(text="📦 +2 رقم إضافي", callback_data=f"batch:{service_code}:{r_hash}:2"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=base)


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

    if user["user_id"] not in config.admin_ids and await db.is_maintenance():
        await message.answer(
            "🛠 <b>البوت في وضع الصيانة المؤقتة للتحديث.</b>\n"
            "يرجى المحاولة مرة أخرى بعد قليل.",
            parse_mode="HTML",
        )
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

    if is_new:
        try:
            log_ch = await db.get_admin_log_channel()
            if log_ch:
                await bot.send_message(
                    log_ch,
                    f"🆕 <b>مستخدم جديد انضم للبوت!</b>\n"
                    f"👤 {user['full_name']} (@{user['username'] or '—'})\n"
                    f"🆔 <code>{user['user_id']}</code>",
                    parse_mode="HTML",
                )
        except Exception:
            pass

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
                        f"انضم مستخدم جديد عبر رابطك وحصلت على <b>+{reward:.2f}$</b> و<b>+1 🎟 تذكرة حظ</b>!",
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

    lang = user.get("lang", "ar")
    tier_name, cashback_rate, _ = get_vip_tier(int(user.get("completed_count", 0)))
    welcome_ticket = "\n🎁 حصلت على <b>1 تذكرة حظ مجانية</b> — جرب <b>🎰 صندوق الحظ</b>!" if is_new else ""
    welcome_caption = (
        f"╔═══❖ <b>مرحباً بك في البوت الذكي</b> ❖═══╗\n"
        f"┃ 👤 <b>الاسم:</b> {user['full_name']}\n"
        f"┃ 🆔 <b>المعرف:</b> <code>{user['user_id']}</code>\n"
        f"┃ 🏅 <b>الرتبة:</b> {tier_name} (كاش باك {int(cashback_rate * 100)}%)\n"
        f"┃ 💰 <b>الرصيد:</b> <b>{user['balance']:.2f}$</b>\n"
        f"┃ 🎟 <b>تذاكر الحظ:</b> <b>{user.get('tickets', 0)}</b>\n"
        f"┃ 👨‍💻 <b>المطور:</b> <code>{config.developer_name}</code>\n"
        f"╚══════════════════════╝"
        f"{welcome_ticket}"
    )
    await send_section_media(
        bot=bot,
        db=db,
        chat_id=message.chat.id,
        section="welcome",
        caption=welcome_caption,
        reply_markup=main_menu_keyboard(lang),
    )
    act_ch = await db.get_activations_channel()
    ch_clean = act_ch.lstrip("@") if act_ch else "hhhhhhhhhhhhhxd"
    quick_inline = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📱 اطلب رقم الآن", callback_data="go_buy"),
                InlineKeyboardButton(text="🎰 افتح صندوق الحظ", callback_data="open_box"),
            ],
            [
                InlineKeyboardButton(
                    text="📢 قناة التفعيلات والإثباتات",
                    url=f"https://t.me/{ch_clean}",
                )
            ],
        ]
    )
    await message.answer("⚡ <b>اختصارات سريعة:</b>", reply_markup=quick_inline, parse_mode="HTML")


@router.message(Command("language"))
@router.message(F.text == "🌐 اللغة / Language")
async def language_menu(message: Message) -> None:
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇸🇦 العربية", callback_data="lang:ar"),
                InlineKeyboardButton(text="🇺🇸 English", callback_data="lang:en"),
            ]
        ]
    )
    await message.answer("🌐 <b>اختر لغة البوت / Choose Language:</b>", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("lang:"))
async def cb_set_language(callback: CallbackQuery, db: Database) -> None:
    if not callback.from_user:
        return
    lang = callback.data.split(":", 1)[1]  # type: ignore[union-attr]
    await db.set_user_lang(callback.from_user.id, lang)
    msg = "✅ تم تغيير اللغة إلى <b>العربية</b>!" if lang == "ar" else "✅ Language changed to <b>English</b>!"
    if callback.message:
        await callback.message.answer(msg, reply_markup=main_menu_keyboard(lang), parse_mode="HTML")
    await callback.answer("OK ✅")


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


@router.message(Command("hom"))
async def cmd_hom(message: Message, bot: Bot, db: Database, config: Config, state: FSMContext) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return
    lang = user.get("lang", "ar")
    await message.answer(
        f"🏠 <b>القائمة الرئيسية — {config.developer_name}</b>\nاختر الخدمة المطلوبة من الأزرار بالأسفل:",
        reply_markup=main_menu_keyboard(lang),
        parse_mode="HTML",
    )


@router.message(Command("help"))
async def cmd_help(message: Message, config: Config) -> None:
    await message.answer(
        f"📖 <b>دليل استخدام البوت — {config.developer_name}</b>\n\n"
        "• <code>/start</code> — تشغيل البوت والقائمة الرئيسية\n"
        "• <code>/getnumber</code> — طلب رقم جديد\n"
        "• <code>/account</code> — حسابي، الرصيد، ورتبة VIP\n"
        "• <code>/bonus</code> — استلام الهدية اليومية\n"
        "• <code>/withdraw</code> — طلب سحب رصيد\n"
        "• <code>/language</code> — تغيير اللغة (عربي / English)\n"
        "• <code>/hom</code> — الرجوع للقائمة الرئيسية\n\n"
        f"⏱ مهلة استلام الكود: <b>{config.otp_timeout_minutes} دقائق</b> (لا يتم خصم الرصيد إذا لم يصل الكود).",
        parse_mode="HTML",
    )


@router.message(Command("account"))
@router.message(F.text.in_({"💰 حسابي و VIP", "💰 Profile & VIP"}))
async def show_balance(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    comp = int(user.get("completed_count", 0))
    tier_name, cashback_rate, next_thresh = get_vip_tier(comp)
    next_line = (
        f"📈 متبقي <b>{next_thresh - comp}</b> طلبات للترقية!"
        if next_thresh
        else "👑 أنت في أعلى رتبة VIP!"
    )
    fav = user.get("favorite_range") or "غير محدد"
    stats = await db.get_user_detailed_stats(user["user_id"])
    streak = int(user.get("daily_streak") or 0)

    vip_caption = (
        f"╔═══❖ <b>ملفك الشخصي & VIP</b> ❖═══╗\n"
        f"┃ 🆔 <b>المعرف:</b> <code>{user['user_id']}</code>\n"
        f"┃ 💰 <b>الرصيد:</b> <b>{user['balance']:.2f}$</b>\n"
        f"┃ 🏅 <b>الرتبة:</b> {tier_name} (كاش باك {int(cashback_rate * 100)}%)\n"
        f"┃ {next_line}\n"
        f"┣━━━━━━━━━━━━━━━━━━━━━━┫\n"
        f"┃ ✅ <b>الطلبات الناجحة:</b> {stats['completed_orders']} / {stats['total_orders']}\n"
        f"┃ 💵 <b>إجمالي الإنفاق:</b> {stats['total_spent']:.2f}$\n"
        f"┃ 💎 <b>إجمالي الكاش باك:</b> {stats['total_cashback']:.2f}$\n"
        f"┃ 🔥 <b>سلسلة الحضور:</b> {streak}/7 أيام\n"
        f"┃ 🎟 <b>تذاكر الحظ:</b> {user.get('tickets', 0)} | 👥 <b>الإحالات:</b> {user.get('referrals_count', 0)}\n"
        f"┃ ⭐ <b>المفضلة:</b> {fav}\n"
        f"╚══════════════════════╝"
    )
    await send_section_media(
        bot=bot,
        db=db,
        chat_id=message.chat.id,
        section="vip",
        caption=vip_caption,
    )


# ---------- Mystery Box ----------
@router.message(F.text.in_({"🎰 صندوق الحظ", "🎰 Mystery Box"}))
async def mystery_box_menu(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    tickets = int(user.get("tickets", 0))
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎰 افتح الصندوق الآن (1 تذكرة)", callback_data="open_box")]
        ]
    )
    box_caption = (
        f"╔═══❖ <b>صندوق الحظ (Mystery Box)</b> ❖═══╗\n"
        f"┃ 🎟 <b>تذاكرك المتاحة:</b> <b>{tickets}</b>\n"
        f"┃\n"
        f"┃ 🎁 <b>الجوائز الممكنة:</b>\n"
        f"┃ • 0.05$ — 0.10$ — 0.25$ — 0.50$\n"
        f"┃ • 🏆 <b>الجائزة الكبرى: 1.00$!</b>\n"
        f"┃\n"
        f"┃ 💡 تكسب تذكرة مع كل طلب ناجح أو إحالة!\n"
        f"╚═══════════════════════════╝"
    )
    await send_section_media(
        bot=bot,
        db=db,
        chat_id=message.chat.id,
        section="box",
        caption=box_caption,
        inline_markup=kb,
    )


@router.callback_query(F.data == "open_box")
async def cb_open_box(callback: CallbackQuery, db: Database) -> None:
    if not callback.from_user:
        return

    prizes = [0.05, 0.10, 0.25, 0.50, 1.00]
    weights = [40, 30, 18, 9, 3]
    prize = random.choices(prizes, weights=weights, k=1)[0]

    ok, new_bal, rem_tickets = await db.consume_ticket_and_add_prize(callback.from_user.id, prize)
    if not ok:
        await callback.answer("❌ معندكش تذاكر كافية! أكمل طلباً أو ادعُ صديقاً.", show_alert=True)
        return

    await callback.answer("🎰 جاري فتح الصندوق...")
    if callback.message:
        is_media = bool(callback.message.photo or callback.message.animation or callback.message.video)
        frames = [
            "🎰 <b>[ 🍒 | 🪙 | 💎 ]</b>\n⏳ جاري تدوير العجلة...",
            "🎰 <b>[ 💎 | 🪙 | 🏆 ]</b>\n✨ اقتربت الجائزة...",
        ]
        target_msg = callback.message
        if is_media:
            target_msg = await callback.message.answer(frames[0], parse_mode="HTML")
        else:
            await target_msg.edit_text(frames[0], parse_mode="HTML")

        await asyncio.sleep(0.55)
        try:
            await target_msg.edit_text(frames[1], parse_mode="HTML")
            await asyncio.sleep(0.55)
        except Exception:
            pass

        emoji = "🏆🔥" if prize >= 0.5 else "🎉"
        await target_msg.edit_text(
            f"{emoji} <b>مبروك! فتحت صندوق الحظ وربحت: +{prize:.2f}$</b>\n\n"
            f"💰 <b>رصيدك الحالي:</b> {new_bal:.2f}$\n"
            f"🎟 <b>التذاكر المتبقية:</b> {rem_tickets}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🎰 افتح صندوق آخر", callback_data="open_box")]
                ]
            )
            if rem_tickets > 0
            else None,
            parse_mode="HTML",
        )


# ---------- Daily Bonus & Referrals & Leaderboard ----------
@router.message(Command("bonus"))
@router.message(F.text.in_({"🎁 الهدية اليومية", "🎁 Daily Bonus"}))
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

    ok, remaining, streak, reward, bonus_tickets = await db.claim_daily_bonus(user["user_id"], bonus)
    if ok:
        updated = await db.get_user(user["user_id"])
        bal = float(updated["balance"]) if updated else reward
        bar = "🟩" * streak + "⬜" * (7 - streak)
        ticket_line = "\n🎟 <b>مكافأة اليوم السابع: +1 تذكرة حظ!</b>" if bonus_tickets else ""
        await message.answer(
            f"🎁 <b>مبروك! حصلت على الهدية اليومية: +{reward:.2f}$</b>\n"
            f"🔥 <b>سلسلة الحضور:</b> اليوم {streak}/7\n"
            f"{bar}"
            f"{ticket_line}\n"
            f"💰 رصيدك الجديد: <b>{bal:.2f}$</b>",
            parse_mode="HTML",
        )
    else:
        hours = remaining // 3600
        mins = (remaining % 3600) // 60
        bar = "🟩" * streak + "⬜" * (7 - streak)
        await message.answer(
            f"⏳ لقد حصلت على هديتك اليوم بالفعل (سلسلة {streak}/7).\n"
            f"{bar}\n"
            f"حاول مرة أخرى بعد <b>{hours} ساعة و {mins} دقيقة</b>.",
            parse_mode="HTML",
        )


@router.message(F.text.in_({"👥 دعوة الأصدقاء", "👥 Referrals"}))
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
        f"💵 <b>مكافأتك لكل صديق جديد:</b> {reward:.2f}$ + 🎟 1 تذكرة حظ\n"
        f"📊 <b>إجمالي دعواتك:</b> {user.get('referrals_count', 0)} صديق",
        parse_mode="HTML",
    )


@router.message(F.text.in_({"🏆 المتصدرين", "🏆 Leaderboard"}))
async def leaderboard_handler(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    top = await db.get_leaderboard(limit=10)
    if not top:
        await message.answer("🏆 قائمة المتصدرين فارغة حالياً — كن أول المتصدرين!")
        return

    medals = ["🥇", "🥈", "🥉"]
    lines = ["🏆 <b>أفضل 10 مستخدمين في البوت:</b>\n"]
    for idx, row in enumerate(top):
        m = medals[idx] if idx < 3 else f"#{idx + 1}"
        name = (row["full_name"] or "مستخدم")[:18]
        lines.append(
            f"{m} <b>{name}</b> — ✅ {row['completed_count']} طلب | 👥 {row['referrals_count']} إحالة"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


# ---------- Stock Alerts ----------
@router.message(F.text.in_({"🔔 تنبيهات التوفر", "🔔 Stock Alerts"}))
async def stock_alerts_menu(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    all_ranges = await db.get_all_cached_ranges()
    available = {r["range_name"] for r in await db.get_available_ranges()}
    out_of_stock = [r for r in all_ranges if r not in available]

    if not out_of_stock:
        await message.answer("✅ كل النطاقات المتاحة لديها أرقام جاهزة الآن! لا يوجد نطاقات منتهية.")
        return

    buttons = [
        [
            InlineKeyboardButton(
                text=f"🔔 {get_country_flag(r)} {r}",
                callback_data=f"alert:{_range_id(r)}",
            )
        ]
        for r in out_of_stock[:12]
    ]
    await message.answer(
        "🔔 <b>تنبيهات توفر الأرقام</b>\n"
        "اختر نطاقاً مخلصاً حالياً ليصلك إشعار فوري أول ما تتوفر فيه أرقام:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("alert:"))
async def cb_add_alert(callback: CallbackQuery, db: Database) -> None:
    if not callback.from_user:
        return
    target_hash = callback.data.split(":", 1)[1]  # type: ignore[union-attr]
    all_ranges = await db.get_all_cached_ranges()
    chosen = next((r for r in all_ranges if _range_id(r) == target_hash), None)
    if not chosen:
        await callback.answer("⚠️ لم يتم العثور على النطاق.", show_alert=True)
        return

    await db.add_stock_alert(callback.from_user.id, chosen)
    await callback.answer(f"🔔 تم تفعيل التنبيه لـ {chosen}!", show_alert=True)


# ---------- Support, Orders, Vouchers, Transfers ----------
@router.message(F.text.in_({"💳 شحن / دعم", "💳 Topup / Support"}))
async def support_handler(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    support = await db.get_support_username()
    act_ch = await db.get_activations_channel() or "@hhhhhhhhhhhhhxd"
    support_line = f"📞 <b>للتواصل والشحن:</b> {support}\n" if support else ""
    await message.answer(
        f"💳 <b>شحن الرصيد والدعم الفني</b>\n\n"
        f"🆔 <b>معرف حسابك (ID):</b> <code>{user['user_id']}</code>\n"
        f"💰 <b>رصيدك الحالي:</b> {user['balance']:.2f}$\n"
        f"{support_line}"
        f"📢 <b>قناة البوت:</b> {act_ch}\n"
        f"👨‍💻 <b>تطوير:</b> <code>{config.developer_name}</code>\n\n"
        f"ℹ️ <b>مميزات البوت الحصرية:</b>\n"
        f"• 🔥 تقييم حي لنسبة نجاح وسرعة كل دولة.\n"
        f"• 🛡 حماية ضد الأرقام المحروقة.\n"
        f"• 💎 كاش باك تلقائي مع رتبة VIP + تذاكر حظ.\n"
        f"• ⚡ شراء سريع بضغطة واحدة من النطاق المفضل.",
        parse_mode="HTML",
    )


@router.message(F.text.in_({"🧾 سجل المعاملات", "🧾 Transactions"}))
async def show_transactions(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    txs = await db.get_user_transactions(user["user_id"], limit=15)
    if not txs:
        await message.answer("🧾 لا توجد معاملات مالية مسجلة في حسابك بعد.")
        return

    lines = ["🧾 <b>آخر 15 معاملة مالية في حسابك:</b>\n"]
    for tx in txs:
        amt = float(tx["amount"])
        sign = "+" if amt >= 0 else ""
        icon = "🟢" if amt >= 0 else "🔴"
        lines.append(f"{icon} <b>{sign}{amt:.2f}$</b> — {tx['description']}")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(F.text.in_({"📋 طلباتي", "📋 My Orders"}))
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


@router.message(F.text.in_({"🎫 كود شحن", "🎫 Redeem Code"}))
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


@router.message(F.text.in_({"💸 تحويل رصيد", "💸 Transfer"}))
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


# ---------- Withdraw Balance ----------
@router.message(Command("withdraw"))
@router.message(F.text.in_({"🏦 سحب الرصيد", "🏦 Withdraw"}))
async def withdraw_prompt(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return
    await state.set_state(UserStates.waiting_withdraw_amount)
    await message.answer(
        f"🏦 <b>طلب سحب رصيد — {config.developer_name}</b>\n"
        f"💰 رصيدك الحالي: <b>{user['balance']:.2f}$</b>\n\n"
        "أرسل الآن <b>المبلغ</b> الذي تريد سحبه (أو اكتب <code>إلغاء</code>):",
        parse_mode="HTML",
    )


@router.message(UserStates.waiting_withdraw_amount)
async def withdraw_amount(message: Message, db: Database, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.", reply_markup=main_menu_keyboard())
        return
    try:
        amount = float(text)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ أدخل مبلغاً صحيحاً أكبر من صفر.")
        return

    user = await db.get_user(message.from_user.id) if message.from_user else None
    if not user or float(user["balance"]) < amount:
        await state.clear()
        await message.answer("❌ رصيدك غير كافٍ لهذا المبلغ.", reply_markup=main_menu_keyboard())
        return

    await state.update_data(w_amount=amount)
    await state.set_state(UserStates.waiting_withdraw_method)
    await message.answer(
        "💳 أرسل <b>وسيلة السحب</b> (مثال: فودافون كاش، USDT TRC20، Binance Pay، آسيا سيل):",
        parse_mode="HTML",
    )


@router.message(UserStates.waiting_withdraw_method)
async def withdraw_method(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.", reply_markup=main_menu_keyboard())
        return
    await state.update_data(w_method=text[:50])
    await state.set_state(UserStates.waiting_withdraw_wallet)
    await message.answer("📝 أرسل الآن <b>رقم المحفظة / عنوان السحب</b>:", parse_mode="HTML")


@router.message(UserStates.waiting_withdraw_wallet)
async def withdraw_wallet(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    wallet = (message.text or "").strip()
    if wallet in ("إلغاء", "الغاء", "/cancel"):
        await state.clear()
        await message.answer("تم الإلغاء.", reply_markup=main_menu_keyboard())
        return

    data = await state.get_data()
    amount = float(data["w_amount"])
    method = str(data["w_method"])
    await state.clear()
    if not message.from_user:
        return

    w, err = await db.create_withdrawal(message.from_user.id, amount, method, wallet[:120])
    if not w:
        await message.answer(f"❌ {err}", reply_markup=main_menu_keyboard())
        return

    await message.answer(
        f"✅ <b>تم إرسال طلب السحب #{w['id']} للإدارة!</b>\n"
        f"💵 المبلغ: <b>{amount:.2f}$</b>\n"
        f"💳 الوسيلة: {method}\n"
        f"📝 المحفظة: <code>{wallet}</code>\n\n"
        "⏳ سيتم مراجعته وإبلاغك فور التنفيذ.",
        reply_markup=main_menu_keyboard(),
        parse_mode="HTML",
    )

    # Notify all admins (base + dynamic)
    all_admins = set(config.admin_ids) | set(await db.get_admins())
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ موافقة", callback_data=f"adm:w_ok:{w['id']}"),
                InlineKeyboardButton(text="❌ رفض واسترداد", callback_data=f"adm:w_no:{w['id']}"),
            ]
        ]
    )
    for aid in all_admins:
        try:
            await bot.send_message(
                aid,
                f"🏦 <b>طلب سحب رصيد جديد #{w['id']}</b>\n\n"
                f"👤 المستخدم: <code>{message.from_user.id}</code> (@{message.from_user.username or '—'})\n"
                f"💵 المبلغ: <b>{amount:.2f}$</b>\n"
                f"💳 الوسيلة: {method}\n"
                f"📝 المحفظة: <code>{wallet}</code>",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception:
            pass


# ---------- 1-Tap Quick Buy ----------
@router.message(F.text.in_({"⚡ شراء سريع", "⚡ Quick Buy"}))
async def quick_buy_handler(
    message: Message, bot: Bot, db: Database, config: Config, state: FSMContext
) -> None:
    await state.clear()
    user = await _ensure_access(message, bot, db, config)
    if not user:
        return

    fav = user.get("favorite_range")
    if not fav:
        await message.answer(
            "⭐ لم تقم بحفظ نطاق مفضل بعد!\n"
            "اطلب رقم من <b>📱 طلب رقم جديد</b> واضغط على <b>⭐ حفظ النطاق كمفضل</b> لاستخدام الشراء السريع مستقبلاً.",
            parse_mode="HTML",
        )
        return

    price = await db.get_range_price(fav)
    if float(user["balance"]) < price:
        await message.answer(
            f"❌ رصيدك غير كافٍ للشراء السريع! المطلوب <b>{price:.2f}$</b> ورصيدك <b>{user['balance']:.2f}$</b>.",
            parse_mode="HTML",
        )
        return

    num_row = await db.pick_free_number(fav)
    if not num_row:
        await db.add_stock_alert(user["user_id"], fav)
        await message.answer(
            f"⚠️ النطاق المفضل <b>{fav}</b> نفدت أرقامه حالياً.\n"
            f"🔔 فعّلت لك تنبيه تلقائي أول ما يتوفر فيه رقم!",
            parse_mode="HTML",
        )
        return

    order = await db.create_order(
        user_id=user["user_id"],
        number=num_row["number"],
        range_name=fav,
        price=price,
        timeout_minutes=config.otp_timeout_minutes,
        service="⚡ شراء سريع",
    )
    sent = await message.answer(
        format_active_order_text(order),
        reply_markup=_order_keyboard_with_fav(order["id"], fav),
        parse_mode="HTML",
    )
    await db.set_order_message(order["id"], sent.chat.id, sent.message_id)


# ---------- Order Flow: Service -> Country/Range -> Number ----------
@router.message(Command("getnumber"))
@router.message(F.text.in_({"📱 طلب رقم جديد", "📱 Buy Number"}))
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
            "يمكنك تفعيل إشعار التوفر من <b>🔔 تنبيهات التوفر</b>.",
            parse_mode="HTML",
        )
        return

    await send_section_media(
        bot=bot,
        db=db,
        chat_id=message.chat.id,
        section="buy",
        caption=(
            f"📲 <b>اختر التطبيق المطلوب تفعيله:</b>\n"
            f"💰 رصيدك الحالي: <b>{user['balance']:.2f}$</b>\n"
            f"🔥 النطاقات مرتبة تلقائياً حسب أعلى نسبة نجاح وسرعة!"
        ),
        inline_markup=build_services_keyboard(),
    )


@router.callback_query(F.data == "go_buy")
async def cb_go_buy(callback: CallbackQuery, db: Database) -> None:
    ranges = await db.get_available_ranges()
    if not ranges:
        await callback.answer("⚠️ لا توجد أرقام متاحة حالياً.", show_alert=True)
        return
    if callback.message:
        await callback.message.answer(
            "📲 <b>اختر التطبيق المطلوب تفعيله:</b>",
            reply_markup=build_services_keyboard(),
            parse_mode="HTML",
        )
    await callback.answer()


async def _edit_msg_or_caption(
    msg: Message, text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> None:
    if msg.photo or msg.video or msg.animation:
        await msg.edit_caption(caption=text, reply_markup=reply_markup, parse_mode="HTML")
    else:
        await msg.edit_text(text=text, reply_markup=reply_markup, parse_mode="HTML")


@router.callback_query(F.data == "back_srv")
async def back_to_services(callback: CallbackQuery) -> None:
    if callback.message:
        await _edit_msg_or_caption(
            callback.message,
            "📲 <b>اختر التطبيق المطلوب تفعيله:</b>",
            reply_markup=build_services_keyboard(),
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
        await _edit_msg_or_caption(
            callback.message,
            f"📌 <b>التطبيق:</b> {service_label}\n"
            f"🌍 <b>اختر الدولة / النطاق (مرتبة حسب أعلى نسبة نجاح):</b>",
            reply_markup=kb,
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


@router.callback_query(F.data.startswith("fav:"))
async def cb_toggle_fav(callback: CallbackQuery, db: Database) -> None:
    if not callback.from_user:
        return
    target_hash = callback.data.split(":", 1)[1]  # type: ignore[union-attr]
    all_ranges = await db.get_all_cached_ranges()
    chosen = next((r for r in all_ranges if _range_id(r) == target_hash), None)
    if not chosen:
        await callback.answer("⚠️ تعذر حفظ النطاق.", show_alert=True)
        return
    await db.set_favorite_range(callback.from_user.id, chosen)
    await callback.answer(f"⭐ تم حفظ {chosen} للشراء السريع!", show_alert=True)


@router.callback_query(F.data.startswith("pick:"))
async def pick_number(callback: CallbackQuery, db: Database, config: Config) -> None:
    if not callback.from_user:
        return

    user = await db.get_user(callback.from_user.id)
    if not user or user.get("is_banned"):
        await callback.answer("غير مصرح لك.", show_alert=True)
        return

    _, service_code, target_hash = callback.data.split(":", 2)  # type: ignore[union-attr]
    service_label = SERVICES.get(service_code, "🌐 أي تطبيق")

    ranges = await db.get_available_ranges()
    chosen_range = next((r["range_name"] for r in ranges if _range_id(r["range_name"]) == target_hash), None)
    if not chosen_range:
        await callback.answer("⚠️ هذا النطاق لم يعد متاحاً، حاول التحديث.", show_alert=True)
        return

    price = await db.get_range_price(chosen_range)
    if float(user["balance"]) < price:
        await callback.answer(
            f"❌ رصيدك غير كافٍ! المطلوب {price:.2f}$ ورصيدك {user['balance']:.2f}$",
            show_alert=True,
        )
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

    if callback.message:
        sent = await callback.message.answer(
            format_active_order_text(order),
            reply_markup=_order_keyboard_with_fav(order["id"], chosen_range, service_code),
            parse_mode="HTML",
        )
        await db.set_order_message(order["id"], sent.chat.id, sent.message_id)
    await callback.answer("✅ تم حجز الرقم")


@router.callback_query(F.data.startswith("batch:"))
async def batch_pick_numbers(callback: CallbackQuery, db: Database, config: Config) -> None:
    if not callback.from_user:
        return
    user = await db.get_user(callback.from_user.id)
    if not user or user.get("is_banned"):
        await callback.answer("غير مصرح لك.", show_alert=True)
        return

    _, service_code, target_hash, count_str = callback.data.split(":", 3)  # type: ignore[union-attr]
    count = min(5, max(1, int(count_str)))
    service_label = SERVICES.get(service_code, "🌐 أي تطبيق")

    ranges = await db.get_available_ranges()
    chosen_range = next((r["range_name"] for r in ranges if _range_id(r["range_name"]) == target_hash), None)
    if not chosen_range:
        await callback.answer("⚠️ هذا النطاق لم يعد متاحاً.", show_alert=True)
        return

    price = await db.get_range_price(chosen_range)
    needed = price * count
    if float(user["balance"]) < needed:
        await callback.answer(
            f"❌ تحتاج رصيد {needed:.2f}$ على الأقل لطلب {count} أرقام.",
            show_alert=True,
        )
        return

    picked = await db.pick_multiple_free_numbers(chosen_range, count)
    if not picked:
        await callback.answer("⚠️ لا توجد أرقام متاحة كافية في هذا النطاق.", show_alert=True)
        return

    for num_row in picked:
        order = await db.create_order(
            user_id=user["user_id"],
            number=num_row["number"],
            range_name=chosen_range,
            price=price,
            timeout_minutes=config.otp_timeout_minutes,
            service=service_label,
        )
        if callback.message:
            sent = await callback.message.answer(
                format_active_order_text(order),
                reply_markup=_order_keyboard_with_fav(order["id"], chosen_range, service_code),
                parse_mode="HTML",
            )
            await db.set_order_message(order["id"], sent.chat.id, sent.message_id)
    await callback.answer(f"✅ تم حجز {len(picked)} أرقام!")


@router.callback_query(F.data.startswith("swap:"))
async def swap_number(callback: CallbackQuery, db: Database, config: Config, bot: Bot) -> None:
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

    if callback.message:
        await callback.message.edit_text(
            format_active_order_text(new_order),
            reply_markup=_order_keyboard_with_fav(new_order["id"], new_order["range_name"]),
            parse_mode="HTML",
        )
        await db.set_order_message(
            new_order["id"], callback.message.chat.id, callback.message.message_id
        )
    await dispatch_stock_alerts(bot, db)
    await callback.answer("✅ تم تغيير الرقم")


@router.callback_query(F.data.startswith("cancel:"))
async def cancel_order(callback: CallbackQuery, db: Database, bot: Bot) -> None:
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
    await dispatch_stock_alerts(bot, db)
    await callback.answer("تم الإلغاء")
