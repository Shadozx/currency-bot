from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from currency_bot.analytics import build_market_analysis, format_market_analysis
from currency_bot.calculator import format_calc_result, parse_calc_query
from currency_bot.charts import render_currency_chart
from currency_bot.config import Config
from currency_bot.formatting import (
    fmt_op,
    format_all_sources_overview,
    format_compare_currency,
    format_currency_stats,
    format_digest,
    format_goals_list,
    format_history,
    format_portfolio,
    format_settings,
    format_source_detail,
    format_sources_list,
    format_stats_summary,
)
from currency_bot.models import SUPPORTED_CURRENCIES, PortfolioEntry, PriceWatch, SourceConfig
from currency_bot.providers import create_provider, detect_source_from_input
from currency_bot.storage import RateStorage

logger = logging.getLogger(__name__)

PERIOD_MAP: dict[str, tuple[timedelta | None, str]] = {
    "1d": (timedelta(days=1), "24 години"),
    "24h": (timedelta(days=1), "24 години"),
    "3d": (timedelta(days=3), "3 дні"),
    "7d": (timedelta(days=7), "7 днів"),
    "14d": (timedelta(days=14), "14 днів"),
    "30d": (timedelta(days=30), "30 днів"),
    "1m": (timedelta(days=30), "1 місяць"),
    "90d": (timedelta(days=90), "3 місяці"),
    "3m": (timedelta(days=90), "3 місяці"),
    "180d": (timedelta(days=180), "пів року"),
    "6m": (timedelta(days=180), "пів року"),
    "1y": (timedelta(days=365), "1 рік"),
    "365d": (timedelta(days=365), "1 рік"),
    "2y": (timedelta(days=730), "2 роки"),
    "3y": (timedelta(days=1095), "3 роки"),
    "5y": (timedelta(days=1825), "5 років"),
    "all": (None, "весь час"),
    "все": (None, "весь час"),
}


def parse_period(token: str) -> tuple[str, timedelta | None, str] | None:
    """Parse preset or arbitrary period tokens like 7d, 6m, 1y, 2y, 4y, 18m, all."""
    key = token.strip().lower()
    if key in PERIOD_MAP:
        delta, label = PERIOD_MAP[key]
        norm_key = "all" if key == "все" else key
        return norm_key, delta, label

    m = re.fullmatch(r"(\d{1,4})([dmy])", key)
    if not m:
        return None
    num = int(m.group(1))
    unit = m.group(2)
    if num <= 0:
        return None
    if unit == "d":
        days = min(num, 3650)
        return f"{days}d", timedelta(days=days), f"{days} дн."
    if unit == "m":
        months = min(num, 120)
        return f"{months}m", timedelta(days=months * 30), f"{months} міс."
    years = min(num, 20)
    if years == 1:
        label = "1 рік"
    elif 2 <= years <= 4:
        label = f"{years} роки"
    else:
        label = f"{years} років"
    return f"{years}y", timedelta(days=years * 365), label

BTN_RATE = "💱 Курси зараз"
BTN_GOALS = "🎯 Мої цілі"
BTN_ANALYZE = "🧠 Аналітика"
BTN_PORTFOLIO = "💼 Портфель"
BTN_COMPARE = "⚖️ Порівняти"
BTN_STATS = "📊 Статистика"
BTN_CHART = "📈 Графік"
BTN_SOURCES = "📡 Джерела"
BTN_REFRESH = "🔄 Оновити"
BTN_SETTINGS = "⚙️ Налаштування"
BTN_HELP = "❓ Допомога"


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_RATE), KeyboardButton(text=BTN_GOALS)],
            [KeyboardButton(text=BTN_STATS), KeyboardButton(text=BTN_CHART)],
            [KeyboardButton(text=BTN_ANALYZE), KeyboardButton(text=BTN_PORTFOLIO)],
            [KeyboardButton(text=BTN_SETTINGS), KeyboardButton(text=BTN_REFRESH)],
        ],
        resize_keyboard=True,
    )


def analyze_currency_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇺🇸 USD", callback_data="analyze:USD"),
                InlineKeyboardButton(text="🇪🇺 EUR", callback_data="analyze:EUR"),
                InlineKeyboardButton(text="🇵🇱 PLN", callback_data="analyze:PLN"),
            ]
        ]
    )


def portfolio_manage_keyboard(entries: list[PortfolioEntry]) -> InlineKeyboardMarkup | None:
    if not entries:
        return None
    buttons = [
        InlineKeyboardButton(text=f"🗑 Прибрати #{e.id}", callback_data=f"bag_del:{e.id}")
        for e in entries[:8]
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def goals_manage_keyboard(watches: list[PriceWatch]) -> InlineKeyboardMarkup | None:
    if not watches:
        return None
    buttons = [
        InlineKeyboardButton(text=f"🗑 Прибрати #{w.id}", callback_data=f"goal_del:{w.id}")
        for w in watches[:8]
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def sources_rate_keyboard(sources: list[SourceConfig]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for src in sources:
        label = f"{src.icon} {src.name[:34]}"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"src_detail:{src.id}")])
    rows.append([InlineKeyboardButton(text="⚖️ Порівняти USD по всіх", callback_data="compare:USD")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def source_detail_keyboard(source_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика (7д)", callback_data=f"stats:{source_id}:ALL:7d"),
                InlineKeyboardButton(text="📈 Графік USD", callback_data=f"chart:{source_id}:USD:7d"),
            ],
            [InlineKeyboardButton(text="⬅️ Усі джерела", callback_data="src_overview")],
        ]
    )


def compare_currency_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇺🇸 USD", callback_data="compare:USD"),
                InlineKeyboardButton(text="🇪🇺 EUR", callback_data="compare:EUR"),
                InlineKeyboardButton(text="🇵🇱 PLN", callback_data="compare:PLN"),
            ],
            [
                InlineKeyboardButton(text="🇬🇧 GBP", callback_data="compare:GBP"),
                InlineKeyboardButton(text="🇨🇭 CHF", callback_data="compare:CHF"),
                InlineKeyboardButton(text="🇨🇦 CAD", callback_data="compare:CAD"),
            ],
        ]
    )


