import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, FSInputFile
from aiohttp import web

from config import load_config
from database import Database
from handlers import admin_router, user_router
from ivasms_client import IvasmsApiError, IvasmsClient
from poller import poll_messages_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


async def start_health_server() -> web.AppRunner:
    """Expose a minimal HTTP health endpoint for free PaaS hosts (Render / HF Spaces)."""
    app = web.Application()
    app.router.add_get("/", lambda _: web.Response(text="OK"))
    app.router.add_get("/health", lambda _: web.Response(text="OK"))
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Health check server listening on port %d", port)
    return runner


async def main() -> None:
    config = load_config()
    db = Database(
        config.db_path,
        default_price=config.default_number_price,
        default_referral_reward=config.default_referral_reward,
        default_daily_bonus=config.default_daily_bonus,
        default_required_channels=config.default_required_channels,
        default_activations_channel=config.default_activations_channel,
        default_support_username=config.default_support_username,
    )
    await db.connect()

    client = IvasmsClient(api_key=config.ivasms_api_key, base_url=config.ivasms_base_url)
    bot = Bot(token=config.bot_token)

    dp = Dispatcher(storage=MemoryStorage())
    dp["config"] = config
    dp["db"] = db
    dp["client"] = client
    dp.include_router(admin_router)
    dp.include_router(user_router)

    health_runner = await start_health_server()

    # Initial numbers sync on startup
    try:
        items = await client.get_all_numbers()
        synced = await db.replace_numbers_cache(items)
        logger.info("Initial iVASMS numbers sync complete: %d numbers", synced)
    except IvasmsApiError as e:
        logger.warning("Initial iVASMS sync failed (can retry via /admin): %s", e)

    poller_task = asyncio.create_task(
        poll_messages_loop(
            bot=bot,
            db=db,
            client=client,
            interval_seconds=config.poll_interval_seconds,
        )
    )

    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="تشغيل البوت / Start the bot"),
                BotCommand(command="getnumber", description="طلب رقم جديد / Get a number"),
                BotCommand(command="account", description="حسابي و VIP / My account"),
                BotCommand(command="bonus", description="الهدية اليومية / Daily bonus"),
                BotCommand(command="withdraw", description="سحب الرصيد / Withdraw balance"),
                BotCommand(command="hom", description="القائمة الرئيسية / Main menu"),
                BotCommand(command="language", description="تغيير اللغة / Change language"),
                BotCommand(command="help", description="دليل الاستخدام / Help guide"),
            ]
        )
        logger.info("Bot started polling Telegram updates...")
        await dp.start_polling(bot)
    finally:
        poller_task.cancel()
        try:
            await poller_task
        except asyncio.CancelledError:
            pass
        await health_runner.cleanup()
        await client.close()
        await db.close()
        # Send automatic DB backup on shutdown/redeploy so data is never lost
        if os.path.exists(config.db_path) and config.admin_ids:
            try:
                await bot.send_document(
                    chat_id=config.admin_ids[0],
                    document=FSInputFile(config.db_path, filename="bot_data_backup.db"),
                    caption="💾 <b>نسخة احتياطية تلقائية قبل إعادة التشغيل (#BACKUP)</b>\nلاستعادتها رد عليها بـ <code>/restoredb</code>",
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.warning("Failed sending shutdown backup: %s", e)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
