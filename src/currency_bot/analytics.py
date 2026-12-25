from __future__ import annotations

import asyncio
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import httpx

from currency_bot.models import CURRENCY_FLAGS, CurrencyStats, SourceConfig, StoredSnapshot
from currency_bot.providers.base import DEFAULT_HEADERS
from currency_bot.storage import RateStorage

logger = logging.getLogger(__name__)

_NBU_API = "https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange"
_EPRAVDA_RSS = "https://www.epravda.com.ua/rss/"

_FINANCE_KEYWORDS = (
    "курс",
    "долар",
    "євро",
    "гривн",
    "нбу",
    "валют",
    "міжбанк",
    "обмін",
    "інфляц",
    "транш",
    "мвф",
    "резерв",
    "ставка",
    "обліков",
    "бюджет",
    "frs",
    "фрс",
    "єцб",
)


@dataclass(frozen=True)
class NewsHeadline:
    title: str
    link: str
    source: str
    published: str = ""


@dataclass(frozen=True)
class NbuSnapshot:
    currency: str
    current: float | None
    week_ago: float | None
    month_ago: float | None
    eur_usd_nbu: float | None = None


@dataclass(frozen=True)
class MarketAnalysis:
    currency: str
    source_name: str
    cash_buy: float | None
    cash_sell: float | None
    nbu: NbuSnapshot
    stats_7d: CurrencyStats | None
    stats_30d: CurrencyStats | None
    eur_usd_cash: float | None
    headlines: list[NewsHeadline] = field(default_factory=list)
    ai_summary: str | None = None


async def _fetch_nbu_rates_for_date(
    client: httpx.AsyncClient, date_str: str | None = None
) -> dict[str, float]:
    params: dict[str, str] = {"json": ""}
    if date_str:
        params["date"] = date_str
    resp = await client.get(_NBU_API, params=params)
    resp.raise_for_status()
    items = resp.json()
    return {
        str(item["cc"]).upper(): float(item["rate"])
        for item in items
        if "cc" in item and "rate" in item
    }


async def fetch_nbu_context(currency: str, tz: ZoneInfo) -> NbuSnapshot:
    code = currency.upper()
    now_local = datetime.now(tz)
    d7 = (now_local - timedelta(days=7)).strftime("%Y%m%d")
    d30 = (now_local - timedelta(days=30)).strftime("%Y%m%d")

    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=12.0) as client:
        results = await asyncio.gather(
            _fetch_nbu_rates_for_date(client, None),
            _fetch_nbu_rates_for_date(client, d7),
            _fetch_nbu_rates_for_date(client, d30),
            return_exceptions=True,
        )

    cur_map = results[0] if isinstance(results[0], dict) else {}
    w_map = results[1] if isinstance(results[1], dict) else {}
    m_map = results[2] if isinstance(results[2], dict) else {}

    eur_usd = None
    if "EUR" in cur_map and "USD" in cur_map and cur_map["USD"] > 0:
        eur_usd = round(cur_map["EUR"] / cur_map["USD"], 4)

    return NbuSnapshot(
        currency=code,
        current=cur_map.get(code),
        week_ago=w_map.get(code),
        month_ago=m_map.get(code),
        eur_usd_nbu=eur_usd,
    )


def _parse_rss_items(xml_text: str, *, default_source: str, filter_keywords: bool) -> list[NewsHeadline]:
    items: list[NewsHeadline] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        src_el = item.find("source")
        src_name = (src_el.text.strip() if src_el is not None and src_el.text else default_source)
        if not title:
            continue
        if filter_keywords and not any(kw in title.lower() for kw in _FINANCE_KEYWORDS):
            continue
        items.append(NewsHeadline(title=title, link=link, source=src_name, published=pub))
    return items


