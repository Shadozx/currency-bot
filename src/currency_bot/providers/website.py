from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import httpx
from bs4 import BeautifulSoup

from currency_bot.models import (
    SUPPORTED_CURRENCIES,
    CurrencyRate,
    MarketOffer,
    SourceConfig,
    SourceUpdate,
)
from currency_bot.providers.base import DEFAULT_HEADERS, RateProvider, parse_number

logger = logging.getLogger(__name__)

_CURRENCY_ALIASES: dict[str, str] = {
    "USD": "USD",
    "ДОЛАР": "USD",
    "ДОЛЛАР": "USD",
    "EUR": "EUR",
    "ЄВРО": "EUR",
    "ЕВРО": "EUR",
    "PLN": "PLN",
    "ЗЛОТИЙ": "PLN",
    "ЗЛОТЫЙ": "PLN",
    "GBP": "GBP",
    "ФУНТ": "GBP",
    "CHF": "CHF",
    "ФРАНК": "CHF",
    "CAD": "CAD",
}

_LINE_PAIR_RE = re.compile(
    r"(?i)\b("
    + "|".join(SUPPORTED_CURRENCIES)
    + r")\b[^\n\d]{0,20}(\d{1,3}(?:[.,]\d{1,4})?)[^\n\d]{1,12}(\d{1,3}(?:[.,]\d{1,4})?)"
)


def _detect_currency_in_text(text: str) -> str | None:
    upper = text.upper()
    for token, code in _CURRENCY_ALIASES.items():
        if re.search(rf"(?<![A-ZА-ЯІЇЄҐ]){re.escape(token)}(?![A-ZА-ЯІЇЄҐ])", upper):
            return code
    return None


def _valid_pair(buy: float | None, sell: float | None) -> bool:
    if buy is None or sell is None:
        return False
    if buy < 5.0 or sell < 5.0 or buy > 200.0 or sell > 200.0:
        return False
    return buy * 0.85 <= sell <= buy * 1.35


def parse_generic_website_html(html: str, source: SourceConfig) -> SourceUpdate | None:
    """Generic auto-parser for arbitrary exchange rate websites (tables + text fallback)."""
    soup = BeautifulSoup(html, "html.parser")

    # Optional narrowing by CSS selector from source.config
    selector = source.config.get("css_selector")
    root = soup.select_one(selector) if selector else soup
    if root is None:
        root = soup

    rates: dict[str, CurrencyRate] = {}

    # 1. Optional custom regex in source.config: must capture (currency, buy, sell)
    custom_regex = source.config.get("regex")
    if custom_regex:
        text = root.get_text("\n", strip=True)
        for m in re.finditer(custom_regex, text, re.MULTILINE | re.IGNORECASE):
            code = _detect_currency_in_text(m.group(1))
            buy = parse_number(m.group(2))
            sell = parse_number(m.group(3))
            if code and _valid_pair(buy, sell) and code not in rates:
                rates[code] = CurrencyRate(code, round(buy, 4), round(sell, 4))

    # 2. Automatic HTML table scanning
    if not rates:
        for tr in root.select("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.select("th,td")]
            if len(cells) < 3:
                continue
            code = _detect_currency_in_text(cells[0]) or _detect_currency_in_text(
                " ".join(cells[:2])
            )
            if not code or code in rates:
                continue

            nums: list[float] = []
            for cell in cells[1:]:
                val = parse_number(cell)
                if val is not None and 5.0 <= val <= 200.0:
                    nums.append(val)
            if len(nums) >= 2 and _valid_pair(nums[0], nums[1]):
                rates[code] = CurrencyRate(code, round(nums[0], 4), round(nums[1], 4))

    # 3. Text line fallback
    if not rates:
        text = root.get_text("\n", strip=True)
        for m in _LINE_PAIR_RE.finditer(text):
            code = m.group(1).upper()
            buy = parse_number(m.group(2))
            sell = parse_number(m.group(3))
            if _valid_pair(buy, sell) and code not in rates:
                rates[code] = CurrencyRate(code, round(buy, 4), round(sell, 4))

    if not rates:
        return None

    now = datetime.now(timezone.utc)
    offers = [
        MarketOffer(
            entity=source.name,
            currency=code,
            buy=r.buy,
            sell=r.sell,
            location=source.city,
            category="website",
        )
        for code, r in rates.items()
    ]
    return SourceUpdate(
        source_id=source.id,
        external_ref=f"web_{now.strftime('%Y%m%d%H%M')}",
        published_at=now,
        source_url=source.url,
        rates=rates,
        offers=offers,
    )


class GenericWebsiteProvider(RateProvider):
    async def fetch(self) -> list[SourceUpdate]:
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=self.timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.get(self.source.url)
            resp.raise_for_status()
            update = parse_generic_website_html(resp.text, self.source)
            logger.debug(
                "Website provider %s fetched update=%s rates=%d",
                self.source.id,
                update is not None,
                len(update.rates) if update else 0,
            )
            return [update] if update else []
