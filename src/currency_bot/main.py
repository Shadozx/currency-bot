from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from currency_bot.alerts import evaluate_alerts_for_user
from currency_bot.config import Config, load_config, load_seed_sources
from currency_bot.formatting import format_alert_message, format_digest
from currency_bot.handlers import build_router
from currency_bot.models import SourceConfig
from currency_bot.providers import create_provider
from currency_bot.storage import RateStorage

logger = logging.getLogger(__name__)


async def sync_source_once(
    source: SourceConfig,
    storage: RateStorage,
    config: Config,
    bot: Bot | None = None,
    *,
    notify: bool = True,
) -> bool:
    """Fetch a single source, store changes, and dispatch alerts if needed."""
    provider = create_provider(source)
    try:
        updates = await provider.fetch()
    except Exception as exc:
        logger.error("Error fetching source %s (%s): %s", source.id, source.url, exc)
        storage.record_source_check(source.id, error=str(exc))
        return False

    latest_upd = updates[-1] if updates else None
    storage.record_source_check(
        source.id,
        error=None,
        external_ref=latest_upd.external_ref if latest_upd else None,
        published_at=latest_upd.published_at if latest_upd else None,
    )

    if not updates:
        logger.debug("No rates parsed from source %s", source.id)
        return False

    had_existing_data = storage.get_snapshot_count(source.id) > 0
    new_snapshots = []

    for upd in updates:
        snap, changed = storage.save_update_if_changed(upd)
        if changed:
            new_snapshots.append(snap)
            sample = ", ".join(
                f"{k} {v.buy}-{v.sell}" for k, v in list(snap.rates.items())[:3]
            )
            logger.info("Saved snapshot #%d for %s: %s", snap.id, source.id, sample)

    if not new_snapshots:
        return False

    if notify and bot is not None and had_existing_data:
        current = new_snapshots[-1]
        previous = storage.get_previous_snapshot(current.id, source_id=source.id)
        day_start = storage.get_first_snapshot_for_local_day(
            config.timezone, source_id=source.id, reference_utc=current.posted_at
        )

        for user in storage.list_users():
            if config.allowed_chat_ids and user.chat_id not in config.allowed_chat_ids:
                continue
            events = evaluate_alerts_for_user(
                storage,
                user,
                current=current,
                previous=previous,
                day_start=day_start,
                tz=config.timezone,
                source=source,
            )
            if not events:
                continue

            msg = format_alert_message(
                events,
                source=source,
                snapshot=current,
                user=user,
                tz=config.timezone,
            )
            keep_watch_buttons = [
                [
                    InlineKeyboardButton(
                        text=f"✅ Вже обміняв (прибрати ціль #{ev.watch_id})",
                        callback_data=f"goal_del:{ev.watch_id}",
                    )
                ]
                for ev in events
                if ev.kind == "watch" and ev.watch_keep_tracking and ev.watch_id is not None
            ]
            reply_markup = (
                InlineKeyboardMarkup(inline_keyboard=keep_watch_buttons)
                if keep_watch_buttons
                else None
            )
            try:
                await bot.send_message(
                    chat_id=user.chat_id,
                    text=msg,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                    reply_markup=reply_markup,
                )
            except Exception as exc:
                logger.warning("Failed to send alert to chat %d: %s", user.chat_id, exc)

    return True


async def sync_all_sources(
    storage: RateStorage,
    config: Config,
    bot: Bot | None = None,
    *,
    notify: bool = True,
) -> int:
    """Poll all enabled sources concurrently and return how many recorded new rate changes."""
    sources = storage.list_sources(enabled_only=True)
    if not sources:
        return 0

    results = await asyncio.gather(
        *(sync_source_once(src, storage, config, bot, notify=notify) for src in sources),
        return_exceptions=True,
    )
    changed_count = 0
    for src, res in zip(sources, results):
        if isinstance(res, Exception):
            logger.error("Unexpected error syncing %s: %s", src.id, res)
        elif res:
            changed_count += 1
    return changed_count