async def fetch_financial_news(currency: str, limit: int = 5) -> list[NewsHeadline]:
    q_extra = {"EUR": "курс євро гривня НБУ", "PLN": "курс злотого гривня НБУ"}.get(
        currency.upper(), "курс долара гривня НБУ"
    )
    gnews_url = (
        f"https://news.google.com/rss/search?q={quote_plus(q_extra)}&hl=uk&gl=UA&ceid=UA:uk"
    )

    async with httpx.AsyncClient(
        headers=DEFAULT_HEADERS, timeout=12.0, follow_redirects=True
    ) as client:
        res_ep, res_gn = await asyncio.gather(
            client.get(_EPRAVDA_RSS),
            client.get(gnews_url),
            return_exceptions=True,
        )

    headlines: list[NewsHeadline] = []
    if isinstance(res_ep, httpx.Response) and res_ep.status_code == 200:
        headlines.extend(
            _parse_rss_items(res_ep.text, default_source="ЕП", filter_keywords=True)[:3]
        )
    if isinstance(res_gn, httpx.Response) and res_gn.status_code == 200:
        headlines.extend(
            _parse_rss_items(res_gn.text, default_source="Google News", filter_keywords=False)[:5]
        )

    # Deduplicate by normalized title prefix
    unique: list[NewsHeadline] = []
    seen: set[str] = set()
    for h in headlines:
        key = h.title.lower()[:45]
        if key not in seen:
            seen.add(key)
            unique.append(h)
        if len(unique) >= limit:
            break
    return unique