def sources_manage_keyboard(sources: list[SourceConfig]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for src in sources:
        state_icon = "⏸️ Вимк." if src.enabled else "✅ Увімк."
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{src.icon} {src.name[:24]}",
                    callback_data=f"src_detail:{src.id}",
                ),
                InlineKeyboardButton(
                    text=state_icon,
                    callback_data=f"src_toggle:{src.id}",
                ),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def stats_currency_picker_keyboard(
    source_id: str, sources: list[SourceConfig]
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🌍 Усі валюти", callback_data=f"stats_cur:{source_id}:ALL")],
        [
            InlineKeyboardButton(text="🇺🇸 USD", callback_data=f"stats_cur:{source_id}:USD"),
            InlineKeyboardButton(text="🇪🇺 EUR", callback_data=f"stats_cur:{source_id}:EUR"),
            InlineKeyboardButton(text="🇵🇱 PLN", callback_data=f"stats_cur:{source_id}:PLN"),
        ],
        [
            InlineKeyboardButton(text="🇬🇧 GBP", callback_data=f"stats_cur:{source_id}:GBP"),
            InlineKeyboardButton(text="🇨🇭 CHF", callback_data=f"stats_cur:{source_id}:CHF"),
            InlineKeyboardButton(text="🇨🇦 CAD", callback_data=f"stats_cur:{source_id}:CAD"),
        ],
    ]
    if len(sources) > 1:
        rows.append(
            [
                InlineKeyboardButton(
                    text=("• " if s.id == source_id else "") + s.name[:18],
                    callback_data=f"stats_src:{s.id}",
                )
                for s in sources[:4]
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def stats_period_keyboard(
    source_id: str,
    sources: list[SourceConfig],
    *,
    target: str = "ALL",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="24 год", callback_data=f"stats:{source_id}:{target}:1d"),
            InlineKeyboardButton(text="7 днів", callback_data=f"stats:{source_id}:{target}:7d"),
            InlineKeyboardButton(text="30 днів", callback_data=f"stats:{source_id}:{target}:30d"),
            InlineKeyboardButton(text="6 міс.", callback_data=f"stats:{source_id}:{target}:6m"),
        ],
        [
            InlineKeyboardButton(text="1 рік", callback_data=f"stats:{source_id}:{target}:1y"),
            InlineKeyboardButton(text="2 роки", callback_data=f"stats:{source_id}:{target}:2y"),
            InlineKeyboardButton(text="3 роки", callback_data=f"stats:{source_id}:{target}:3y"),
            InlineKeyboardButton(text="Весь час", callback_data=f"stats:{source_id}:{target}:all"),
        ],
        [InlineKeyboardButton(text="⬅️ Інша валюта", callback_data=f"stats_src:{source_id}")],
    ]
    if len(sources) > 1:
        rows.append(
            [
                InlineKeyboardButton(
                    text=("• " if s.id == source_id else "") + s.name[:18],
                    callback_data=f"stats_cur:{s.id}:{target}",
                )
                for s in sources[:4]
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def chart_currency_picker_keyboard(
    source_id: str, sources: list[SourceConfig]
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="🇺🇸 USD", callback_data=f"chart_cur:{source_id}:USD"),
            InlineKeyboardButton(text="🇪🇺 EUR", callback_data=f"chart_cur:{source_id}:EUR"),
            InlineKeyboardButton(text="🇵🇱 PLN", callback_data=f"chart_cur:{source_id}:PLN"),
        ],
        [
            InlineKeyboardButton(text="🇬🇧 GBP", callback_data=f"chart_cur:{source_id}:GBP"),
            InlineKeyboardButton(text="🇨🇭 CHF", callback_data=f"chart_cur:{source_id}:CHF"),
            InlineKeyboardButton(text="🇨🇦 CAD", callback_data=f"chart_cur:{source_id}:CAD"),
        ],
    ]
    if len(sources) > 1:
        rows.append(
            [
                InlineKeyboardButton(
                    text=("• " if s.id == source_id else "") + s.name[:18],
                    callback_data=f"chart_src:{s.id}",
                )
                for s in sources[:4]
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def chart_period_picker_keyboard(source_id: str, currency: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="24 год", callback_data=f"chart:{source_id}:{currency}:1d"),
                InlineKeyboardButton(text="7 днів", callback_data=f"chart:{source_id}:{currency}:7d"),
                InlineKeyboardButton(text="30 днів", callback_data=f"chart:{source_id}:{currency}:30d"),
                InlineKeyboardButton(text="6 міс.", callback_data=f"chart:{source_id}:{currency}:6m"),
            ],
            [
                InlineKeyboardButton(text="1 рік", callback_data=f"chart:{source_id}:{currency}:1y"),
                InlineKeyboardButton(text="2 роки", callback_data=f"chart:{source_id}:{currency}:2y"),
                InlineKeyboardButton(text="3 роки", callback_data=f"chart:{source_id}:{currency}:3y"),
                InlineKeyboardButton(text="Весь час", callback_data=f"chart:{source_id}:{currency}:all"),
            ],
            [InlineKeyboardButton(text="⬅️ Інша валюта", callback_data=f"chart_src:{source_id}")],
        ]
    )


def settings_inline_keyboard(alerts_enabled: bool) -> InlineKeyboardMarkup:
    toggle_text = "🔕 Вимкнути алерти" if alerts_enabled else "🔔 Увімкнути алерти"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=toggle_text, callback_data="toggle_alerts")]]
    )