async def _polling_worker(
    storage: RateStorage,
    config: Config,
    bot: Bot,
    stop_event: asyncio.Event,
) -> None:
    logger.info("Started multi-source monitor (interval=%ds)", config.poll_interval_seconds)
    while not stop_event.is_set():
        try:
            await sync_all_sources(storage, config, bot, notify=True)
        except Exception as exc:
            logger.error("Error in polling loop: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=config.poll_interval_seconds)
        except asyncio.TimeoutError:
            continue


async def _maintenance_worker(
    storage: RateStorage,
    config: Config,
    bot: Bot,
    stop_event: asyncio.Event,
) -> None:
    """Runs daily automated SQLite backups and scheduled user digests."""
    logger.info(
        "Started maintenance worker (daily backup at %02d:00 %s)",
        config.backup_hour,
        config.timezone_name,
    )
    while not stop_event.is_set():
        try:
            now_local = datetime.now(config.timezone)
            local_date = now_local.strftime("%Y-%m-%d")

            # 1. Automated daily online gzipped SQLite backup (+ optional delivery to admin chats)
            if now_local.hour == config.backup_hour:
                last_bkp_date = storage.get_meta("last_auto_backup_date")
                if last_bkp_date != local_date:
                    bkp_path, raw_size = storage.create_backup(
                        config.backup_dir,
                        keep_last=config.backup_keep_days,
                        tag=now_local.strftime("%Y-%m-%d_%H%M"),
                    )
                    storage.set_meta("last_auto_backup_date", local_date)
                    gz_kb = bkp_path.stat().st_size / 1024.0
                    raw_kb = raw_size / 1024.0
                    logger.info(
                        "Created daily gzipped SQLite backup: %s (%.1f KB gz / %.1f KB raw)",
                        bkp_path,
                        gz_kb,
                        raw_kb,
                    )

                    if config.backup_send_to_admin and config.admin_chat_ids:
                        for admin_id in sorted(config.admin_chat_ids):
                            try:
                                await bot.send_document(
                                    chat_id=admin_id,
                                    document=FSInputFile(bkp_path),
                                    caption=(
                                        f"💾 <b>Бекап бази CurrencyBot</b> ({now_local.strftime('%d.%m.%Y %H:%M')})\n"
                                        f"Розмір: {gz_kb:.1f} КБ (архів) / {raw_kb:.1f} КБ (SQLite)"
                                    ),
                                    parse_mode=ParseMode.HTML,
                                )
                            except Exception as exc:
                                logger.warning(
                                    "Failed sending daily backup to admin %d: %s", admin_id, exc
                                )

            # 2. Scheduled morning / evening digests
            now_minutes = now_local.hour * 60 + now_local.minute
            sources = storage.list_sources(enabled_only=True) or storage.list_sources()
            primary_src = sources[0] if sources else None
            primary_snap = (
                storage.get_latest_snapshot(primary_src.id) if primary_src else None
            )

            if primary_src is not None and primary_snap is not None:
                now_utc = datetime.now(timezone.utc)
                for user in storage.list_users():
                    if not user.digest_enabled:
                        continue
                    if config.allowed_chat_ids and user.chat_id not in config.allowed_chat_ids:
                        continue
                    for slot in user.digest_times:
                        try:
                            hh, mm = (int(x) for x in slot.split(":"))
                            slot_minutes = hh * 60 + mm
                        except ValueError:
                            continue
                        if 0 <= (now_minutes - slot_minutes) <= 2 and not storage.has_digest_sent(
                            user.chat_id, local_date, slot
                        ):
                            text = format_digest(
                                source=primary_src,
                                snapshot=primary_snap,
                                stats_24h=storage.get_all_stats(
                                    since_utc=now_utc - timedelta(days=1),
                                    source_id=primary_src.id,
                                ),
                                stats_7d=storage.get_all_stats(
                                    since_utc=now_utc - timedelta(days=7),
                                    source_id=primary_src.id,
                                ),
                                watches=storage.list_watches(user.chat_id),
                                entries=storage.list_portfolio_entries(user.chat_id),
                                user=user,
                                tz=config.timezone,
                            )
                            try:
                                await bot.send_message(
                                    chat_id=user.chat_id,
                                    text=text,
                                    parse_mode=ParseMode.HTML,
                                    disable_web_page_preview=True,
                                )
                                storage.mark_digest_sent(user.chat_id, local_date, slot)
                            except Exception as exc:
                                logger.warning(
                                    "Failed to send digest to %d: %s", user.chat_id, exc
                                )
        except Exception as exc:
            logger.error("Error in maintenance worker: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60)
        except asyncio.TimeoutError:
            continue


def setup_logging(log_dir: Path | None = None, retention_days: int = 30) -> None:
    """Configure console and midnight-rotating file logging."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            filename=log_dir / "currency_bot.log",
            when="midnight",
            interval=1,
            backupCount=retention_days,
            encoding="utf-8",
        )
        file_handler.suffix = "%Y-%m-%d"
        handlers.append(file_handler)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    for handler in handlers:
        handler.setFormatter(fmt)
        root.addHandler(handler)

    # Keep third-party HTTP request chatter quiet unless there is a warning/error
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def run_bot() -> None:
    config = load_config(require_token=True)
    setup_logging(log_dir=config.log_dir, retention_days=config.log_retention_days)
    logger.info(
        "Starting currency-bot (db=%s, logs=%s, interval=%ds)",
        config.db_path,
        config.log_dir,
        config.poll_interval_seconds,
    )
    storage = RateStorage(
        config.db_path,
        default_new_usd_buy_offset=config.default_new_usd_buy_offset,
        default_new_usd_sell_offset=config.default_new_usd_sell_offset,
        default_step_alert_pct=config.default_step_alert_pct,
        default_daily_alert_pct=config.default_daily_alert_pct,
    )

    seed_sources = load_seed_sources(config.sources_path, fallback_channel=config.channel_username)
    storage.seed_sources(seed_sources)

    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    async def manual_sync() -> int:
        return await sync_all_sources(storage, config, bot, notify=True)

    dp = Dispatcher()
    dp.include_router(build_router(config, storage, manual_sync))

    # Initial quiet sync of all enabled sources
    try:
        await sync_all_sources(storage, config, bot=None, notify=False)
    except Exception as exc:
        logger.warning("Initial sync failed (will retry in loop): %s", exc)

    await bot.set_my_commands(
        [
            BotCommand(command="rate", description="Актуальні курси"),
            BotCommand(command="goal", description="Задати ціль (здати/купити)"),
            BotCommand(command="goals", description="Мої цілі та відстань до них"),
            BotCommand(command="analyze", description="Аналітика ринку (НБУ + новини)"),
            BotCommand(command="bag", description="Мій портфель (плюс/мінус)"),
            BotCommand(command="calc", description="Калькулятор обміну"),
            BotCommand(command="stats", description="Статистика за період"),
            BotCommand(command="chart", description="Графік курсу валюти"),
            BotCommand(command="digest", description="Ранковий/вечірній дайджест"),
            BotCommand(command="export", description="Експорт історії в CSV"),
            BotCommand(command="backup", description="Бекап бази даних"),
            BotCommand(command="sources", description="Джерела (канали / сайти)"),
            BotCommand(command="compare", description="Порівняти валюту по джерелах"),
            BotCommand(command="settings", description="Налаштування"),
            BotCommand(command="help", description="Довідка по командах"),
        ]
    )

    stop_event = asyncio.Event()
    monitor_task = asyncio.create_task(_polling_worker(storage, config, bot, stop_event))
    maint_task = asyncio.create_task(_maintenance_worker(storage, config, bot, stop_event))

    try:
        await dp.start_polling(bot)
    finally:
        stop_event.set()
        monitor_task.cancel()
        maint_task.cancel()
        for task in (monitor_task, maint_task):
            try:
                await task
            except asyncio.CancelledError:
                pass
        storage.close()
        await bot.session.close()


def main() -> None:
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
