from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

SUPPORTED_CURRENCIES: tuple[str, ...] = ("USD", "EUR", "PLN", "GBP", "CHF", "CAD")

CURRENCY_FLAGS: dict[str, str] = {
    "USD": "🇺🇸",
    "EUR": "🇪🇺",
    "PLN": "🇵🇱",
    "GBP": "🇬🇧",
    "CHF": "🇨🇭",
    "CAD": "🇨🇦",
}

SOURCE_KIND_ICONS: dict[str, str] = {
    "telegram": "📢",
    "minfin_auction": "🏙",
    "minfin_currency": "🏦",
    "website": "🌐",
}


@dataclass(frozen=True)
class SourceConfig:
    id: str
    name: str
    kind: str  # "telegram", "minfin_auction", "minfin_currency", "website"
    url: str
    city: str = ""
    enabled: bool = True
    config: dict[str, Any] = field(default_factory=dict)
    last_checked_at: datetime | None = None
    last_error: str | None = None
    last_ref: str | None = None
    last_published_at: datetime | None = None

    @property
    def icon(self) -> str:
        return SOURCE_KIND_ICONS.get(self.kind, "📡")

    @property
    def apply_new_usd_offset(self) -> bool:
        """Whether this source reports old-style USD where +offset applies for new USD."""
        if "apply_new_usd_offset" in self.config:
            return bool(self.config["apply_new_usd_offset"])
        return self.kind == "telegram"


@dataclass(frozen=True)
class CurrencyRate:
    currency: str
    buy: float
    sell: float

    @property
    def spread(self) -> float:
        return round(self.sell - self.buy, 4)


@dataclass(frozen=True)
class CrossRate:
    pair: str
    value: float


@dataclass(frozen=True)
class UsdtTariff:
    label: str
    rate_text: str


@dataclass(frozen=True)
class MarketOffer:
    """Concrete entity offering a rate (e.g. an exchanger with address, a bank, or NBU)."""

    entity: str
    currency: str
    buy: float | None = None
    sell: float | None = None
    location: str = ""
    category: str = ""  # "exchanger", "bank_cash", "bank_card", "nbu", "market"
    updated_text: str = ""


@dataclass(frozen=True)
class SourceUpdate:
    """Universal parsed snapshot returned by any rate provider."""

    source_id: str
    external_ref: str  # Telegram post_id as str, or timestamp/hash for websites
    published_at: datetime  # timezone-aware UTC
    source_url: str
    rates: dict[str, CurrencyRate]
    cross_rates: dict[str, CrossRate] = field(default_factory=dict)
    usdt_tariffs: list[UsdtTariff] = field(default_factory=list)
    offers: list[MarketOffer] = field(default_factory=list)
    raw_text: str = ""

    @property
    def numeric_post_id(self) -> int:
        return int(self.external_ref) if self.external_ref.isdigit() else 0

    def content_signature(self) -> tuple:
        """Normalized signature of parsed numeric data to detect actual rate changes."""
        rates_sig = tuple(
            (code, round(rate.buy, 4), round(rate.sell, 4))
            for code, rate in sorted(self.rates.items())
        )
        cross_sig = tuple(
            (pair, round(cr.value, 4))
            for pair, cr in sorted(self.cross_rates.items())
        )
        usdt_sig = tuple((t.label, t.rate_text) for t in self.usdt_tariffs)
        return (rates_sig, cross_sig, usdt_sig)


# Backward-compatible alias for older imports/tests
ParsedPost = SourceUpdate


@dataclass(frozen=True)
class StoredSnapshot:
    id: int
    source_id: str
    post_id: int
    external_ref: str
    source_url: str
    posted_at: datetime  # UTC
    recorded_at: datetime  # UTC
    rates: dict[str, CurrencyRate]
    cross_rates: dict[str, CrossRate]
    usdt_tariffs: list[UsdtTariff]
    offers: list[MarketOffer] = field(default_factory=list)


@dataclass(frozen=True)
class CurrencyStats:
    currency: str
    samples: int
    current_buy: float
    current_sell: float
    first_buy: float
    first_sell: float
    min_buy: float
    max_buy: float
    avg_buy: float
    min_sell: float
    max_sell: float
    avg_sell: float

    @property
    def buy_change(self) -> float:
        return round(self.current_buy - self.first_buy, 4)

    @property
    def sell_change(self) -> float:
        return round(self.current_sell - self.first_sell, 4)

    @property
    def buy_change_pct(self) -> float:
        return (
            ((self.current_buy - self.first_buy) / self.first_buy * 100.0)
            if self.first_buy
            else 0.0
        )

    @property
    def sell_change_pct(self) -> float:
        return (
            ((self.current_sell - self.first_sell) / self.first_sell * 100.0)
            if self.first_sell
            else 0.0
        )


@dataclass(frozen=True)
class UserSettings:
    chat_id: int
    new_usd_buy_offset: float = 0.10
    new_usd_sell_offset: float = 0.10
    step_alert_pct: float = 0.5
    daily_alert_pct: float = 1.0
    alerts_enabled: bool = True
    alert_currencies: tuple[str, ...] = SUPPORTED_CURRENCIES
    digest_enabled: bool = False
    digest_times: tuple[str, ...] = ("09:00", "19:30")
    extremum_alerts_enabled: bool = True


@dataclass(frozen=True)
class PortfolioEntry:
    id: int
    chat_id: int
    currency: str  # USD, USD_NEW, EUR, PLN, ...
    amount: float
    entry_rate: float
    note: str
    created_at: datetime


@dataclass(frozen=True)
class PriceWatch:
    id: int
    chat_id: int
    currency: str  # USD, USD_NEW, EUR, PLN, ...
    side: str  # "buy" (exchanger buys from user) or "sell" (exchanger sells to user)
    operator: str  # "<=" or ">="
    target: float
    created_at: datetime
    source_id: str = "*"  # "*" means any enabled source
    keep_tracking: bool = True
    last_notified_value: float | None = None
    note: str = ""


@dataclass(frozen=True)
class AlertEvent:
    kind: str  # "step", "daily", "watch", "extremum"
    source_id: str
    currency: str
    side: str  # "buy" or "sell"
    old_value: float
    new_value: float
    delta: float
    delta_pct: float
    threshold_pct: float | None = None
    watch_id: int | None = None
    watch_operator: str | None = None
    watch_target: float | None = None
    watch_keep_tracking: bool = False
    is_better_follow_up: bool = False
    watch_note: str = ""
    extremum_period_days: int | None = None
    extremum_type: str | None = None  # "min" or "max"
