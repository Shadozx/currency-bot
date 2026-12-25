from __future__ import annotations

import re
from dataclasses import dataclass

from currency_bot.models import (
    CURRENCY_FLAGS,
    SUPPORTED_CURRENCIES,
    PriceWatch,
    SourceConfig,
    StoredSnapshot,
    UserSettings,
)

_CURRENCY_TOKENS: dict[str, str] = {
    "usd": "USD",
    "$": "USD",
    "долар": "USD",
    "долара": "USD",
    "доларів": "USD",
    "долари": "USD",
    "бакс": "USD",
    "баксів": "USD",
    "eur": "EUR",
    "€": "EUR",
    "євро": "EUR",
    "евро": "EUR",
    "pln": "PLN",
    "zł": "PLN",
    "злотий": "PLN",
    "злотих": "PLN",
    "злоті": "PLN",
    "gbp": "GBP",
    "£": "GBP",
    "фунт": "GBP",
    "фунтів": "GBP",
    "chf": "CHF",
    "франк": "CHF",
    "франків": "CHF",
    "cad": "CAD",
    "uah": "UAH",
    "₴": "UAH",
    "грн": "UAH",
    "гривень": "UAH",
    "гривні": "UAH",
}

_TOKEN_PATTERN = "|".join(
    sorted((re.escape(k) for k in _CURRENCY_TOKENS), key=len, reverse=True)
)

# Matches expressions like:
#   "1000 eur", "500$", "$500", "1 000 eur", "50000 uah", "250.5 USD"
_AMOUNT_FIRST_RE = re.compile(
    rf"^\s*(\d[\d\s]*(?:[.,]\d+)?)\s*({_TOKEN_PATTERN})\s*$",
    re.IGNORECASE,
)
_SYMBOL_FIRST_RE = re.compile(
    rf"^\s*({_TOKEN_PATTERN})\s*(\d[\d\s]*(?:[.,]\d+)?)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CalcQuery:
    amount: float
    currency: str  # USD, EUR, PLN, GBP, CHF, CAD, or UAH


def parse_calc_query(text: str) -> CalcQuery | None:
    if not text or len(text) > 40:
        return None
    cleaned = text.strip()
    m = _AMOUNT_FIRST_RE.match(cleaned)
    if m:
        raw_num, raw_tok = m.group(1), m.group(2)
    else:
        m = _SYMBOL_FIRST_RE.match(cleaned)
        if not m:
            return None
        raw_tok, raw_num = m.group(1), m.group(2)

    try:
        amount = float(raw_num.replace(" ", "").replace(",", "."))
    except ValueError:
        return None
    if amount <= 0 or amount > 1_000_000_000:
        return None

    currency = _CURRENCY_TOKENS.get(raw_tok.lower())
    if not currency:
        return None
    return CalcQuery(amount=amount, currency=currency)


def _fmt_money(value: float) -> str:
    return f"{value:,.2f}".replace(",", " ")


def format_calc_result(
    query: CalcQuery,
    *,
    source: SourceConfig,
    snapshot: StoredSnapshot,
    user: UserSettings,
    watches: list[PriceWatch],
) -> str:
    amt_str = (
        f"{query.amount:,.0f}".replace(",", " ")
        if abs(query.amount - round(query.amount)) < 1e-6
        else _fmt_money(query.amount)
    )

    if query.currency == "UAH":
        lines = [
            f"🧮 <b>Калькулятор: {amt_str} грн</b>",
            f"<i>Джерело: {source.name}</i>",
            "",
            "<b>Скільки валюти можна купити зараз:</b>",
        ]
        for code in SUPPORTED_CURRENCIES:
            r = snapshot.rates.get(code)
            if r is None or r.sell <= 0:
                continue
            flag = CURRENCY_FLAGS.get(code, "")
            qty = query.amount / r.sell
            lines.append(
                f"• {flag} <b>{code}</b>: <code>{_fmt_money(qty)}</code> (по {r.sell:.2f})"
            )
            if code == "USD" and source.apply_new_usd_offset:
                new_sell = r.sell + user.new_usd_sell_offset
                new_qty = query.amount / new_sell
                lines.append(
                    f"• 💵 <b>USD новий</b>: <code>{_fmt_money(new_qty)}</code> (по {new_sell:.2f})"
                )
        return "\n".join(lines)

    rate = snapshot.rates.get(query.currency)
    if rate is None:
        return f"🧮 Валюта <b>{query.currency}</b> відсутня в джерелі {source.name}."

    flag = CURRENCY_FLAGS.get(query.currency, "")
    sell_to_booth_uah = query.amount * rate.buy
    buy_from_booth_uah = query.amount * rate.sell

    lines = [
        f"🧮 <b>Калькулятор: {amt_str} {flag} {query.currency}</b>",
        f"<i>Джерело: {source.name}</i>",
        "",
        f"💸 <b>Здати</b> ({rate.buy:.2f}): отримаєш <code>{_fmt_money(sell_to_booth_uah)} грн</code>",
        f"🛒 <b>Купити</b> ({rate.sell:.2f}): заплатиш <code>{_fmt_money(buy_from_booth_uah)} грн</code>",
    ]

    if query.currency == "USD" and source.apply_new_usd_offset:
        new_buy = rate.buy + user.new_usd_buy_offset
        new_sell = rate.sell + user.new_usd_sell_offset
        lines.extend(
            [
                "",
                "💵 <b>USD новий:</b>",
                f"  • Здати ({new_buy:.2f}): <code>{_fmt_money(query.amount * new_buy)} грн</code>",
                f"  • Купити ({new_sell:.2f}): <code>{_fmt_money(query.amount * new_sell)} грн</code>",
            ]
        )

    # Compare against user's active goals for this currency!
    matching_goals = [
        w
        for w in watches
        if w.currency == query.currency
        or (query.currency == "USD" and w.currency == "USD_NEW" and source.apply_new_usd_offset)
    ]
    if matching_goals:
        lines.append("")
        lines.append("🎯 <b>Порівняння з твоїми цілями:</b>")
        for w in matching_goals:
            is_new_usd = w.currency == "USD_NEW"
            cur_rate_val = rate.buy if w.side == "buy" else rate.sell
            if is_new_usd:
                cur_rate_val += (
                    user.new_usd_buy_offset if w.side == "buy" else user.new_usd_sell_offset
                )
            now_uah = query.amount * cur_rate_val
            goal_uah = query.amount * w.target
            diff_uah = goal_uah - now_uah
            label = "USD новий" if is_new_usd else w.currency
            if w.side == "buy":
                # User wants to exchange foreign currency for UAH -> higher goal_uah is better
                sign = "+" if diff_uah >= 0 else ""
                lines.append(
                    f"  • Здати {label} по {w.target:.2f}: <code>{_fmt_money(goal_uah)} грн</code> "
                    f"(<b>{sign}{_fmt_money(diff_uah)} грн</b> від зараз)"
                )
            else:
                # User wants to buy currency -> lower goal_uah saves money
                savings = now_uah - goal_uah
                sign = "+" if savings >= 0 else ""
                lines.append(
                    f"  • Купити {label} по {w.target:.2f}: <code>{_fmt_money(goal_uah)} грн</code> "
                    f"(економія: <b>{sign}{_fmt_money(savings)} грн</b>)"
                )

    return "\n".join(lines)
