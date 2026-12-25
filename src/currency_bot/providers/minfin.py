from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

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


def _parse_iso_dt(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)


def _extract_first_number(cell_text: str) -> float | None:
    """Extract the leading rate number from Minfin cells like '44,7232 -0.04'."""
    match = re.search(r"^\s*(\d+[.,]\d+|\d+)", cell_text.replace("\xa0", " "))
    return parse_number(match.group(1)) if match else None


def _extract_pair(cell_text: str) -> tuple[float | None, float | None]:
    """Extract 'buy / sell' from cells like '44,60 / 45,20' or '- / -'."""
    parts = cell_text.split("/")
    if len(parts) != 2:
        return None, None
    return parse_number(parts[0]), parse_number(parts[1])


def _currency_from_minfin_url(url: str) -> str | None:
    parts = [p.lower() for p in urlparse(url).path.split("/") if p]
    for p in parts:
        if p.upper() in SUPPORTED_CURRENCIES:
            return p.upper()
    return None


def parse_minfin_auction_html(html: str, source: SourceConfig) -> SourceUpdate | None:
    """Parse a Minfin auction page (e.g. /ua/currency/auction/usd/buy/lvov/)."""
    soup = BeautifulSoup(html, "html.parser")
    script = soup.select_one("script#__NEXT_DATA__")
    if script is None or not script.string:
        return None

    data = json.loads(script.string)
    initial_state = data.get("props", {}).get("initialState", {})
    rate_obj = initial_state.get("currencyRates", {}).get("currencyRate") or {}
    ops = initial_state.get("operations", {}).get("operations") or []

    currency = (
        str(rate_obj.get("currency") or _currency_from_minfin_url(source.url) or "USD").upper()
    )
    avg_buy = parse_number(str(rate_obj.get("rateBuy") or ""))
    avg_sell = parse_number(str(rate_obj.get("rateSell") or ""))
    published_at = _parse_iso_dt(rate_obj.get("lastUpdated") or rate_obj.get("date"))

    # Collect concrete exchangers & private offers
    dedup_offers: dict[tuple[str, str], MarketOffer] = {}
    buy_vals: list[float] = []
    sell_vals: list[float] = []

    for op in ops:
        if not isinstance(op, dict):
            continue
        rate_info = op.get("rate")
        buy: float | None = None
        sell: float | None = None

        if isinstance(rate_info, dict):
            buy_obj = rate_info.get("buy")
            sell_obj = rate_info.get("sell")
            buy_raw = buy_obj.get("raw") if isinstance(buy_obj, dict) else buy_obj
            sell_raw = sell_obj.get("raw") if isinstance(sell_obj, dict) else sell_obj
            buy = float(buy_raw) if isinstance(buy_raw, (int, float)) and buy_raw > 0 else parse_number(str(buy_raw or ""))
            sell = float(sell_raw) if isinstance(sell_raw, (int, float)) and sell_raw > 0 else parse_number(str(sell_raw or ""))
        elif rate_info is not None:
            single = parse_number(str(rate_info))
            op_kind = str(op.get("type") or "").lower()
            if single is not None:
                if op_kind == "buy":
                    buy = single
                elif op_kind == "sell":
                    sell = single
                else:
                    continue

        if buy is None and sell is None:
            continue

        if buy is not None:
            buy_vals.append(buy)
        if sell is not None:
            sell_vals.append(sell)

        office = op.get("office") if isinstance(op.get("office"), dict) else {}
        office_name = str(office.get("name") or "").strip()
        op_type = str(op.get("type") or "")
        if not office_name:
            office_name = "Обмінник" if op_type == "exchanger" else "Приватна пропозиція"

        address = str(op.get("address") or "").strip()
        city_obj = op.get("city") if isinstance(op.get("city"), dict) else {}
        city_name = str(city_obj.get("name") or source.city or "").strip()
        location = address if address else city_name
        if address and city_name and city_name.lower() not in address.lower():
            location = f"{city_name}, {address}"

        updated_raw = op.get("updated") or op.get("branchIdUpdated") or ""
        updated_short = ""
        if updated_raw:
            dt = _parse_iso_dt(str(updated_raw))
            updated_short = dt.strftime("%H:%M UTC")

        key = (office_name.lower(), address.lower())
        if key not in dedup_offers:
            dedup_offers[key] = MarketOffer(
                entity=office_name,
                currency=currency,
                buy=buy,
                sell=sell,
                location=location,
                category="exchanger" if op_type == "exchanger" else "private",
                updated_text=updated_short,
            )

    if (avg_buy is None or avg_sell is None) and buy_vals and sell_vals:
        buy_vals.sort()
        sell_vals.sort()
        avg_buy = avg_buy or buy_vals[len(buy_vals) // 2]
        avg_sell = avg_sell or sell_vals[len(sell_vals) // 2]

    if avg_buy is None or avg_sell is None:
        return None

    # Keep top offers sorted cleanly: highest buy + lowest sell (up to 16 concrete offers)
    all_offers = list(dedup_offers.values())
    top_buy = sorted(
        [o for o in all_offers if o.buy is not None],
        key=lambda o: o.buy or 0.0,
        reverse=True,
    )[:8]
    top_sell = sorted(
        [o for o in all_offers if o.sell is not None],
        key=lambda o: o.sell or 999999.0,
    )[:8]
    merged_offers: list[MarketOffer] = []
    seen_offer_keys: set[tuple[str, str]] = set()
    for o in top_buy + top_sell:
        k = (o.entity, o.location)
        if k not in seen_offer_keys:
            seen_offer_keys.add(k)
            merged_offers.append(o)

    ref = f"auction_{published_at.strftime('%Y%m%d%H%M')}"
    return SourceUpdate(
        source_id=source.id,
        external_ref=ref,
        published_at=published_at,
        source_url=source.url,
        rates={currency: CurrencyRate(currency=currency, buy=round(avg_buy, 4), sell=round(avg_sell, 4))},
        offers=merged_offers,
    )


def parse_minfin_currency_html(html: str, source: SourceConfig) -> SourceUpdate | None:
    """Parse Minfin currency pages (/ua/currency/ or /ua/currency/usd/, /eur/, etc.)."""
    soup = BeautifulSoup(html, "html.parser")
    tables = soup.select("table")
    if not tables:
        return None

    page_currency = _currency_from_minfin_url(source.url)
    bank_avg_rates: dict[str, CurrencyRate] = {}
    cash_market_rates: dict[str, CurrencyRate] = {}
    offers: list[MarketOffer] = []

    for tbl in tables:
        rows = [
            [cell.get_text(" ", strip=True) for cell in tr.select("th,td")]
            for tr in tbl.select("tr")
        ]
        if len(rows) < 2:
            continue
        header_text = " ".join(rows[0]).lower()

        # Table with NBU column -> Banks average + NBU
        if "нбу" in header_text and "купівля" in header_text:
            for row in rows[1:]:
                if len(row) < 3:
                    continue
                code = row[0].strip().upper()
                if code not in SUPPORTED_CURRENCIES:
                    continue
                buy = _extract_first_number(row[1])
                sell = _extract_first_number(row[2])
                nbu = _extract_first_number(row[3]) if len(row) > 3 else None
                if buy and sell:
                    bank_avg_rates[code] = CurrencyRate(code, round(buy, 4), round(sell, 4))
                    offers.append(
                        MarketOffer(
                            entity="Середній у банках",
                            currency=code,
                            buy=round(buy, 4),
                            sell=round(sell, 4),
                            location="Україна",
                            category="market",
                        )
                    )
                if nbu:
                    offers.append(
                        MarketOffer(
                            entity="Курс НБУ",
                            currency=code,
                            buy=round(nbu, 4),
                            sell=round(nbu, 4),
                            location="Офіційний",
                            category="nbu",
                        )
                    )

        # Table with Currency | Buy | Sell (no NBU column) -> cash market (or interbank later on page)
        elif "валюта" in header_text and "купівля" in header_text and "нбу" not in header_text:
            body_text = " ".join(" ".join(r) for r in rows[1:]).lower()
            is_interbank = "закриття попереднього дня" in body_text
            for row in rows[1:]:
                if len(row) < 3:
                    continue
                code = row[0].strip().upper()
                if code not in SUPPORTED_CURRENCIES:
                    continue
                buy = _extract_first_number(row[1])
                sell = _extract_first_number(row[2])
                if not (buy and sell):
                    continue
                if is_interbank:
                    offers.append(
                        MarketOffer(
                            entity="Міжбанк",
                            currency=code,
                            buy=round(buy, 4),
                            sell=round(sell, 4),
                            location="Україна",
                            category="interbank",
                        )
                    )
                elif code not in cash_market_rates:
                    cash_market_rates[code] = CurrencyRate(code, round(buy, 4), round(sell, 4))
                    offers.append(
                        MarketOffer(
                            entity="Готівковий ринок",
                            currency=code,
                            buy=round(buy, 4),
                            sell=round(sell, 4),
                            location="Україна",
                            category="market",
                        )
                    )

        # Banks breakdown table (on single-currency page like /ua/currency/usd/)
        elif "банки" in header_text and page_currency:
            for row in rows[1:]:
                if len(row) < 3:
                    continue
                bank_name = row[0].strip()
                if not bank_name or "купівля" in bank_name.lower():
                    continue
                cash_buy, cash_sell = _extract_pair(row[1])
                card_buy, card_sell = _extract_pair(row[2])
                upd = row[3].strip() if len(row) > 3 else ""

                if cash_buy or cash_sell:
                    offers.append(
                        MarketOffer(
                            entity=bank_name,
                            currency=page_currency,
                            buy=cash_buy,
                            sell=cash_sell,
                            location="Каса банку",
                            category="bank_cash",
                            updated_text=upd,
                        )
                    )
                if card_buy or card_sell:
                    offers.append(
                        MarketOffer(
                            entity=bank_name,
                            currency=page_currency,
                            buy=card_buy,
                            sell=card_sell,
                            location="Картка",
                            category="bank_card",
                            updated_text=upd,
                        )
                    )

    # Prefer cash market rates as primary, fall back to bank average
    primary_rates = dict(bank_avg_rates)
    primary_rates.update(cash_market_rates)
    if not primary_rates:
        return None

    now = datetime.now(timezone.utc)
    return SourceUpdate(
        source_id=source.id,
        external_ref=f"minfin_{now.strftime('%Y%m%d%H%M')}",
        published_at=now,
        source_url=source.url,
        rates=primary_rates,
        offers=offers[:24],
    )


class MinfinAuctionProvider(RateProvider):
    async def fetch(self) -> list[SourceUpdate]:
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=self.timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.get(self.source.url)
            resp.raise_for_status()
            update = parse_minfin_auction_html(resp.text, self.source)
            logger.debug(
                "MinfinAuction provider %s fetched update=%s offers=%d",
                self.source.id,
                update is not None,
                len(update.offers) if update else 0,
            )
            return [update] if update else []


class MinfinCurrencyProvider(RateProvider):
    async def fetch(self) -> list[SourceUpdate]:
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=self.timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.get(self.source.url)
            resp.raise_for_status()
            update = parse_minfin_currency_html(resp.text, self.source)
            logger.debug(
                "MinfinCurrency provider %s fetched update=%s rates=%d offers=%d",
                self.source.id,
                update is not None,
                len(update.rates) if update else 0,
                len(update.offers) if update else 0,
            )
            return [update] if update else []
