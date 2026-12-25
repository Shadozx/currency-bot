from __future__ import annotations

import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from currency_bot.models import (
    SUPPORTED_CURRENCIES,
    CrossRate,
    CurrencyRate,
    MarketOffer,
    SourceUpdate,
    UsdtTariff,
)

# Matches lines like:
#   🇺🇸USD 44,9 - 45,2
#   USD 44.9 - 45.2
#   🇵🇱PLN 10,82 – 10,9
_CURRENCY_RE = re.compile(
    r"(?m)^[^\nA-Za-z0-9]{0,16}\b("
    + "|".join(SUPPORTED_CURRENCIES)
    + r")\b\s*[:\-–—]?\s*(\d+(?:[.,]\d+)?)\s*[-–—/]\s*(\d+(?:[.,]\d+)?)\s*$"
)

# Matches lines like:
#   EUR/USD 1,073
#   USD/EUR 1,078
_CROSS_RE = re.compile(
    r"(?m)^\s*([A-Z]{3}/[A-Z]{3})\s*[:\-–—]?\s*(\d+(?:[.,]\d+)?)\s*$"
)

# Matches USDT tariff lines (e.g. "<our $ - your USDT>: <percent> ...")
_USDT_RE = re.compile(
    r"(?m)^\s*(Наш\s+(?:\$|USDT)[^\n:]{0,40})\s*:\s*([^\n]+?)\s*$",
    re.IGNORECASE,
)

# Optional street/city address header line in Ukrainian channel posts
_ADDRESS_RE = re.compile(
    r"(?m)^\s*((?:м\.|вул\.|пр\.|просп\.|пл\.)[^\n]{4,80})\s*$",
    re.IGNORECASE,
)


def _to_float(raw: str) -> float:
    return float(raw.replace(",", ".").strip())


def parse_rate_text(
    text: str,
    *,
    post_id: int,
    posted_at: datetime,
    source_id: str = "obmen24_lviv",
    source_name: str = "",
    channel_username: str = "obmen24Lviv",
) -> SourceUpdate | None:
    """Parse a single channel post text into a SourceUpdate if it contains exchange rates."""
    if not text:
        return None

    normalized = text.replace("\r\n", "\n").replace("\xa0", " ")
    rates: dict[str, CurrencyRate] = {}

    for match in _CURRENCY_RE.finditer(normalized):
        code = match.group(1).upper()
        buy = _to_float(match.group(2))
        sell = _to_float(match.group(3))
        if buy <= 0 or sell <= 0 or sell < buy * 0.8 or sell > buy * 1.5:
            continue
        if code not in rates:
            rates[code] = CurrencyRate(currency=code, buy=buy, sell=sell)

    # Require at least 2 currencies to reliably distinguish rate posts from promos
    if len(rates) < 2:
        return None

    cross_rates: dict[str, CrossRate] = {}
    for match in _CROSS_RE.finditer(normalized):
        pair = match.group(1).upper()
        val = _to_float(match.group(2))
        if val > 0 and pair not in cross_rates:
            cross_rates[pair] = CrossRate(pair=pair, value=val)

    usdt_tariffs: list[UsdtTariff] = []
    seen_labels: set[str] = set()
    for match in _USDT_RE.finditer(normalized):
        label = re.sub(r"\s+", " ", match.group(1)).strip()
        rate_text = re.sub(r"\s+", " ", match.group(2)).strip()
        if label.lower() not in seen_labels:
            seen_labels.add(label.lower())
            usdt_tariffs.append(UsdtTariff(label=label, rate_text=rate_text))

    addr_match = _ADDRESS_RE.search(normalized)
    location = addr_match.group(1).strip() if addr_match else ""
    entity_label = source_name or f"@{channel_username}"

    offers = [
        MarketOffer(
            entity=entity_label,
            currency=code,
            buy=rate.buy,
            sell=rate.sell,
            location=location,
            category="exchanger",
        )
        for code, rate in rates.items()
    ]

    return SourceUpdate(
        source_id=source_id,
        external_ref=str(post_id),
        published_at=posted_at.astimezone(timezone.utc),
        source_url=f"https://t.me/{channel_username}/{post_id}",
        rates=rates,
        cross_rates=cross_rates,
        usdt_tariffs=usdt_tariffs,
        offers=offers,
        raw_text=normalized.strip(),
    )


def _extract_message_text(node) -> str:
    """Convert Telegram HTML message node to plain text preserving line breaks."""
    parts: list[str] = []
    for child in node.descendants:
        if getattr(child, "name", None) == "br":
            parts.append("\n")
        elif isinstance(child, str):
            parts.append(child)
    return "".join(parts)


def parse_channel_html(
    html: str,
    channel_username: str,
    *,
    source_id: str | None = None,
    source_name: str = "",
) -> list[SourceUpdate]:
    """Parse all exchange rate posts from a https://t.me/s/<channel> HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    results: list[SourceUpdate] = []
    clean_chan = channel_username.lstrip("@")
    prefix = f"{clean_chan.lower()}/"
    effective_source_id = source_id or clean_chan.lower()

    for msg_div in soup.select("div.tgme_widget_message"):
        data_post = (msg_div.get("data-post") or "").strip()
        if not data_post or "/" not in data_post:
            continue
        chan_part, _, id_part = data_post.partition("/")
        if chan_part.lower() + "/" != prefix:
            continue
        try:
            post_id = int(id_part)
        except ValueError:
            continue

        text_node = msg_div.select_one("div.tgme_widget_message_text")
        if text_node is None:
            continue

        time_node = msg_div.select_one("time[datetime]")
        if time_node and time_node.get("datetime"):
            posted_at = datetime.fromisoformat(time_node["datetime"].replace("Z", "+00:00"))
        else:
            posted_at = datetime.now(timezone.utc)

        text = _extract_message_text(text_node)
        parsed = parse_rate_text(
            text,
            post_id=post_id,
            posted_at=posted_at,
            source_id=effective_source_id,
            source_name=source_name,
            channel_username=clean_chan,
        )
        if parsed is not None:
            results.append(parsed)

    results.sort(key=lambda p: p.numeric_post_id)
    return results
