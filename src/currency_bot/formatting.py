from __future__ import annotations

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from currency_bot.config import Config
from currency_bot.models import (
    CURRENCY_FLAGS,
    SUPPORTED_CURRENCIES,
    AlertEvent,
    CurrencyStats,
    MarketOffer,
    PortfolioEntry,
    PriceWatch,
    SourceConfig,
    StoredSnapshot,
    UserSettings,
)


def fmt_num(value: float, decimals: int = 2) -> str:
    return f"{value:.{decimals}f}"


def fmt_delta(delta: float) -> str:
    if abs(delta) < 1e-6:
        return ""
    sign = "+" if delta > 0 else ""
    arrow = "▲" if delta > 0 else "▼"
    return f" {arrow}{sign}{delta:.2f}"


def fmt_pct(pct: float) -> str:
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.2f}%"


def fmt_dt(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%d.%m.%Y %H:%M")


def fmt_time(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%H:%M")


def _side_label(side: str) -> str:
    return "купівля" if side == "buy" else "продаж"


def fmt_op(operator: str | None) -> str:
    if operator == "<=":
        return "≤"
    if operator == ">=":
        return "≥"
    return escape(operator or "")


def _goal_action_label(side: str, operator: str) -> str:
    if side == "buy" and operator == ">=":
        return "Здати"
    if side == "sell" and operator == "<=":
        return "Купити"
    return "Купівля" if side == "buy" else "Продаж"


def format_goals_list(
    watches: list[PriceWatch],
    *,
    sources: list[SourceConfig],
    snapshots: dict[str, StoredSnapshot],
    user: UserSettings,
) -> str:
    if not watches:
        return (
            "🎯 <b>Активних цілей поки немає</b>\n\n"
            "Додайте ціль, і бот повідомить, щойно курс стане вигідним "
            "(та підкаже, якщо піде ще краще):\n\n"
            "• <code>/goal здати EUR 50</code> — коли євро можна здати по 50.00+\n"
            "• <code>/goal купити USD_NEW 44.8</code> — коли новий долар впаде до 44.80 і нижче\n"
            "• <code>/goal здати USD 46 на авто</code> — можна дописати нотатку"
        )

    src_map = {s.id: s for s in sources}
    lines = ["🎯 <b>Твої цілі по курсу</b>", ""]

    for w in watches:
        base_code = "USD" if w.currency == "USD_NEW" else w.currency
        flag = "💵" if w.currency == "USD_NEW" else CURRENCY_FLAGS.get(base_code, "")
        cur_label = "USD новий" if w.currency == "USD_NEW" else w.currency
        action = _goal_action_label(w.side, w.operator)
        mode_tag = "🔁 стежить далі" if w.keep_tracking else "1️⃣ одноразова"
        note_part = f" — <i>{escape(w.note)}</i>" if w.note else ""

        # Find best matching live rate across relevant sources
        candidate_vals: list[float] = []
        target_sources = (
            [src_map[w.source_id]]
            if w.source_id != "*" and w.source_id in src_map
            else [s for s in sources if s.enabled]
        )
        for src in target_sources:
            if w.currency == "USD_NEW" and not src.apply_new_usd_offset:
                continue
            snap = snapshots.get(src.id)
            if snap is None or base_code not in snap.rates:
                continue
            r = snap.rates[base_code]
            val = r.buy if w.side == "buy" else r.sell
            if w.currency == "USD_NEW":
                val += user.new_usd_buy_offset if w.side == "buy" else user.new_usd_sell_offset
            candidate_vals.append(round(val, 4))

        progress = ""
        if candidate_vals:
            best_now = max(candidate_vals) if w.operator == ">=" else min(candidate_vals)
            in_target = best_now >= w.target if w.operator == ">=" else best_now <= w.target
            if in_target:
                progress = f"\n   ✅ <b>Вже в цілі!</b> Зараз: <code>{best_now:.2f}</code>"
            else:
                diff = w.target - best_now
                diff_pct = (diff / best_now * 100.0) if best_now else 0.0
                sign = "+" if diff > 0 else ""
                progress = (
                    f"\n   Зараз: <code>{best_now:.2f}</code> → "
                    f"ще <b>{sign}{diff:.2f} грн</b> ({fmt_pct(diff_pct)})"
                )

        lines.append(
            f"• <b>#{w.id}</b> {flag} <b>{action} {cur_label}</b> "
            f"<code>{fmt_op(w.operator)} {w.target:.2f}</code> ({mode_tag}){note_part}{progress}"
        )

    lines.extend(
        [
            "",
            "➕ Додати: <code>/goal здати EUR 50</code> або <code>/goal купити USD_NEW 44.8</code>",
            "🗑 Видалити: натисніть кнопку нижче або <code>/unwatch ID</code>",
        ]
    )
    return "\n".join(lines)


def _source_header(source: SourceConfig) -> str:
    city_part = f" ({escape(source.city)})" if source.city and source.city.lower() not in source.name.lower() else ""
    return f"{source.icon} <b>{escape(source.name)}</b>{city_part}"


def format_all_sources_overview(
    sources: list[SourceConfig],
    snapshots: dict[str, StoredSnapshot],
    *,
    user: UserSettings,
    tz: ZoneInfo,
) -> str:
    if not sources:
        return "📡 Немає активних джерел. Додайте джерело командою <code>/add @obmen24Lviv</code>."

    lines = ["💱 <b>Актуальні курси по всіх джерелах</b>", ""]
    for src in sources:
        snap = snapshots.get(src.id)
        lines.append(_source_header(src))
        if snap is None:
            err = f" — ⚠️ {escape(src.last_error[:80])}" if src.last_error else " — ще немає даних"
            lines.append(f"   <i>Очікування даних{err}</i>")
            lines.append("")
            continue

        for code in SUPPORTED_CURRENCIES:
            rate = snap.rates.get(code)
            if rate is None:
                continue
            flag = CURRENCY_FLAGS.get(code, "")
            lines.append(
                f"   {flag} <b>{code}</b>: <code>{fmt_num(rate.buy)} — {fmt_num(rate.sell)}</code>"
            )
            if code == "USD" and src.apply_new_usd_offset:
                nb = rate.buy + user.new_usd_buy_offset
                ns = rate.sell + user.new_usd_sell_offset
                lines.append(
                    f"   💵 <b>USD новий</b>: <code>{fmt_num(nb)} — {fmt_num(ns)}</code>"
                )

        # Quick highlight for Minfin NBU or concrete offer count
        nbu_offers = [o for o in snap.offers if o.category == "nbu"]
        if nbu_offers:
            nbu_str = ", ".join(
                f"{o.currency} <code>{o.buy:.2f}</code>" for o in nbu_offers[:3] if o.buy
            )
            if nbu_str:
                lines.append(f"   🏛 НБУ: {nbu_str}")

        ex_offers = [o for o in snap.offers if o.category in ("exchanger", "bank_cash")]
        if src.kind in ("minfin_auction", "minfin_currency") and ex_offers:
            label = "обмінників" if src.kind == "minfin_auction" else "банків"
            lines.append(f"   📍 Деталі по {len(ex_offers)} пропозиціях ({label}) — натисніть нижче")

        link = snap.source_url or src.url
        upd_dt = src.last_published_at or snap.posted_at
        lines.append(f'   🕒 <a href="{escape(link)}">{fmt_dt(upd_dt, tz)}</a>')
        lines.append("")

    lines.append("👇 Оберіть джерело нижче, щоб побачити конкретні обмінники/банки, адреси й деталі.")
    return "\n".join(lines).strip()


def format_source_detail(
    source: SourceConfig,
    snapshot: StoredSnapshot,
    *,
    previous: StoredSnapshot | None,
    day_start: StoredSnapshot | None,
    user: UserSettings,
    tz: ZoneInfo,
) -> str:
    lines: list[str] = [_source_header(source), ""]

    for code in SUPPORTED_CURRENCIES:
        rate = snapshot.rates.get(code)
        if rate is None:
            continue
        flag = CURRENCY_FLAGS.get(code, "")
        prev_rate = previous.rates.get(code) if previous else None
        delta_hint = ""
        if prev_rate is not None:
            d_sell = round(rate.sell - prev_rate.sell, 4)
            d_buy = round(rate.buy - prev_rate.buy, 4)
            if abs(d_sell) >= 1e-6:
                delta_hint = f" <i>(продаж{fmt_delta(d_sell)})</i>"
            elif abs(d_buy) >= 1e-6:
                delta_hint = f" <i>(куп.{fmt_delta(d_buy)})</i>"

        lines.append(
            f"{flag} <b>{code}</b>: <code>{fmt_num(rate.buy)} — {fmt_num(rate.sell)}</code>"
            f"{delta_hint}"
        )

        if code == "USD" and source.apply_new_usd_offset:
            new_buy = rate.buy + user.new_usd_buy_offset
            new_sell = rate.sell + user.new_usd_sell_offset
            offset_str = (
                f"+{user.new_usd_buy_offset:.2f}"
                if abs(user.new_usd_buy_offset - user.new_usd_sell_offset) < 1e-6
                else f"+{user.new_usd_buy_offset:.2f}/+{user.new_usd_sell_offset:.2f}"
            )
            lines.append(
                f"💵 <b>USD новий</b> ({offset_str}): "
                f"<code>{fmt_num(new_buy)} — {fmt_num(new_sell)}</code>"
            )

    if day_start is not None and day_start.id != snapshot.id:
        day_changes: list[str] = []
        for code in ("USD", "EUR", "PLN"):
            cur_r = snapshot.rates.get(code)
            st_r = day_start.rates.get(code)
            if cur_r and st_r and abs(cur_r.sell - st_r.sell) >= 1e-6:
                diff = cur_r.sell - st_r.sell
                pct = (diff / st_r.sell) * 100.0
                day_changes.append(f"{code}: {fmt_delta(diff).strip()} ({fmt_pct(pct)})")
        if day_changes:
            lines.append("")
            lines.append("📊 <b>За сьогодні (продаж):</b> " + " | ".join(day_changes))

    # Show concrete entities (exchanger/bank names and locations)
    if snapshot.offers:
        nbu_offers = [o for o in snapshot.offers if o.category == "nbu"]
        if nbu_offers:
            lines.append("")
            nbu_parts = [
                f"{o.currency}: <code>{o.buy:.4f}</code>" for o in nbu_offers if o.buy is not None
            ]
            lines.append("🏛 <b>Курс НБУ:</b> " + " | ".join(nbu_parts))

        if source.kind == "minfin_auction":
            ex_list = [o for o in snapshot.offers if o.buy is not None or o.sell is not None]
            best_buy = sorted(
                [o for o in ex_list if o.buy is not None],
                key=lambda o: o.buy or 0.0,
                reverse=True,
            )[:5]
            best_sell = sorted(
                [o for o in ex_list if o.sell is not None],
                key=lambda o: o.sell or 999999.0,
            )[:5]
            if best_buy:
                lines.append("")
                lines.append("🏆 <b>Топ купівля (здати найдорожче):</b>")
                for o in best_buy:
                    loc = f" — <i>{escape(o.location)}</i>" if o.location else ""
                    sell_part = f" / {o.sell:.2f}" if o.sell else ""
                    lines.append(
                        f"  • <b>{escape(o.entity)}</b>: <code>{o.buy:.2f}{sell_part}</code>{loc}"
                    )
            if best_sell:
                lines.append("")
                lines.append("🏷 <b>Топ продаж (купити найдешевше):</b>")
                for o in best_sell:
                    loc = f" — <i>{escape(o.location)}</i>" if o.location else ""
                    buy_part = f"{o.buy:.2f} / " if o.buy else ""
                    lines.append(
                        f"  • <b>{escape(o.entity)}</b>: <code>{buy_part}{o.sell:.2f}</code>{loc}"
                    )

        elif source.kind == "minfin_currency":
            bank_cash = [o for o in snapshot.offers if o.category == "bank_cash"][:8]
            if bank_cash:
                lines.append("")
                lines.append("🏦 <b>Конкретні банки (каса):</b>")
                for o in bank_cash:
                    b = f"{o.buy:.2f}" if o.buy else "—"
                    s = f"{o.sell:.2f}" if o.sell else "—"
                    upd = f" <i>({escape(o.updated_text)})</i>" if o.updated_text else ""
                    lines.append(f"  • <b>{escape(o.entity)}</b>: <code>{b} — {s}</code>{upd}")

        elif source.kind == "telegram":
            first_loc = next((o.location for o in snapshot.offers if o.location), "")
            if first_loc:
                lines.append("")
                lines.append(f"📍 <b>Локація:</b> {escape(first_loc)}")

    if snapshot.cross_rates:
        lines.append("")
        cross_parts = [
            f"{escape(pair)}: <code>{cr.value:.3f}</code>"
            for pair, cr in snapshot.cross_rates.items()
        ]
        lines.append("🔁 <b>Крос-курси:</b> " + "  •  ".join(cross_parts))

    if snapshot.usdt_tariffs:
        lines.append("")
        lines.append("🪙 <b>USDT (> 10 000):</b>")
        for t in snapshot.usdt_tariffs:
            lines.append(f"  • {escape(t.label)}: <code>{escape(t.rate_text)}</code>")

    link = snapshot.source_url or source.url
    upd_dt = source.last_published_at or snapshot.posted_at
    lines.append("")
    lines.append(f'🕒 Оновлено: <a href="{escape(link)}">{fmt_dt(upd_dt, tz)}</a>')
    if source.last_checked_at is not None:
        lines.append(f"🔎 Перевірено: {fmt_time(source.last_checked_at, tz)}")
    lines.append(f"🆔 ID джерела: <code>{escape(source.id)}</code>")

    return "\n".join(lines)


def format_compare_currency(
    currency: str,
    sources: list[SourceConfig],
    snapshots: dict[str, StoredSnapshot],
    *,
    user: UserSettings,
    tz: ZoneInfo,
) -> str:
    code = currency.upper()
    flag = CURRENCY_FLAGS.get(code, "")
    lines = [f"⚖️ <b>Порівняння {flag} {code} по всіх джерелах</b>", ""]

    summary_rows: list[tuple[SourceConfig, float, float, datetime]] = []
    concrete_offers: list[tuple[SourceConfig, MarketOffer]] = []

    for src in sources:
        snap = snapshots.get(src.id)
        if snap is None:
            continue
        rate = snap.rates.get(code)
        if rate is not None:
            summary_rows.append((src, rate.buy, rate.sell, snap.posted_at))

        for o in snap.offers:
            if o.currency == code and o.category != "nbu":
                concrete_offers.append((src, o))

    if not summary_rows and not concrete_offers:
        return f"⚖️ Поки що немає жодного джерела з курсом <b>{code}</b>."

    lines.append("<b>По джерелах:</b>")
    for src, buy, sell, dt in summary_rows:
        city_tag = f" ({escape(src.city)})" if src.city and src.city.lower() not in src.name.lower() else ""
        extra = ""
        if code == "USD" and src.apply_new_usd_offset:
            extra = (
                f" | нов: <code>{buy + user.new_usd_buy_offset:.2f}—"
                f"{sell + user.new_usd_sell_offset:.2f}</code>"
            )
        lines.append(
            f"• {src.icon} <b>{escape(src.name)}</b>{city_tag}: "
            f"<code>{buy:.2f} — {sell:.2f}</code>{extra} <i>({fmt_time(dt, tz)})</i>"
        )

    # Deduplicate concrete offers across sources by (entity, location)
    seen: set[tuple[str, str]] = set()
    unique_offers: list[tuple[SourceConfig, MarketOffer]] = []
    for src, o in concrete_offers:
        key = (o.entity.lower().strip(), o.location.lower().strip())
        if key not in seen:
            seen.add(key)
            unique_offers.append((src, o))

    top_buy = sorted(
        [(s, o) for s, o in unique_offers if o.buy is not None],
        key=lambda item: item[1].buy or 0.0,
        reverse=True,
    )[:5]
    top_sell = sorted(
        [(s, o) for s, o in unique_offers if o.sell is not None],
        key=lambda item: item[1].sell or 999999.0,
    )[:5]

    if top_buy:
        lines.append("")
        lines.append("🏆 <b>Де найдорожче здати (купівля):</b>")
        for _, o in top_buy:
            loc = f" — <i>{escape(o.location)}</i>" if o.location else ""
            lines.append(f"  • <b>{escape(o.entity)}</b>: <code>{o.buy:.2f}</code>{loc}")

    if top_sell:
        lines.append("")
        lines.append("🏷 <b>Де найдешевше купити (продаж):</b>")
        for _, o in top_sell:
            loc = f" — <i>{escape(o.location)}</i>" if o.location else ""
            lines.append(f"  • <b>{escape(o.entity)}</b>: <code>{o.sell:.2f}</code>{loc}")

    return "\n".join(lines)


def format_sources_list(sources: list[SourceConfig], tz: ZoneInfo) -> str:
    if not sources:
        return (
            "📡 <b>Джерела ще не додані.</b>\n\n"
            "Додайте канал або сайт:\n"
            "<code>/add @obmen24Lviv</code>\n"
            "<code>/add https://minfin.com.ua/ua/currency/auction/usd/buy/lvov/</code>"
        )

    lines = ["📡 <b>Підключені джерела</b>", ""]
    for src in sources:
        status = "✅" if src.enabled else "⏸️"
        checked = fmt_time(src.last_checked_at, tz) if src.last_checked_at else "ще не перевірялось"
        err_line = f"\n   ⚠️ Помилка: <i>{escape(src.last_error[:90])}</i>" if src.last_error else ""
        city_part = f" • {escape(src.city)}" if src.city else ""
        lines.append(
            f"{status} {src.icon} <b>{escape(src.name)}</b>{city_part}\n"
            f'   ID: <code>{escape(src.id)}</code> | тип: <code>{escape(src.kind)}</code> | '
            f'перевірка: {checked} | <a href="{escape(src.url)}">сайт</a>{err_line}'
        )

    lines.extend(
        [
            "",
            "<b>Керування джерелами:</b>",
            "• <code>/add &lt;URL або @канал&gt; [Назва]</code> — додати Telegram-канал, Мінфін або сайт",
            "• <code>/remove &lt;ID&gt;</code> — видалити джерело",
            "• Натисніть кнопки нижче, щоб увімкнути/вимкнути джерело або глянути деталі.",
        ]
    )
    return "\n".join(lines)


def format_stats_summary(
    stats_map: dict[str, CurrencyStats],
    *,
    source_name: str,
    period_label: str,
    user: UserSettings,
    show_new_usd: bool = True,
) -> str:
    if not stats_map:
        return f"📊 Ще немає зібраних даних для <b>{escape(source_name)}</b>."

    lines = [
        f"📊 <b>Статистика — {escape(source_name)}</b> ({escape(period_label)})",
        "",
    ]
    for code in SUPPORTED_CURRENCIES:
        st = stats_map.get(code)
        if st is None:
            continue
        flag = CURRENCY_FLAGS.get(code, "")
        chg = st.sell_change
        chg_str = f"{'+' if chg > 0 else ''}{chg:.2f} ({fmt_pct(st.sell_change_pct)})"
        lines.append(
            f"{flag} <b>{code}</b> ({st.samples} оновл.):\n"
            f"   Зараз: <code>{st.current_buy:.2f} — {st.current_sell:.2f}</code> | "
            f"Зміна прод.: <b>{chg_str}</b>\n"
            f"   Мін/Макс прод.: <code>{st.min_sell:.2f}</code> / <code>{st.max_sell:.2f}</code> "
            f"(сер. <code>{st.avg_sell:.2f}</code>)"
        )
        if code == "USD" and show_new_usd:
            new_cur_buy = st.current_buy + user.new_usd_buy_offset
            new_cur_sell = st.current_sell + user.new_usd_sell_offset
            new_min_sell = st.min_sell + user.new_usd_sell_offset
            new_max_sell = st.max_sell + user.new_usd_sell_offset
            lines.append(
                f"   💵 <i>USD новий зараз: {new_cur_buy:.2f} — {new_cur_sell:.2f} "
                f"(мін/макс прод.: {new_min_sell:.2f} / {new_max_sell:.2f})</i>"
            )

    lines.append("")
    lines.append("💡 Детальніше: <code>/stats USD 30d</code> або <code>/chart USD 7d</code>")
    return "\n".join(lines)


def format_currency_stats(
    st: CurrencyStats,
    *,
    source_name: str,
    period_label: str,
    user: UserSettings,
    show_new_usd: bool = True,
) -> str:
    flag = CURRENCY_FLAGS.get(st.currency, "")
    lines = [
        f"{flag} <b>Статистика {st.currency} — {escape(source_name)}</b> "
        f"({escape(period_label)}, {st.samples} оновл.)",
        "",
        f"<b>Зараз:</b> <code>{st.current_buy:.2f} — {st.current_sell:.2f}</code> "
        f"(спред {st.current_sell - st.current_buy:.2f})",
    ]
    if st.currency == "USD" and show_new_usd:
        lines.append(
            f"💵 <b>USD новий:</b> "
            f"<code>{st.current_buy + user.new_usd_buy_offset:.2f} — "
            f"{st.current_sell + user.new_usd_sell_offset:.2f}</code> "
            f"(+{user.new_usd_buy_offset:.2f}/+{user.new_usd_sell_offset:.2f})"
        )

    lines.extend(
        [
            "",
            "<b>Купівля:</b>",
            f"  • Початок → зараз: <code>{st.first_buy:.2f}</code> → <code>{st.current_buy:.2f}</code> "
            f"(<b>{'+' if st.buy_change > 0 else ''}{st.buy_change:.2f}</b> / {fmt_pct(st.buy_change_pct)})",
            f"  • Мін / Середній / Макс: <code>{st.min_buy:.2f}</code> / "
            f"<code>{st.avg_buy:.2f}</code> / <code>{st.max_buy:.2f}</code>",
            "",
            "<b>Продаж:</b>",
            f"  • Початок → зараз: <code>{st.first_sell:.2f}</code> → <code>{st.current_sell:.2f}</code> "
            f"(<b>{'+' if st.sell_change > 0 else ''}{st.sell_change:.2f}</b> / {fmt_pct(st.sell_change_pct)})",
            f"  • Мін / Середній / Макс: <code>{st.min_sell:.2f}</code> / "
            f"<code>{st.avg_sell:.2f}</code> / <code>{st.max_sell:.2f}</code>",
        ]
    )
    return "\n".join(lines)


def format_history(
    currency: str,
    points: list[tuple[datetime, float, float]],
    *,
    source_name: str,
    tz: ZoneInfo,
    user: UserSettings,
    show_new_usd: bool = True,
) -> str:
    if not points:
        return f"📜 Історія {currency} для <b>{escape(source_name)}</b> поки порожня."

    flag = CURRENCY_FLAGS.get(currency, "")
    lines = [f"📜 <b>Останні зміни {flag} {currency} — {escape(source_name)}</b>", ""]
    prev_sell: float | None = None
    rows: list[str] = []
    for dt, buy, sell in points:
        delta_str = ""
        if prev_sell is not None and abs(sell - prev_sell) >= 1e-6:
            delta_str = f" ({fmt_delta(sell - prev_sell).strip()})"
        prev_sell = sell
        extra = ""
        if currency == "USD" and show_new_usd:
            extra = (
                f" | нов: {buy + user.new_usd_buy_offset:.2f}-{sell + user.new_usd_sell_offset:.2f}"
            )
        rows.append(
            f"<code>{dt.astimezone(tz).strftime('%d.%m %H:%M')}</code>  "
            f"<b>{buy:.2f} — {sell:.2f}</b>{delta_str}{extra}"
        )

    lines.extend(reversed(rows))
    return "\n".join(lines)


def format_alert_message(
    events: list[AlertEvent],
    *,
    source: SourceConfig,
    snapshot: StoredSnapshot,
    user: UserSettings,
    tz: ZoneInfo,
) -> str:
    has_up = any(e.delta > 0 for e in events if e.kind != "watch")
    has_down = any(e.delta < 0 for e in events if e.kind != "watch")

    if all(e.kind == "watch" for e in events):
        if any(e.is_better_follow_up for e in events):
            header = "🚀 <b>Курс став ще вигіднішим за твою ціль!</b>"
        else:
            header = "🎯 <b>Ціль по курсу досягнута!</b>"
    elif all(e.kind == "extremum" for e in events):
        header = "🔥 <b>Оновлено рекорд курсу за період!</b>"
    elif has_up and not has_down:
        header = "🚨📈 <b>Сильне подорожчення валюти!</b>"
    elif has_down and not has_up:
        header = "🚨📉 <b>Сильне подешевлення валюти!</b>"
    else:
        header = "🚨 <b>Сильна зміна курсу валют!</b>"

    lines = [header, _source_header(source), ""]
    for ev in events:
        base_code = "USD" if ev.currency == "USD_NEW" else ev.currency
        flag = "💵" if ev.currency == "USD_NEW" else CURRENCY_FLAGS.get(base_code, "")
        label = "USD новий" if ev.currency == "USD_NEW" else ev.currency
        side_ua = _side_label(ev.side)

        if ev.kind == "extremum":
            days = ev.extremum_period_days or 7
            if ev.extremum_type == "max":
                lines.append(
                    f"🔥📈 {flag} <b>{label} — новий максимум за {days} дн.!</b> (здати / купівля):\n"
                    f"   Зараз: <code>{ev.new_value:.2f}</code> "
                    f"(попередній макс: <code>{ev.old_value:.2f}</code>, "
                    f"<b>+{ev.delta:.2f}</b> / {fmt_pct(ev.delta_pct)})"
                )
            else:
                lines.append(
                    f"🔥📉 {flag} <b>{label} — новий мінімум за {days} дн.!</b> (купити / продаж):\n"
                    f"   Зараз: <code>{ev.new_value:.2f}</code> "
                    f"(попередній мін: <code>{ev.old_value:.2f}</code>, "
                    f"<b>{ev.delta:.2f}</b> / {fmt_pct(ev.delta_pct)})"
                )
            continue

        if ev.kind == "watch":
            action = _goal_action_label(ev.side, ev.watch_operator or ">=")
            note_part = f" — <i>{escape(ev.watch_note)}</i>" if ev.watch_note else ""
            op_sym = fmt_op(ev.watch_operator)
            if ev.is_better_follow_up:
                lines.append(
                    f"🚀 {flag} <b>{action} {label}</b>: <code>{ev.new_value:.2f}</code> "
                    f"(було <code>{ev.old_value:.2f}</code>, ціль: {op_sym} {ev.watch_target:.2f}){note_part}"
                )
            else:
                lines.append(
                    f"🎯 {flag} <b>{action} {label}</b> ({side_ua}): <code>{ev.new_value:.2f}</code> "
                    f"(ціль: {op_sym} {ev.watch_target:.2f}){note_part}"
                )
            if ev.watch_keep_tracking:
                lines.append(
                    "   <i>Продовжую стежити — напишу, якщо стане ще вигідніше. "
                    "Коли обміняєш, натисни кнопку нижче.</i>"
                )
            continue

        direction = "📈 Подорожчав" if ev.delta > 0 else "📉 Подешевшав"
        scope = "за оновлення" if ev.kind == "step" else "за сьогодні"
        rate = snapshot.rates.get(base_code)
        full_pair = f" | Зараз: <code>{rate.buy:.2f} — {rate.sell:.2f}</code>" if rate else ""
        lines.append(
            f"{flag} <b>{label}</b> — {direction} {scope} ({side_ua}):\n"
            f"   <code>{ev.old_value:.2f}</code> → <code>{ev.new_value:.2f}</code> "
            f"(<b>{'+' if ev.delta > 0 else ''}{ev.delta:.2f}</b> / <b>{fmt_pct(ev.delta_pct)}</b>)"
            f"{full_pair}"
        )
        if base_code == "USD" and rate is not None and source.apply_new_usd_offset:
            lines.append(
                f"   💵 USD новий: "
                f"<code>{rate.buy + user.new_usd_buy_offset:.2f} — "
                f"{rate.sell + user.new_usd_sell_offset:.2f}</code>"
            )

    link = snapshot.source_url or source.url
    lines.append("")
    lines.append(f'🕒 Джерело: <a href="{escape(link)}">{fmt_dt(snapshot.posted_at, tz)}</a>')
    return "\n".join(lines)


def _fmt_money_uah(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def format_portfolio(
    entries: list[PortfolioEntry],
    *,
    source: SourceConfig | None,
    snapshot: StoredSnapshot | None,
    user: UserSettings,
) -> str:
    if not entries:
        return (
            "💼 <b>Твій валютний портфель порожній</b>\n\n"
            "Додай валюту, яку ти купив, щоб бачити поточну вартість у гривнях і чистий плюс/мінус:\n\n"
            "• <code>/bag add 1000 EUR 47.50</code>\n"
            "• <code>/bag add 2000 USD_NEW 44.20 заначка</code>\n"
            "• <code>/bag del ID</code> — видалити запис"
        )

    lines = ["💼 <b>Твій портфель (по чому брав vs зараз здати)</b>", ""]
    total_cost = 0.0
    total_now = 0.0
    has_live = False

    for e in entries:
        base_code = "USD" if e.currency == "USD_NEW" else e.currency
        flag = "💵" if e.currency == "USD_NEW" else CURRENCY_FLAGS.get(base_code, "")
        label = "USD новий" if e.currency == "USD_NEW" else e.currency
        cost_uah = e.amount * e.entry_rate
        total_cost += cost_uah
        note_part = f" — <i>{escape(e.note)}</i>" if e.note else ""

        cur_buy: float | None = None
        if snapshot and base_code in snapshot.rates:
            cur_buy = snapshot.rates[base_code].buy
            if e.currency == "USD_NEW" and (source is None or source.apply_new_usd_offset):
                cur_buy += user.new_usd_buy_offset

        if cur_buy is not None:
            has_live = True
            now_uah = e.amount * cur_buy
            total_now += now_uah
            pnl = now_uah - cost_uah
            pnl_pct = (pnl / cost_uah * 100.0) if cost_uah else 0.0
            sign = "+" if pnl >= 0 else ""
            emoji = "🟢" if pnl >= 0 else "🔴"
            lines.append(
                f"• <b>#{e.id}</b> {flag} <b>{e.amount:g} {label}</b> "
                f"(вхід <code>{e.entry_rate:.2f}</code> → зараз <code>{cur_buy:.2f}</code>){note_part}\n"
                f"   {emoji} <code>{_fmt_money_uah(now_uah)} грн</code> "
                f"(<b>{sign}{_fmt_money_uah(pnl)} грн</b> / {fmt_pct(pnl_pct)})"
            )
        else:
            lines.append(
                f"• <b>#{e.id}</b> {flag} <b>{e.amount:g} {label}</b> "
                f"(вхід <code>{e.entry_rate:.2f}</code>, сума <code>{_fmt_money_uah(cost_uah)} грн</code>){note_part}"
            )

    if has_live and total_cost > 0:
        total_pnl = total_now - total_cost
        total_pct = total_pnl / total_cost * 100.0
        sign = "+" if total_pnl >= 0 else ""
        emoji = "🟢" if total_pnl >= 0 else "🔴"
        lines.extend(
            [
                "",
                f"<b>Разом:</b> вкладено <code>{_fmt_money_uah(total_cost)} грн</code> → "
                f"зараз <code>{_fmt_money_uah(total_now)} грн</code>",
                f"{emoji} <b>Результат: {sign}{_fmt_money_uah(total_pnl)} грн ({fmt_pct(total_pct)})</b>",
            ]
        )

    lines.append("")
    lines.append("➕ Додати: <code>/bag add 1000 EUR 47.50</code> | 🗑 Видалити: кнопка нижче")
    return "\n".join(lines)


def format_digest(
    *,
    source: SourceConfig,
    snapshot: StoredSnapshot,
    stats_24h: dict[str, CurrencyStats],
    stats_7d: dict[str, CurrencyStats],
    watches: list[PriceWatch],
    entries: list[PortfolioEntry],
    user: UserSettings,
    tz: ZoneInfo,
) -> str:
    now_local = datetime.now(tz)
    greeting = "☀️ <b>Ранковий дайджест курсів</b>" if now_local.hour < 14 else "🌙 <b>Вечірній підсумок дня</b>"
    lines = [
        f"{greeting} ({now_local.strftime('%d.%m.%Y %H:%M')})",
        _source_header(source),
        "",
    ]

    for code in ("USD", "EUR", "PLN", "GBP", "CHF", "CAD"):
        r = snapshot.rates.get(code)
        if r is None:
            continue
        flag = CURRENCY_FLAGS.get(code, "")
        st1 = stats_24h.get(code)
        st7 = stats_7d.get(code)
        parts: list[str] = []
        if st1 and abs(st1.sell_change) >= 1e-6:
            parts.append(f"24г: {'+' if st1.sell_change > 0 else ''}{st1.sell_change:.2f}")
        if st7 and abs(st7.sell_change) >= 1e-6:
            parts.append(f"7д: {'+' if st7.sell_change > 0 else ''}{st7.sell_change:.2f}")
        chg = f" <i>({', '.join(parts)})</i>" if parts else ""
        lines.append(f"{flag} <b>{code}</b>: <code>{r.buy:.2f} — {r.sell:.2f}</code>{chg}")
        if code == "USD" and source.apply_new_usd_offset:
            lines.append(
                f"💵 <b>USD новий</b>: <code>{r.buy + user.new_usd_buy_offset:.2f} — "
                f"{r.sell + user.new_usd_sell_offset:.2f}</code>"
            )

    if watches:
        lines.append("")
        lines.append(f"🎯 <b>Активних цілей:</b> {len(watches)} (переглянути: /goals)")

    if entries:
        total_cost = 0.0
        total_now = 0.0
        for e in entries:
            base = "USD" if e.currency == "USD_NEW" else e.currency
            if base in snapshot.rates:
                cur_buy = snapshot.rates[base].buy
                if e.currency == "USD_NEW" and source.apply_new_usd_offset:
                    cur_buy += user.new_usd_buy_offset
                total_cost += e.amount * e.entry_rate
                total_now += e.amount * cur_buy
        if total_cost > 0:
            pnl = total_now - total_cost
            sign = "+" if pnl >= 0 else ""
            lines.append(
                f"💼 <b>Портфель зараз:</b> <code>{_fmt_money_uah(total_now)} грн</code> "
                f"(<b>{sign}{_fmt_money_uah(pnl)} грн</b>)"
            )

    return "\n".join(lines)


def format_settings(
    user: UserSettings,
    watches: list[PriceWatch],
    sources: list[SourceConfig],
    config: Config,
) -> str:
    status = "✅ Увімкнені" if user.alerts_enabled else "🔕 Вимкнені"
    ext_status = "✅ Увімкнені" if user.extremum_alerts_enabled else "🔕 Вимкнені"
    dig_status = (
        f"✅ {', '.join(user.digest_times)}" if user.digest_enabled else "🔕 Вимкнений"
    )
    active_cnt = sum(1 for s in sources if s.enabled)
    lines = [
        "⚙️ <b>Налаштування моніторингу</b>",
        "",
        f"📡 Активних джерел: <b>{active_cnt}</b> з {len(sources)} "
        f"(перевірка кожні {config.poll_interval_seconds} с)",
        f"💵 Надбавка «USD новий»: купівля <code>+{user.new_usd_buy_offset:.2f}</code>, "
        f"продаж <code>+{user.new_usd_sell_offset:.2f}</code> грн",
        f"🔔 Алерти сильного руху: <b>{status}</b> "
        f"(крок <code>±{user.step_alert_pct:.2f}%</code>, день <code>±{user.daily_alert_pct:.2f}%</code>)",
        f"🔥 Алерти мін/макс (7д / 30д): <b>{ext_status}</b>",
        f"🗞 Щоденний дайджест: <b>{dig_status}</b>",
        f"💾 Автобекап БД: щодня о <code>{config.backup_hour:02d}:00</code> (зберігається {config.backup_keep_days} копій)",
        f"💱 Валюти для алертів: <code>{', '.join(user.alert_currencies)}</code>",
    ]

    if watches:
        lines.append("")
        lines.append(f"🎯 <b>Активних цілей:</b> {len(watches)} (детальніше — /goals)")

    lines.extend(
        [
            "",
            "<b>Команди налаштування:</b>",
            "• <code>/offset 0.10</code> або <code>/offset 0.10 0.15</code> — надбавка на новий USD",
            "• <code>/alerts 0.5 1.0</code> / <code>/alerts on|off</code> — пороги сильного руху",
            "• <code>/extremum on|off</code> — алерти мін/макс за 7 і 30 днів",
            "• <code>/digest on 09:00 19:30</code> / <code>/digest off</code> / <code>/digest now</code>",
            "• <code>/currencies USD EUR PLN</code> або <code>/currencies all</code>",
            "• <code>/export</code> — CSV історії | <code>/backup</code> — скачати бекап БД",
        ]
    )
    return "\n".join(lines)