async def _fetch_gemini_synthesis(
    analysis: MarketAnalysis, *, api_key: str, model: str
) -> str | None:
    if not api_key:
        return None

    news_block = "\n".join(f"- {h.title} ({h.source})" for h in analysis.headlines) or "Немає новин."
    nbu = analysis.nbu
    prompt = (
        f"Ти — фінансовий аналітик українського валютного ринку. Дай короткий, тверезий і "
        f"структурований огляд по валюті {analysis.currency}/UAH українською мовою (до 1100 символів, "
        f"без markdown-заголовків #, можна прості буліти •).\n\n"
        f"Фактичні дані зараз:\n"
        f"- Готівковий курс ({analysis.source_name}): купівля {analysis.cash_buy}, продаж {analysis.cash_sell}\n"
        f"- Офіційний курс НБУ: зараз={nbu.current}, 7д тому={nbu.week_ago}, 30д тому={nbu.month_ago}\n"
        f"- EUR/USD (НБУ): {nbu.eur_usd_nbu}, EUR/USD (готівка): {analysis.eur_usd_cash}\n"
        f"- Локальна статистика 7д: {analysis.stats_7d}\n"
        f"- Локальна статистика 30д: {analysis.stats_30d}\n\n"
        f"Останні новини України:\n{news_block}\n\n"
        f"Опиши:\n"
        f"1) Чому курс зараз на цьому рівні (спирайся на дані та новини вище).\n"
        f"2) 2–3 фактори за можливий ріст.\n"
        f"3) 2–3 фактори за можливе зниження/стабілізацію.\n"
        f"4) Короткий висновок, на що дивитися найближчими днями.\n"
        f"Не вигадуй фактів, яких немає в даних, і не давай гарантованих прогнозів."
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                params={"key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.3, "maxOutputTokens": 600},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                return None
            parts = candidates[0].get("content", {}).get("parts") or []
            text = "".join(str(p.get("text", "")) for p in parts).strip()
            return text or None
    except Exception as exc:
        logger.warning("Gemini analysis failed: %s", exc)
        return None


async def build_market_analysis(
    currency: str,
    *,
    source: SourceConfig | None,
    snapshot: StoredSnapshot | None,
    storage: RateStorage,
    tz: ZoneInfo,
    gemini_api_key: str = "",
    gemini_model: str = "gemini-2.5-flash",
) -> MarketAnalysis:
    code = currency.upper()
    now_utc = datetime.now(timezone.utc)
    source_id = source.id if source else None
    source_name = source.name if source else "Локальна база"

    nbu, headlines = await asyncio.gather(
        fetch_nbu_context(code, tz),
        fetch_financial_news(code, limit=5),
    )

    stats_7d = storage.get_currency_stats(
        code, since_utc=now_utc - timedelta(days=7), source_id=source_id
    )
    stats_30d = storage.get_currency_stats(
        code, since_utc=now_utc - timedelta(days=30), source_id=source_id
    )

    cash_rate = snapshot.rates.get(code) if snapshot else None
    eur_usd_cash = (
        snapshot.cross_rates["EUR/USD"].value
        if snapshot and "EUR/USD" in snapshot.cross_rates
        else None
    )

    analysis = MarketAnalysis(
        currency=code,
        source_name=source_name,
        cash_buy=cash_rate.buy if cash_rate else None,
        cash_sell=cash_rate.sell if cash_rate else None,
        nbu=nbu,
        stats_7d=stats_7d,
        stats_30d=stats_30d,
        eur_usd_cash=eur_usd_cash,
        headlines=headlines,
    )

    if gemini_api_key:
        ai_text = await _fetch_gemini_synthesis(
            analysis, api_key=gemini_api_key, model=gemini_model
        )
        if ai_text:
            analysis = MarketAnalysis(
                currency=analysis.currency,
                source_name=analysis.source_name,
                cash_buy=analysis.cash_buy,
                cash_sell=analysis.cash_sell,
                nbu=analysis.nbu,
                stats_7d=analysis.stats_7d,
                stats_30d=analysis.stats_30d,
                eur_usd_cash=analysis.eur_usd_cash,
                headlines=analysis.headlines,
                ai_summary=ai_text,
            )

    return analysis


def format_market_analysis(analysis: MarketAnalysis) -> str:
    code = analysis.currency
    flag = CURRENCY_FLAGS.get(code, "")
    nbu = analysis.nbu

    lines = [
        f"🧠 <b>Аналітика ринку: {flag} {code} / UAH</b>",
        "",
    ]

    # 1. Quantitative signals (cash vs NBU + spread)
    lines.append("<b>📊 Ринкові сигнали зараз:</b>")
    if analysis.cash_buy and analysis.cash_sell:
        spread = analysis.cash_sell - analysis.cash_buy
        spread_pct = spread / analysis.cash_buy * 100.0
        spread_note = (
            "⚠️ широкий (нервозність / очікування руху)"
            if spread_pct >= 1.0
            else "спокійний ринок"
        )
        lines.append(
            f"• Готівка ({escape(analysis.source_name)}): "
            f"<code>{analysis.cash_buy:.2f} — {analysis.cash_sell:.2f}</code> "
            f"(спред <code>{spread:.2f}</code> грн / {spread_pct:.2f}% — {spread_note})"
        )

    if nbu.current:
        nbu_changes: list[str] = []
        if nbu.week_ago:
            d7 = nbu.current - nbu.week_ago
            p7 = d7 / nbu.week_ago * 100.0
            nbu_changes.append(f"7д: {'+' if d7 > 0 else ''}{d7:.2f} ({'+' if p7 > 0 else ''}{p7:.2f}%)")
        if nbu.month_ago:
            d30 = nbu.current - nbu.month_ago
            p30 = d30 / nbu.month_ago * 100.0
            nbu_changes.append(f"30д: {'+' if d30 > 0 else ''}{d30:.2f} ({'+' if p30 > 0 else ''}{p30:.2f}%)")
        chg_str = f" | {', '.join(nbu_changes)}" if nbu_changes else ""
        lines.append(f"• Офіційний НБУ: <code>{nbu.current:.4f}</code>{chg_str}")

        if analysis.cash_sell:
            gap = analysis.cash_sell - nbu.current
            gap_pct = gap / nbu.current * 100.0
            if gap_pct > 1.5:
                gap_hint = "🔥 помітний перегрів готівки — можливий відкат при спокійному міжбанку"
            elif gap_pct < 0.15:
                gap_hint = "🟢 готівка майже впритул до НБУ — потенціал падіння обмежений"
            else:
                gap_hint = "⚖️ нормальний робочий відрив від НБУ"
            lines.append(
                f"• Відрив готівки від НБУ: <code>{'+' if gap > 0 else ''}{gap:.2f} грн</code> "
                f"({'+' if gap_pct > 0 else ''}{gap_pct:.2f}%) — {gap_hint}"
            )

    if code == "EUR" and (nbu.eur_usd_nbu or analysis.eur_usd_cash):
        pair_val = analysis.eur_usd_cash or nbu.eur_usd_nbu
        lines.append(
            f"• Світова пара EUR/USD: <code>{pair_val:.3f}</code> "
            f"<i>(курс EUR в Україні = USD/UAH × EUR/USD — часто євро рухається через світовий ринок, а не гривню)</i>"
        )

    # 2. Local range position
    if analysis.stats_30d and analysis.stats_30d.samples >= 2:
        st = analysis.stats_30d
        span = st.max_sell - st.min_sell
        pos_str = ""
        if span > 1e-6:
            pct_in_range = (st.current_sell - st.min_sell) / span * 100.0
            pos_str = f" — зараз на <b>{pct_in_range:.0f}%</b> діапазону"
        lines.append(
            f"• Локальний діапазон (30д, {st.samples} оновл.): "
            f"<code>{st.min_sell:.2f} — {st.max_sell:.2f}</code>{pos_str}"
        )

    # 3. Algorithmic directional summary (or AI summary if GEMINI_API_KEY is configured)
    if analysis.ai_summary:
        lines.append("")
        lines.append("<b>🤖 AI-розбір факторів (дані + новини):</b>")
        lines.append(escape(analysis.ai_summary))
    else:
        lines.append("")
        lines.append("<b>🧭 Що зараз підказують фактори:</b>")
        signals: list[str] = []
        if nbu.current and nbu.week_ago and nbu.month_ago:
            w_diff = nbu.current - nbu.week_ago
            m_diff = nbu.current - nbu.month_ago
            if w_diff > 0.15 and m_diff > 0.30:
                signals.append("📈 НБУ плавно веде курс вгору і за тиждень, і за місяць (висхідний тренд).")
            elif w_diff < -0.15 and m_diff < -0.30:
                signals.append("📉 Офіційний курс знижується і за тиждень, і за місяць (низхідний тренд).")
            elif w_diff < -0.10 and m_diff > 0.20:
                signals.append("🔄 Локальний відкат після місячного росту — часто це корекція, а не розворот.")
            elif w_diff > 0.10 and m_diff < -0.20:
                signals.append("🔄 Відскок вгору після місячного просідання.")
            else:
                signals.append("➡️ Курс НБУ рухається в боковику без різкого тренду.")

        signals.append(
            "🏛 Головні драйвери в Україні: інтервенції НБУ, ритм міжнародної допомоги/траншів, "
            "бюджетні виплати наприкінці місяця/року та світова пара EUR/USD (для євро)."
        )
        for s in signals:
            lines.append(f"• {s}")

    # 4. Live financial headlines
    if analysis.headlines:
        lines.append("")
        lines.append("<b>📰 Свіжі новини, що можуть впливати на курс:</b>")
        for h in analysis.headlines[:5]:
            title = escape(h.title)
            src = escape(h.source)
            if h.link:
                lines.append(f'• <a href="{escape(h.link)}">{title}</a> <i>({src})</i>')
            else:
                lines.append(f"• {title} <i>({src})</i>")

    lines.append("")
    lines.append("<i>⚠️ Це аналітика поточних факторів, а не фінансова гарантія руху курсу.</i>")
    return "\n".join(lines)