def build_router(
    config: Config,
    storage: RateStorage,
    sync_all_callback: Callable[[], Awaitable[int]],
) -> Router:
    router = Router()

    def is_allowed(chat_id: int) -> bool:
        return not config.allowed_chat_ids or chat_id in config.allowed_chat_ids

    def is_admin(chat_id: int) -> bool:
        return chat_id in config.admin_chat_ids

    async def require_admin(message: Message) -> bool:
        if is_admin(message.chat.id):
            return True
        await message.answer("⛔ Ця команда доступна лише адміністратору.")
        return False

    def default_source() -> SourceConfig | None:
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        return sources[0] if sources else None

    async def send_overview_or_detail(
        message: Message,
        *,
        source_id: str | None = None,
        force_refresh: bool = False,
    ) -> None:
        chat_id = message.chat.id
        if not is_allowed(chat_id):
            await message.answer("⛔ Доступ обмежено.")
            return

        user = storage.ensure_user(chat_id)
        if force_refresh:
            try:
                await sync_all_callback()
            except Exception as exc:
                logger.warning("Manual refresh failed: %s", exc)
                await message.answer("⚠️ Частина джерел не відповіла, показую останні збережені дані.")

        sources = storage.list_sources(enabled_only=True)
        if not sources:
            await message.answer(
                "📡 Немає активних джерел. Додайте через <code>/add @obmen24Lviv</code> або <code>/sources</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

        if source_id is not None:
            src = storage.get_source(source_id)
            if src is None:
                await message.answer(f"⚠️ Джерело <code>{source_id}</code> не знайдено. Див. /sources.", parse_mode=ParseMode.HTML)
                return
            snap = storage.get_latest_snapshot(src.id)
            if snap is None:
                await message.answer(f"😕 Для <b>{src.name}</b> ще немає даних.", parse_mode=ParseMode.HTML)
                return
            prev = storage.get_previous_snapshot(snap.id, source_id=src.id)
            day_start = storage.get_first_snapshot_for_local_day(
                config.timezone, source_id=src.id, reference_utc=snap.posted_at
            )
            text = format_source_detail(
                src, snap, previous=prev, day_start=day_start, user=user, tz=config.timezone
            )
            await message.answer(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=source_detail_keyboard(src.id),
            )
            return

        snapshots = storage.get_latest_snapshots_by_source()
        if not snapshots:
            await sync_all_callback()
            snapshots = storage.get_latest_snapshots_by_source()

        if len(sources) == 1 and sources[0].id in snapshots:
            src = sources[0]
            snap = snapshots[src.id]
            prev = storage.get_previous_snapshot(snap.id, source_id=src.id)
            day_start = storage.get_first_snapshot_for_local_day(
                config.timezone, source_id=src.id, reference_utc=snap.posted_at
            )
            text = format_source_detail(
                src, snap, previous=prev, day_start=day_start, user=user, tz=config.timezone
            )
            await message.answer(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=main_reply_keyboard(),
            )
            return

        text = format_all_sources_overview(
            sources, snapshots, user=user, tz=config.timezone
        )
        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=sources_rate_keyboard(sources),
        )

    @router.message(Command("start"))
    async def cmd_start(message: Message) -> None:
        if not is_allowed(message.chat.id):
            await message.answer("⛔ Доступ обмежено.")
            return
        user = storage.ensure_user(message.chat.id)
        active = storage.list_sources(enabled_only=True)
        await message.answer(
            f"👋 Привіт! Я універсальний бот моніторингу курсів валют.\n\n"
            f"• Активних джерел: <b>{len(active)}</b> (Telegram-канали, Мінфін, сайти)\n"
            f"• Перевіряю автоматично кожні <b>{config.poll_interval_seconds} с</b>\n"
            f"• Рахую <b>USD новий</b> (+{user.new_usd_buy_offset:.2f}/+{user.new_usd_sell_offset:.2f} грн)\n"
            f"• Показую конкретні обмінники, банки, адреси та найкращі курси (/compare)\n"
            f"• Додати будь-яке нове джерело: <code>/add &lt;URL або @канал&gt;</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=main_reply_keyboard(),
        )
        await send_overview_or_detail(message)

    @router.message(Command("help"))
    @router.message(F.text == BTN_HELP)
    async def cmd_help(message: Message) -> None:
        if not is_allowed(message.chat.id):
            return
        await message.answer(
            "📖 <b>Команди бота</b>\n\n"
            "• /rate [source_id] — курси зараз (можна просто написати <code>1000 eur</code> для калькулятора!)\n"
            "• /goal здати EUR 50 — розумна ціль (здати/купити + стеження за ще кращим курсом)\n"
            "• /goals — усі цілі та скільки до них залишилось\n"
            "• /analyze [USD|EUR|PLN] — аналітика ринку (НБУ, спред, EUR/USD, новини + AI)\n"
            "• /bag [add 1000 EUR 47.50] — портфель («по чому брав» і поточний плюс/мінус)\n"
            "• /calc 500 USD — швидкий калькулятор (або просто пиши суму в чат)\n"
            "• /stats [ВАЛЮТА] [1d|7d|30d] — статистика | /chart — PNG-графік\n"
            "• /digest [on|off|now|09:00 19:30] — ранковий/вечірній підсумок\n"
            "• /export [ВАЛЮТА] — вивантажити історію в CSV (Excel)\n"
            "• /backup — зробити і скачати резервну копію БД\n"
            "• /sources, /add, /compare — керування джерелами та порівняння\n"
            "• /offset, /alerts, /extremum, /settings — налаштування",
            parse_mode=ParseMode.HTML,
            reply_markup=main_reply_keyboard(),
        )

    @router.message(Command("rate"))
    @router.message(F.text == BTN_RATE)
    async def cmd_rate(message: Message, command: CommandObject | None = None) -> None:
        arg = (command.args or "").strip() if command else ""
        await send_overview_or_detail(message, source_id=arg or None, force_refresh=False)

    @router.message(Command("refresh"))
    @router.message(F.text == BTN_REFRESH)
    async def cmd_refresh(message: Message) -> None:
        await send_overview_or_detail(message, force_refresh=True)

    @router.callback_query(F.data == "src_overview")
    async def cb_src_overview(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        user = storage.ensure_user(callback.message.chat.id)
        sources = storage.list_sources(enabled_only=True)
        snapshots = storage.get_latest_snapshots_by_source()
        text = format_all_sources_overview(sources, snapshots, user=user, tz=config.timezone)
        try:
            await callback.message.edit_text(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=sources_rate_keyboard(sources),
            )
        except Exception:
            await callback.message.answer(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=sources_rate_keyboard(sources),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("src_detail:"))
    async def cb_src_detail(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        source_id = callback.data.split(":", 1)[1]
        src = storage.get_source(source_id)
        if src is None:
            await callback.answer("Джерело не знайдено", show_alert=True)
            return
        snap = storage.get_latest_snapshot(src.id)
        if snap is None:
            await callback.answer("Ще немає даних по цьому джерелу", show_alert=True)
            return
        user = storage.ensure_user(callback.message.chat.id)
        prev = storage.get_previous_snapshot(snap.id, source_id=src.id)
        day_start = storage.get_first_snapshot_for_local_day(
            config.timezone, source_id=src.id, reference_utc=snap.posted_at
        )
        text = format_source_detail(
            src, snap, previous=prev, day_start=day_start, user=user, tz=config.timezone
        )
        try:
            await callback.message.edit_text(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=source_detail_keyboard(src.id),
            )
        except Exception:
            await callback.message.answer(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=source_detail_keyboard(src.id),
            )
        await callback.answer()

    @router.message(Command("compare"))
    @router.message(F.text == BTN_COMPARE)
    async def cmd_compare(message: Message, command: CommandObject | None = None) -> None:
        if not is_allowed(message.chat.id):
            return
        user = storage.ensure_user(message.chat.id)
        arg = (command.args or "").strip().upper() if command else ""
        currency = arg if arg in SUPPORTED_CURRENCIES else "USD"
        sources = storage.list_sources(enabled_only=True)
        snapshots = storage.get_latest_snapshots_by_source()
        text = format_compare_currency(
            currency, sources, snapshots, user=user, tz=config.timezone
        )
        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=compare_currency_keyboard(),
        )

    @router.callback_query(F.data.startswith("compare:"))
    async def cb_compare(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        currency = callback.data.split(":", 1)[1].upper()
        user = storage.ensure_user(callback.message.chat.id)
        sources = storage.list_sources(enabled_only=True)
        snapshots = storage.get_latest_snapshots_by_source()
        text = format_compare_currency(
            currency, sources, snapshots, user=user, tz=config.timezone
        )
        try:
            await callback.message.edit_text(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=compare_currency_keyboard(),
            )
        except Exception:
            await callback.message.answer(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=compare_currency_keyboard(),
            )
        await callback.answer()

    @router.message(Command("whoami"))
    async def cmd_whoami(message: Message) -> None:
        role = "адміністратор" if is_admin(message.chat.id) else "користувач"
        await message.answer(
            f"🆔 Твій Telegram ID: <code>{message.chat.id}</code>\n"
            f"👤 Роль: <b>{role}</b>",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("sources"))
    @router.message(F.text == BTN_SOURCES)
    async def cmd_sources(message: Message) -> None:
        if not is_allowed(message.chat.id):
            return
        sources = storage.list_sources()
        text = format_sources_list(sources, config.timezone)
        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=sources_manage_keyboard(sources) if sources else None,
        )

    @router.callback_query(F.data.startswith("src_toggle:"))
    async def cb_src_toggle(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        if not is_admin(callback.message.chat.id):
            await callback.answer("⛔ Лише для адміністратора", show_alert=True)
            return
        source_id = callback.data.split(":", 1)[1]
        src = storage.get_source(source_id)
        if src is None:
            await callback.answer("Джерело не знайдено", show_alert=True)
            return
        storage.set_source_enabled(src.id, not src.enabled)
        sources = storage.list_sources()
        text = format_sources_list(sources, config.timezone)
        await callback.message.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=sources_manage_keyboard(sources),
        )
        await callback.answer("Оновлено")

    @router.message(Command("add"))
    async def cmd_add(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id) or not await require_admin(message):
            return
        raw = (command.args or "").strip()
        if not raw:
            await message.answer(
                "➕ <b>Додати нове джерело</b>\n\n"
                "Формат: <code>/add &lt;URL або @канал&gt; [Назва]</code>\n\n"
                "Приклади:\n"
                "• <code>/add @obmen24Lviv Обмін24 Львів</code>\n"
                "• <code>/add https://minfin.com.ua/ua/currency/auction/eur/buy/lvov/</code>\n"
                "• <code>/add https://minfin.com.ua/ua/currency/eur/</code>\n"
                "• <code>/add https://example.com/rates Мій сайт</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        parts = raw.split(maxsplit=1)
        target_url = parts[0]
        custom_name = parts[1] if len(parts) > 1 else None
        candidate = detect_source_from_input(target_url, custom_name=custom_name)

        status_msg = await message.answer(
            f"🔎 Перевіряю <b>{candidate.name}</b> (<code>{candidate.kind}</code>)...",
            parse_mode=ParseMode.HTML,
        )

        try:
            provider = create_provider(candidate)
            updates = await provider.fetch()
        except Exception as exc:
            await status_msg.edit_text(
                f"❌ Не вдалося завантажити сторінку:\n<code>{exc}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if not updates:
            await status_msg.edit_text(
                "⚠️ Сторінка відкрилась, але курсів валют не знайдено.\n"
                "Можливо, сайт рендерить курси через JavaScript або має нестандартну верстку — "
                "скинь посилання в чат, і ми додамо адаптер під нього."
            )
            return

        saved_src = storage.upsert_source(candidate)
        for upd in updates:
            storage.save_update_if_changed(upd)
        latest = updates[-1]
        storage.record_source_check(
            saved_src.id,
            error=None,
            external_ref=latest.external_ref,
            published_at=latest.published_at,
        )

        found_rates = ", ".join(
            f"{code} {r.buy:.2f}-{r.sell:.2f}" for code, r in latest.rates.items()
        )
        offers_info = f"\n📍 Знайдено пропозицій (обмінники/банки): <b>{len(latest.offers)}</b>" if latest.offers else ""
        await status_msg.edit_text(
            f"✅ Джерело додано та активовано!\n\n"
            f"{saved_src.icon} <b>{saved_src.name}</b>\n"
            f"🆔 ID: <code>{saved_src.id}</code> | Тип: <code>{saved_src.kind}</code>\n"
            f"💱 Валюти: <code>{found_rates}</code>{offers_info}",
            parse_mode=ParseMode.HTML,
            reply_markup=source_detail_keyboard(saved_src.id),
        )

    @router.message(Command("remove"))
    async def cmd_remove(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id) or not await require_admin(message):
            return
        sid = (command.args or "").strip()
        if not sid:
            await message.answer("⚠️ Вкажіть ID джерела: <code>/remove source_id</code> (див. /sources)", parse_mode=ParseMode.HTML)
            return
        if storage.delete_source(sid):
            await message.answer(f"🗑 Джерело <code>{sid}</code> видалено (історія в БД збережена).", parse_mode=ParseMode.HTML)
        else:
            await message.answer(f"⚠️ Джерело <code>{sid}</code> не знайдено.", parse_mode=ParseMode.HTML)

    @router.message(Command("stats"))
    @router.message(F.text == BTN_STATS)
    async def cmd_stats(message: Message, command: CommandObject | None = None) -> None:
        if not is_allowed(message.chat.id):
            return
        user = storage.ensure_user(message.chat.id)
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        src_map = {s.id: s for s in sources}
        args = (command.args or "").split() if command else []

        selected_src = default_source()
        if selected_src is None:
            await message.answer("📊 Немає налаштованих джерел.")
            return

        # Step 1: when opened via button or bare /stats, let user pick currency first
        if not args:
            await message.answer(
                f"📊 <b>Статистика</b> ({selected_src.name})\n\n"
                f"Крок 1/2: оберіть валюту (або всі валюти одразу):",
                parse_mode=ParseMode.HTML,
                reply_markup=stats_currency_picker_keyboard(selected_src.id, sources),
            )
            return

        currency: str | None = None
        period_delta: timedelta | None = timedelta(days=7)
        label = "7 днів"
        for arg in args:
            if arg in src_map:
                selected_src = src_map[arg]
            elif arg.upper() in SUPPORTED_CURRENCIES:
                currency = arg.upper()
            else:
                parsed_p = parse_period(arg)
                if parsed_p is not None:
                    _, period_delta, label = parsed_p

        since_utc = datetime.now(timezone.utc) - period_delta if period_delta is not None else None

        if currency:
            st = storage.get_currency_stats(currency, since_utc=since_utc, source_id=selected_src.id)
            if st is None:
                await message.answer(f"📊 Немає даних по {currency} для {selected_src.name}.")
                return
            text = format_currency_stats(
                st,
                source_name=selected_src.name,
                period_label=label,
                user=user,
                show_new_usd=selected_src.apply_new_usd_offset,
            )
            target_code = currency
        else:
            all_stats = storage.get_all_stats(since_utc=since_utc, source_id=selected_src.id)
            text = format_stats_summary(
                all_stats,
                source_name=selected_src.name,
                period_label=label,
                user=user,
                show_new_usd=selected_src.apply_new_usd_offset,
            )
            target_code = "ALL"

        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=stats_period_keyboard(selected_src.id, sources, target=target_code),
        )

    @router.callback_query(F.data.startswith("stats_src:"))
    async def cb_stats_src(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        source_id = callback.data.split(":", 1)[1]
        src = storage.get_source(source_id) or default_source()
        if src is None:
            await callback.answer()
            return
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        await callback.message.edit_text(
            f"📊 <b>Статистика</b> ({src.name})\n\n"
            f"Крок 1/2: оберіть валюту (або всі валюти одразу):",
            parse_mode=ParseMode.HTML,
            reply_markup=stats_currency_picker_keyboard(src.id, sources),
        )
        await callback.answer()

    @router.callback_query(F.data.startswith("stats_cur:"))
    async def cb_stats_cur(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        _, source_id, target = callback.data.split(":")
        src = storage.get_source(source_id) or default_source()
        if src is None:
            await callback.answer()
            return
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        target_label = "усіх валют" if target == "ALL" else target
        await callback.message.edit_text(
            f"📊 <b>Статистика для {target_label}</b> ({src.name})\n\n"
            f"Крок 2/2: оберіть проміжок часу:",
            parse_mode=ParseMode.HTML,
            reply_markup=stats_period_keyboard(src.id, sources, target=target),
        )
        await callback.answer()

    @router.callback_query(F.data.startswith("stats:"))
    async def cb_stats(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        user = storage.ensure_user(callback.message.chat.id)
        _, source_id, target, period_key = callback.data.split(":")
        src = storage.get_source(source_id) or default_source()
        if src is None:
            await callback.answer("Джерело не знайдено", show_alert=True)
            return
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        parsed_p = parse_period(period_key) or ("7d", timedelta(days=7), "7 днів")
        _, delta, label = parsed_p
        since_utc = datetime.now(timezone.utc) - delta if delta is not None else None

        if target == "ALL":
            text = format_stats_summary(
                storage.get_all_stats(since_utc=since_utc, source_id=src.id),
                source_name=src.name,
                period_label=label,
                user=user,
                show_new_usd=src.apply_new_usd_offset,
            )
        else:
            st = storage.get_currency_stats(target, since_utc=since_utc, source_id=src.id)
            text = (
                format_currency_stats(
                    st,
                    source_name=src.name,
                    period_label=label,
                    user=user,
                    show_new_usd=src.apply_new_usd_offset,
                )
                if st
                else f"📊 Немає даних по {target} для {src.name}."
            )

        kb = stats_period_keyboard(src.id, sources, target=target)
        try:
            await callback.message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            await callback.message.answer(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        await callback.answer()

    async def _send_chart(
        chat_id: int, target_msg: Message, source: SourceConfig, currency: str, period_key: str
    ) -> None:
        user = storage.ensure_user(chat_id)
        parsed_p = parse_period(period_key) or ("7d", timedelta(days=7), "7 днів")
        norm_key, delta, label = parsed_p
        since_utc = datetime.now(timezone.utc) - delta if delta is not None else None
        points = storage.get_currency_history(currency, source_id=source.id, since_utc=since_utc)
        if not points:
            points = storage.get_currency_history(currency, source_id=source.id, limit=20)
        if not points:
            await target_msg.answer(
                f"📈 Ще немає даних по {currency} для <b>{source.name}</b>.",
                parse_mode=ParseMode.HTML,
            )
            return

        png_bytes = render_currency_chart(
            currency,
            points,
            config.timezone,
            source_name=source.name,
            period_label=label,
            new_usd_buy_offset=user.new_usd_buy_offset,
            new_usd_sell_offset=user.new_usd_sell_offset,
            show_new_usd=source.apply_new_usd_offset,
        )
        photo = BufferedInputFile(png_bytes, filename=f"{source.id}_{currency.lower()}_{norm_key}.png")
        first_dt = points[0][0].astimezone(config.timezone).strftime("%d.%m.%Y")
        caption = f"📈 <b>{currency} — {source.name}</b> за {label} ({len(points)} точок, дані з {first_dt})"
        if len(points) == 1:
            caption += "\n<i>Поки що 1 точка — графік наповниться автоматично при нових оновленнях.</i>"
        await target_msg.answer_photo(photo=photo, caption=caption, parse_mode=ParseMode.HTML)

    @router.message(Command("chart"))
    async def cmd_chart(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        src_map = {s.id: s for s in sources}
        args = (command.args or "").split()

        selected_src = default_source()
        if selected_src is None:
            await message.answer("📈 Немає налаштованих джерел.")
            return

        if not args:
            await message.answer(
                f"📈 <b>Графік</b> ({selected_src.name})\n\nКрок 1/2: оберіть валюту:",
                parse_mode=ParseMode.HTML,
                reply_markup=chart_currency_picker_keyboard(selected_src.id, sources),
            )
            return

        currency = "USD"
        period_key = "7d"
        for arg in args:
            if arg in src_map:
                selected_src = src_map[arg]
            elif arg.upper() in SUPPORTED_CURRENCIES:
                currency = arg.upper()
            elif parse_period(arg) is not None:
                period_key = parse_period(arg)[0]

        await _send_chart(message.chat.id, message, selected_src, currency, period_key)

    @router.message(F.text == BTN_CHART)
    async def btn_chart(message: Message) -> None:
        if not is_allowed(message.chat.id):
            return
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        src = default_source()
        if src is None:
            await message.answer("📈 Немає налаштованих джерел.")
            return
        await message.answer(
            f"📈 <b>Графік</b> ({src.name})\n\nКрок 1/2: оберіть валюту:",
            parse_mode=ParseMode.HTML,
            reply_markup=chart_currency_picker_keyboard(src.id, sources),
        )

    @router.callback_query(F.data.startswith("chart_src:"))
    async def cb_chart_src(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        source_id = callback.data.split(":", 1)[1]
        src = storage.get_source(source_id) or default_source()
        if src is None:
            await callback.answer()
            return
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        await callback.message.edit_text(
            f"📈 <b>Графік</b> ({src.name})\n\nКрок 1/2: оберіть валюту:",
            parse_mode=ParseMode.HTML,
            reply_markup=chart_currency_picker_keyboard(src.id, sources),
        )
        await callback.answer()

    @router.callback_query(F.data.startswith("chart_cur:"))
    async def cb_chart_cur(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        _, source_id, currency = callback.data.split(":")
        src = storage.get_source(source_id) or default_source()
        if src is None:
            await callback.answer()
            return
        await callback.message.edit_text(
            f"📈 <b>Графік {currency}</b> ({src.name})\n\nКрок 2/2: оберіть проміжок часу:",
            parse_mode=ParseMode.HTML,
            reply_markup=chart_period_picker_keyboard(src.id, currency),
        )
        await callback.answer()

    @router.callback_query(F.data.startswith("chart:"))
    async def cb_chart(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        _, source_id, currency, period_key = callback.data.split(":")
        src = storage.get_source(source_id) or default_source()
        if src is None:
            await callback.answer("Джерело не знайдено", show_alert=True)
            return
        await callback.answer("Малюю графік...")
        await _send_chart(callback.message.chat.id, callback.message, src, currency, period_key)

    @router.message(Command("history"))
    async def cmd_history(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        user = storage.ensure_user(message.chat.id)
        sources = storage.list_sources(enabled_only=True) or storage.list_sources()
        src_map = {s.id: s for s in sources}
        args = (command.args or "").split()

        selected_src = default_source()
        currency = "USD"
        limit = 10
        for arg in args:
            if arg in src_map:
                selected_src = src_map[arg]
            elif arg.upper() in SUPPORTED_CURRENCIES:
                currency = arg.upper()
            elif arg.isdigit():
                limit = max(1, min(50, int(arg)))

        if selected_src is None:
            await message.answer("📜 Немає налаштованих джерел.")
            return
        points = storage.get_currency_history(currency, source_id=selected_src.id, limit=limit)
        text = format_history(
            currency,
            points,
            source_name=selected_src.name,
            tz=config.timezone,
            user=user,
            show_new_usd=selected_src.apply_new_usd_offset,
        )
        await message.answer(text, parse_mode=ParseMode.HTML)

    @router.message(Command("offset"))
    async def cmd_offset(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        user = storage.ensure_user(message.chat.id)
        args = (command.args or "").split()
        if not args:
            await message.answer(
                f"💵 Поточна надбавка на <b>USD новий</b>:\n"
                f"• Купівля: <code>+{user.new_usd_buy_offset:.2f}</code> грн\n"
                f"• Продаж: <code>+{user.new_usd_sell_offset:.2f}</code> грн\n\n"
                f"Змінити:\n"
                f"<code>/offset 0.15</code> — однакова для купівлі й продажу\n"
                f"<code>/offset 0.10 0.15</code> — окремо для купівлі й продажу",
                parse_mode=ParseMode.HTML,
            )
            return

        try:
            buy_off = float(args[0].replace(",", "."))
            sell_off = float(args[1].replace(",", ".")) if len(args) > 1 else buy_off
            if not (-5.0 <= buy_off <= 5.0 and -5.0 <= sell_off <= 5.0):
                raise ValueError("out of range")
        except ValueError:
            await message.answer(
                "⚠️ Вкажіть число, наприклад: <code>/offset 0.10</code> або <code>/offset 0.10 0.15</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        updated = storage.update_user_offsets(message.chat.id, buy_off, sell_off)
        await message.answer(
            f"✅ Надбавку на <b>USD новий</b> оновлено:\n"
            f"• Купівля: <code>+{updated.new_usd_buy_offset:.2f}</code> грн\n"
            f"• Продаж: <code>+{updated.new_usd_sell_offset:.2f}</code> грн",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("alerts"))
    async def cmd_alerts(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        user = storage.ensure_user(message.chat.id)
        args = (command.args or "").split()
        if not args:
            status = "увімкнені" if user.alerts_enabled else "вимкнені"
            await message.answer(
                f"🔔 Алерти зараз <b>{status}</b>.\n"
                f"• Поріг за оновлення: <code>±{user.step_alert_pct:.2f}%</code>\n"
                f"• Поріг за день: <code>±{user.daily_alert_pct:.2f}%</code>\n\n"
                f"Приклади:\n"
                f"<code>/alerts on</code> або <code>/alerts off</code>\n"
                f"<code>/alerts 0.4 1.0</code> — крок 0.4%, день 1.0%",
                parse_mode=ParseMode.HTML,
            )
            return

        first = args[0].lower()
        if first in ("on", "1", "true", "увімк"):
            storage.update_user_alerts_enabled(message.chat.id, True)
            await message.answer("🔔 Сповіщення про сильний рух <b>увімкнено</b>.", parse_mode=ParseMode.HTML)
            return
        if first in ("off", "0", "false", "вимк"):
            storage.update_user_alerts_enabled(message.chat.id, False)
            await message.answer("🔕 Сповіщення про сильний рух <b>вимкнено</b>.", parse_mode=ParseMode.HTML)
            return

        try:
            step_pct = float(args[0].replace(",", ".").rstrip("%"))
            daily_pct = (
                float(args[1].replace(",", ".").rstrip("%"))
                if len(args) > 1
                else user.daily_alert_pct
            )
            if not (0.05 <= step_pct <= 20.0 and 0.05 <= daily_pct <= 50.0):
                raise ValueError("out of range")
        except ValueError:
            await message.answer(
                "⚠️ Невірний формат. Приклад: <code>/alerts 0.5 1.0</code> або <code>/alerts off</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        updated = storage.update_user_thresholds(message.chat.id, step_pct, daily_pct)
        storage.update_user_alerts_enabled(message.chat.id, True)
        await message.answer(
            f"✅ Пороги алертів оновлено (сповіщення увімкнено):\n"
            f"• За одне оновлення: <code>±{updated.step_alert_pct:.2f}%</code>\n"
            f"• Сумарно за день: <code>±{updated.daily_alert_pct:.2f}%</code>",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("currencies"))
    async def cmd_currencies(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        args = (command.args or "").split()
        if not args:
            user = storage.ensure_user(message.chat.id)
            await message.answer(
                f"💱 Поточні валюти для алертів: <code>{', '.join(user.alert_currencies)}</code>\n"
                f"Доступні: <code>{', '.join(SUPPORTED_CURRENCIES)}</code>\n"
                f"Приклад: <code>/currencies USD EUR PLN</code> або <code>/currencies all</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if args[0].lower() == "all":
            chosen = list(SUPPORTED_CURRENCIES)
        else:
            chosen = [a.upper() for a in args if a.upper() in SUPPORTED_CURRENCIES]
            if not chosen:
                await message.answer(
                    f"⚠️ Не впізнав валюти. Доступні: <code>{', '.join(SUPPORTED_CURRENCIES)}</code>",
                    parse_mode=ParseMode.HTML,
                )
                return

        updated = storage.update_user_currencies(message.chat.id, chosen)
        await message.answer(
            f"✅ Алерти активні для: <code>{', '.join(updated.alert_currencies)}</code>",
            parse_mode=ParseMode.HTML,
        )

    async def _send_goals_overview(message: Message) -> None:
        user = storage.ensure_user(message.chat.id)
        watches = storage.list_watches(message.chat.id)
        sources = storage.list_sources()
        snapshots = storage.get_latest_snapshots_by_source()
        text = format_goals_list(watches, sources=sources, snapshots=snapshots, user=user)
        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=goals_manage_keyboard(watches),
        )

    @router.message(Command("goals"))
    @router.message(F.text == BTN_GOALS)
    async def cmd_goals(message: Message) -> None:
        if not is_allowed(message.chat.id):
            return
        await _send_goals_overview(message)

    @router.message(Command("goal"))
    async def cmd_goal(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        storage.ensure_user(message.chat.id)
        raw = (command.args or "").strip()
        if not raw:
            await _send_goals_overview(message)
            return

        parts = raw.split()
        if len(parts) < 3:
            await message.answer(
                "🎯 <b>Як задати ціль:</b>\n\n"
                "• <code>/goal здати EUR 50</code> — коли можна здати EUR по 50.00+\n"
                "• <code>/goal купити USD_NEW 44.8</code> — коли новий USD ≤ 44.80\n"
                "• <code>/goal здати EUR 50 на відпустку</code> — з нотаткою\n\n"
                "<i>Бот повідомить при досягненні цілі й підказуватиме, якщо курс стане ще вигіднішим, "
                "доки не натиснеш «Вже обміняв».</i>",
                parse_mode=ParseMode.HTML,
            )
            return

        action_word = parts[0].lower()
        cur_raw = parts[1].upper()
        target_raw = parts[2]
        note = " ".join(parts[3:]).strip()

        if action_word in ("sell", "здати", "продати", "збути", "sell_my", "high"):
            side, op, action_ua = "buy", ">=", "Здати"
        elif action_word in ("buy", "купити", "взяти", "buy_my", "low"):
            side, op, action_ua = "sell", "<=", "Купити"
        else:
            await message.answer(
                "⚠️ Першим словом вкажіть <code>здати</code> або <code>купити</code>.\n"
                "Наприклад: <code>/goal здати EUR 50</code> або <code>/goal купити USD_NEW 44.8</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        cur_aliases = {
            "ДОЛАР": "USD",
            "ДОЛАРИ": "USD",
            "БАКС": "USD",
            "НОВИЙ": "USD_NEW",
            "USD+": "USD_NEW",
            "ЄВРО": "EUR",
            "ЕВРО": "EUR",
            "ЗЛОТИЙ": "PLN",
            "ЗЛОТІ": "PLN",
            "ФУНТ": "GBP",
            "ФРАНК": "CHF",
        }
        cur = cur_aliases.get(cur_raw, cur_raw)
        valid_cur = set(SUPPORTED_CURRENCIES) | {"USD_NEW"}
        if cur not in valid_cur:
            await message.answer(
                "⚠️ Невідома валюта. Доступні: " + ", ".join(sorted(valid_cur))
            )
            return

        try:
            target = float(target_raw.replace(",", ".").rstrip("+"))
            if target <= 0:
                raise ValueError
        except ValueError:
            await message.answer("⚠️ Цільовий курс має бути додатним числом, наприклад <code>50</code> або <code>44.80</code>.", parse_mode=ParseMode.HTML)
            return

        watch = storage.add_watch(
            message.chat.id,
            cur,
            side,
            op,
            target,
            source_id="*",
            keep_tracking=True,
            note=note,
        )
        cur_display = "USD новий" if watch.currency == "USD_NEW" else watch.currency
        note_line = f"\n📝 Нотатка: <i>{escape(note)}</i>" if note else ""
        await message.answer(
            f"✅ Ціль <b>#{watch.id}</b> збережено!\n\n"
            f"🎯 <b>{action_ua} {cur_display}</b> за курсом <code>{fmt_op(watch.operator)} {watch.target:.2f}</code>{note_line}\n"
            f"<i>Повідомлю щойно курс дійде до {watch.target:.2f}, і підкажу, якщо піде ще вигідніше.</i>",
            parse_mode=ParseMode.HTML,
        )

    @router.callback_query(F.data.startswith("goal_del:"))
    async def cb_goal_del(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        raw_id = callback.data.split(":", 1)[1]
        if not raw_id.isdigit():
            await callback.answer()
            return
        chat_id = callback.message.chat.id
        removed = storage.remove_watch(chat_id, int(raw_id))
        if not removed:
            await callback.answer("Ціль вже видалена")
            return
        await callback.answer("Ціль закрито ✅")
        # If clicked from goals list, refresh the list; if from alert message, remove button
        if callback.message.text and "Твої цілі по курсу" in callback.message.text:
            user = storage.ensure_user(chat_id)
            watches = storage.list_watches(chat_id)
            sources = storage.list_sources()
            snapshots = storage.get_latest_snapshots_by_source()
            text = format_goals_list(watches, sources=sources, snapshots=snapshots, user=user)
            await callback.message.edit_text(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=goals_manage_keyboard(watches),
            )
        else:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass

    @router.message(Command("watch"))
    async def cmd_watch(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        storage.ensure_user(message.chat.id)
        args = (command.args or "").split()

        # Supports:
        #   /watch USD sell <= 45.0                (any source "*", one-shot)
        #   /watch obmen24_lviv USD sell <= 45.0   (specific source)
        source_id = "*"
        if len(args) == 5:
            if storage.get_source(args[0]) is None and args[0] != "*":
                await message.answer(f"⚠️ Джерело <code>{args[0]}</code> не знайдено.", parse_mode=ParseMode.HTML)
                return
            source_id = args[0]
            args = args[1:]

        if len(args) != 4:
            await message.answer(
                "🎯 Формат: <code>/watch [source_id] ВАЛЮТА buy|sell &lt;=|&gt;= ЦІНА</code>\n"
                "Або простіше: <code>/goal здати EUR 50</code> / <code>/goal купити USD_NEW 44.8</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        cur, side, op, raw_target = args
        cur = cur.upper()
        side = side.lower()
        valid_cur = set(SUPPORTED_CURRENCIES) | {"USD_NEW"}
        if cur not in valid_cur or side not in ("buy", "sell") or op not in ("<=", ">="):
            await message.answer(
                "⚠️ Перевірте параметри. Валюти: "
                + ", ".join(sorted(valid_cur))
                + "; сторона: buy або sell; умова: &lt;= або &gt;=",
                parse_mode=ParseMode.HTML,
            )
            return

        try:
            target = float(raw_target.replace(",", "."))
            if target <= 0:
                raise ValueError
        except ValueError:
            await message.answer("⚠️ Ціна має бути додатним числом.")
            return

        watch = storage.add_watch(
            message.chat.id, cur, side, op, target, source_id=source_id, keep_tracking=False
        )
        src_hint = "будь-яке джерело" if source_id == "*" else source_id
        await message.answer(
            f"✅ Одноразовий алерт #{watch.id} створено: <b>{watch.currency}</b> ({watch.side}) "
            f"<code>{fmt_op(watch.operator)} {watch.target:.2f}</code> <i>[{escape(src_hint)}]</i>",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("watches"))
    async def cmd_watches(message: Message) -> None:
        if not is_allowed(message.chat.id):
            return
        await _send_goals_overview(message)

    @router.message(Command("unwatch"))
    async def cmd_unwatch(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        raw = (command.args or "").strip()
        if not raw.isdigit():
            await message.answer(
                "⚠️ Вкажіть номер алерту, наприклад: <code>/unwatch 1</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        if storage.remove_watch(message.chat.id, int(raw)):
            await message.answer(f"🗑 Цільовий алерт #{raw} видалено.")
        else:
            await message.answer(f"⚠️ Алерт #{raw} не знайдено.")

    @router.message(Command("settings"))
    @router.message(F.text == BTN_SETTINGS)
    async def cmd_settings(message: Message) -> None:
        if not is_allowed(message.chat.id):
            return
        user = storage.ensure_user(message.chat.id)
        watches = storage.list_watches(message.chat.id)
        sources = storage.list_sources()
        text = format_settings(user, watches, sources, config)
        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=settings_inline_keyboard(user.alerts_enabled),
        )

    @router.callback_query(F.data == "toggle_alerts")
    async def cb_toggle_alerts(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        chat_id = callback.message.chat.id
        user = storage.ensure_user(chat_id)
        updated = storage.update_user_alerts_enabled(chat_id, not user.alerts_enabled)
        watches = storage.list_watches(chat_id)
        sources = storage.list_sources()
        text = format_settings(updated, watches, sources, config)
        await callback.message.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=settings_inline_keyboard(updated.alerts_enabled),
        )
        await callback.answer("Оновлено")

    # ── Analytics (/analyze) ──────────────────────────────────────────────────

    async def _run_analyze(target_msg: Message, currency: str) -> None:
        src = default_source()
        snap = storage.get_latest_snapshot(src.id) if src else None
        wait_msg = await target_msg.answer(
            f"🧠 Збираю дані НБУ, статистику та свіжі новини для <b>{currency}</b>...",
            parse_mode=ParseMode.HTML,
        )
        try:
            analysis = await build_market_analysis(
                currency,
                source=src,
                snapshot=snap,
                storage=storage,
                tz=config.timezone,
                gemini_api_key=config.gemini_api_key,
                gemini_model=config.gemini_model,
            )
            text = format_market_analysis(analysis)
            await wait_msg.edit_text(
                text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=analyze_currency_keyboard(),
            )
        except Exception as exc:
            logger.error("Analyze failed for %s: %s", currency, exc)
            await wait_msg.edit_text(f"⚠️ Помилка аналізу: {exc}")

    @router.message(Command("analyze"))
    async def cmd_analyze(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        arg = (command.args or "").strip().upper()
        currency = arg if arg in SUPPORTED_CURRENCIES else "USD"
        await _run_analyze(message, currency)

    @router.message(F.text == BTN_ANALYZE)
    async def btn_analyze(message: Message) -> None:
        if not is_allowed(message.chat.id):
            return
        await message.answer(
            "🧠 Оберіть валюту для розбору (НБУ + відрив готівки + спред + новини):",
            reply_markup=analyze_currency_keyboard(),
        )

    @router.callback_query(F.data.startswith("analyze:"))
    async def cb_analyze(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        currency = callback.data.split(":", 1)[1].upper()
        await callback.answer("Аналізую...")
        await _run_analyze(callback.message, currency)

    # ── Portfolio (/bag, /portfolio) ──────────────────────────────────────────

    async def _send_portfolio(message: Message) -> None:
        user = storage.ensure_user(message.chat.id)
        entries = storage.list_portfolio_entries(message.chat.id)
        src = default_source()
        snap = storage.get_latest_snapshot(src.id) if src else None
        text = format_portfolio(entries, source=src, snapshot=snap, user=user)
        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=portfolio_manage_keyboard(entries),
        )

    @router.message(Command("bag"))
    @router.message(Command("portfolio"))
    @router.message(F.text == BTN_PORTFOLIO)
    async def cmd_bag(message: Message, command: CommandObject | None = None) -> None:
        if not is_allowed(message.chat.id):
            return
        storage.ensure_user(message.chat.id)
        raw = (command.args or "").strip() if command else ""
        if not raw:
            await _send_portfolio(message)
            return

        parts = raw.split()
        cmd = parts[0].lower()
        if cmd in ("del", "rm", "remove", "delete") and len(parts) >= 2 and parts[1].isdigit():
            if storage.remove_portfolio_entry(message.chat.id, int(parts[1])):
                await message.answer(f"🗑 Запис #{parts[1]} видалено з портфеля.")
            else:
                await message.answer(f"⚠️ Запис #{parts[1]} не знайдено.")
            return

        if cmd == "add":
            parts = parts[1:]

        if len(parts) < 3:
            await message.answer(
                "💼 Формат: <code>/bag add СУМА ВАЛЮТА КУРС_ВХОДУ [нотатка]</code>\n"
                "Приклад: <code>/bag add 1000 EUR 47.50 на авто</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        cur_aliases = {
            "ДОЛАР": "USD",
            "НОВИЙ": "USD_NEW",
            "USD+": "USD_NEW",
            "ЄВРО": "EUR",
            "ЕВРО": "EUR",
            "ЗЛОТИЙ": "PLN",
        }
        cur = cur_aliases.get(parts[1].upper(), parts[1].upper())
        valid_cur = set(SUPPORTED_CURRENCIES) | {"USD_NEW"}
        try:
            amount = float(parts[0].replace(",", "."))
            entry_rate = float(parts[2].replace(",", "."))
            if amount <= 0 or entry_rate <= 0 or cur not in valid_cur:
                raise ValueError
        except ValueError:
            await message.answer(
                "⚠️ Перевірте формат: <code>/bag add 1000 EUR 47.50</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        note = " ".join(parts[3:]).strip()
        entry = storage.add_portfolio_entry(
            message.chat.id, cur, amount, entry_rate, note=note
        )
        await message.answer(
            f"✅ Додано в портфель <b>#{entry.id}</b>: <code>{entry.amount:g} {entry.currency}</code> "
            f"по курсу <code>{entry.entry_rate:.2f}</code>.",
            parse_mode=ParseMode.HTML,
        )
        await _send_portfolio(message)

    @router.callback_query(F.data.startswith("bag_del:"))
    async def cb_bag_del(callback: CallbackQuery) -> None:
        if callback.message is None or not is_allowed(callback.message.chat.id):
            await callback.answer()
            return
        raw_id = callback.data.split(":", 1)[1]
        if not raw_id.isdigit():
            await callback.answer()
            return
        chat_id = callback.message.chat.id
        if not storage.remove_portfolio_entry(chat_id, int(raw_id)):
            await callback.answer("Запис уже видалено")
            return
        await callback.answer("Видалено 🗑")
        user = storage.ensure_user(chat_id)
        entries = storage.list_portfolio_entries(chat_id)
        src = default_source()
        snap = storage.get_latest_snapshot(src.id) if src else None
        text = format_portfolio(entries, source=src, snapshot=snap, user=user)
        await callback.message.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=portfolio_manage_keyboard(entries),
        )

    # ── Digest & Extremum Alerts ──────────────────────────────────────────────

    @router.message(Command("digest"))
    async def cmd_digest(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        user = storage.ensure_user(message.chat.id)
        args = (command.args or "").split()

        if not args:
            status = f"увімкнений ({', '.join(user.digest_times)})" if user.digest_enabled else "вимкнений"
            await message.answer(
                f"🗞 Щоденний дайджест зараз <b>{status}</b>.\n\n"
                f"Команди:\n"
                f"• <code>/digest on</code> — увімкнути ({', '.join(user.digest_times)})\n"
                f"• <code>/digest on 09:00 19:30</code> — увімкнути на свій час\n"
                f"• <code>/digest off</code> — вимкнути\n"
                f"• <code>/digest now</code> — надіслати зведення прямо зараз",
                parse_mode=ParseMode.HTML,
            )
            return

        first = args[0].lower()
        if first == "now":
            src = default_source()
            snap = storage.get_latest_snapshot(src.id) if src else None
            if src is None or snap is None:
                await message.answer("🗞 Поки що немає даних для дайджесту.")
                return
            now_utc = datetime.now(timezone.utc)
            text = format_digest(
                source=src,
                snapshot=snap,
                stats_24h=storage.get_all_stats(since_utc=now_utc - timedelta(days=1), source_id=src.id),
                stats_7d=storage.get_all_stats(since_utc=now_utc - timedelta(days=7), source_id=src.id),
                watches=storage.list_watches(message.chat.id),
                entries=storage.list_portfolio_entries(message.chat.id),
                user=user,
                tz=config.timezone,
            )
            await message.answer(text, parse_mode=ParseMode.HTML)
            return

        if first in ("off", "0", "false", "вимк"):
            storage.update_user_digest(message.chat.id, enabled=False)
            await message.answer("🔕 Щоденний дайджест <b>вимкнено</b>.", parse_mode=ParseMode.HTML)
            return

        if first in ("on", "1", "true", "увімк"):
            raw_times = args[1:]
        else:
            raw_times = args

        valid_times: list[str] = []
        for t in raw_times:
            m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", t.strip())
            if m:
                valid_times.append(f"{int(m.group(1)):02d}:{m.group(2)}")

        if raw_times and not valid_times:
            await message.answer(
                "⚠️ Невірний час. Приклад: <code>/digest on 09:00 19:30</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        updated = storage.update_user_digest(
            message.chat.id,
            enabled=True,
            times=valid_times if valid_times else None,
        )
        await message.answer(
            f"✅ Щоденний дайджест <b>увімкнено</b>: <code>{', '.join(updated.digest_times)}</code> (за Києвом).",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("extremum"))
    async def cmd_extremum(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        arg = (command.args or "").strip().lower()
        if arg in ("on", "1", "true", "увімк"):
            storage.update_user_extremum_alerts(message.chat.id, True)
            await message.answer("🔥 Алерти мінімуму/максимуму за 7 і 30 днів <b>увімкнено</b>.", parse_mode=ParseMode.HTML)
        elif arg in ("off", "0", "false", "вимк"):
            storage.update_user_extremum_alerts(message.chat.id, False)
            await message.answer("🔕 Алерти мінімуму/максимуму за 7 і 30 днів <b>вимкнено</b>.", parse_mode=ParseMode.HTML)
        else:
            user = storage.ensure_user(message.chat.id)
            st = "увімкнені" if user.extremum_alerts_enabled else "вимкнені"
            await message.answer(
                f"🔥 Алерти мін/макс (7д/30д) зараз <b>{st}</b>.\n"
                f"Змінити: <code>/extremum on</code> або <code>/extremum off</code>",
                parse_mode=ParseMode.HTML,
            )

    # ── Export CSV & Online SQLite Backup ─────────────────────────────────────

    @router.message(Command("export"))
    async def cmd_export(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        args = (command.args or "").split()
        currency = next((a.upper() for a in args if a.upper() in SUPPORTED_CURRENCIES), None)
        csv_bytes = storage.export_history_csv(currency=currency, tz=config.timezone)
        stamp = datetime.now(config.timezone).strftime("%Y-%m-%d")
        suffix = f"_{currency.lower()}" if currency else ""
        doc = BufferedInputFile(csv_bytes, filename=f"rates_history{suffix}_{stamp}.csv")
        await message.answer_document(
            document=doc,
            caption=f"📊 Експорт історії курсів{f' ({currency})' if currency else ''} у форматі CSV (UTF-8 для Excel).",
        )

    @router.message(Command("backup"))
    async def cmd_backup(message: Message) -> None:
        if not is_allowed(message.chat.id) or not await require_admin(message):
            return
        try:
            now_local = datetime.now(config.timezone)
            backup_path, raw_size = storage.create_backup(
                config.backup_dir,
                keep_last=config.backup_keep_days,
                tag=now_local.strftime("%Y-%m-%d_%H%M"),
            )
            gz_kb = backup_path.stat().st_size / 1024.0
            raw_kb = raw_size / 1024.0
            await message.answer_document(
                document=FSInputFile(backup_path),
                caption=(
                    f"💾 <b>Бекап бази CurrencyBot</b> ({now_local.strftime('%d.%m.%Y %H:%M')})\n"
                    f"Розмір: {gz_kb:.1f} КБ (архів) / {raw_kb:.1f} КБ (SQLite)\n"
                    f"Файл: <code>{backup_path.name}</code>"
                ),
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            logger.error("Backup failed: %s", exc)
            await message.answer(f"⚠️ Не вдалося створити бекап: {exc}")

    # ── Quick Calculator (/calc + plain messages like "1000 eur") ─────────────

    async def _reply_calc(message: Message, text: str) -> bool:
        query = parse_calc_query(text)
        if query is None:
            return False
        src = default_source()
        snap = storage.get_latest_snapshot(src.id) if src else None
        if src is None or snap is None:
            await message.answer("🧮 Поки що немає збереженого курсу для розрахунку.")
            return True
        user = storage.ensure_user(message.chat.id)
        watches = storage.list_watches(message.chat.id)
        reply = format_calc_result(
            query, source=src, snapshot=snap, user=user, watches=watches
        )
        await message.answer(reply, parse_mode=ParseMode.HTML)
        return True

    @router.message(Command("calc"))
    async def cmd_calc(message: Message, command: CommandObject) -> None:
        if not is_allowed(message.chat.id):
            return
        raw = (command.args or "").strip()
        if not raw or not await _reply_calc(message, raw):
            await message.answer(
                "🧮 <b>Швидкий калькулятор</b>\n\n"
                "Можна писати прямо в чат без команди:\n"
                "• <code>1000 eur</code> або <code>1000 євро</code>\n"
                "• <code>500 usd</code> або <code>500$</code>\n"
                "• <code>50000 грн</code> — скільки валюти можна купити",
                parse_mode=ParseMode.HTML,
            )

    @router.message(F.text & ~F.text.startswith("/"))
    async def fallback_calc_text(message: Message) -> None:
        if not is_allowed(message.chat.id) or not message.text:
            return
        await _reply_calc(message, message.text)

    return router
