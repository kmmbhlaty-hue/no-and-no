import logging
import os
from typing import Any

from aiogram import Bot
from aiogram.types import FSInputFile, InlineKeyboardMarkup, Message

from database import Database

logger = logging.getLogger(__name__)

ASSETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

DEFAULT_ASSETS: dict[str, tuple[str, str]] = {
    "welcome": ("video", "welcome.mp4"),
    "box": ("video", "box.mp4"),
    "buy": ("video", "buy.mp4"),
    "vip": ("video", "vip.mp4"),
    "support": ("video", "welcome.mp4"),
}

# Cache uploaded Telegram file_ids in memory to avoid re-uploading local files
_FILE_ID_CACHE: dict[str, str] = {}


async def send_section_media(
    bot: Bot,
    db: Database,
    chat_id: int,
    section: str,
    caption: str,
    reply_markup: Any = None,
    inline_markup: InlineKeyboardMarkup | None = None,
) -> Message:
    """
    Send a rich media card (video, animation, or photo) for a bot section.
    Priority: Admin custom override in DB -> Built-in MP4 video -> Text fallback.
    """
    custom = await db.get_setting(f"media_{section}", "")
    media_type: str | None = None
    media_source: str | FSInputFile | None = None

    if custom and ":" in custom:
        media_type, media_source = custom.split(":", 1)
    elif section in DEFAULT_ASSETS:
        default_type, filename = DEFAULT_ASSETS[section]
        full_path = os.path.join(ASSETS_DIR, filename)
        if os.path.exists(full_path):
            media_type = default_type
            cache_key = f"{section}:{filename}"
            media_source = _FILE_ID_CACHE.get(cache_key) or FSInputFile(full_path)

    markup = inline_markup or reply_markup

    if media_type and media_source:
        try:
            if media_type == "video":
                await bot.send_chat_action(chat_id, "upload_video")
                msg = await bot.send_video(
                    chat_id=chat_id,
                    video=media_source,
                    caption=caption,
                    reply_markup=markup,
                    supports_streaming=True,
                    parse_mode="HTML",
                )
                if isinstance(media_source, FSInputFile) and msg.video:
                    _FILE_ID_CACHE[f"{section}:{DEFAULT_ASSETS[section][1]}"] = msg.video.file_id
                return msg

            if media_type == "animation":
                await bot.send_chat_action(chat_id, "upload_video")
                msg = await bot.send_animation(
                    chat_id=chat_id,
                    animation=media_source,
                    caption=caption,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
                if isinstance(media_source, FSInputFile) and msg.animation:
                    _FILE_ID_CACHE[f"{section}:{DEFAULT_ASSETS[section][1]}"] = msg.animation.file_id
                return msg

            await bot.send_chat_action(chat_id, "upload_photo")
            msg = await bot.send_photo(
                chat_id=chat_id,
                photo=media_source,
                caption=caption,
                reply_markup=markup,
                parse_mode="HTML",
            )
            if isinstance(media_source, FSInputFile) and msg.photo:
                _FILE_ID_CACHE[f"{section}:{DEFAULT_ASSETS[section][1]}"] = msg.photo[-1].file_id
            return msg
        except Exception as e:
            logger.warning("Failed sending media for section %s: %s", section, e)

    await bot.send_chat_action(chat_id, "typing")
    return await bot.send_message(
        chat_id=chat_id,
        text=caption,
        reply_markup=markup,
        parse_mode="HTML",
    )
