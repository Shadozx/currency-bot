from __future__ import annotations

from currency_bot.models import SourceConfig
from currency_bot.providers.base import RateProvider
from currency_bot.providers.minfin import MinfinAuctionProvider, MinfinCurrencyProvider
from currency_bot.providers.telegram import TelegramChannelProvider
from currency_bot.providers.website import GenericWebsiteProvider


def create_provider(source: SourceConfig, *, timeout: float = 20.0) -> RateProvider:
    if source.kind == "telegram":
        return TelegramChannelProvider(source, timeout=timeout)
    if source.kind == "minfin_auction":
        return MinfinAuctionProvider(source, timeout=timeout)
    if source.kind == "minfin_currency":
        return MinfinCurrencyProvider(source, timeout=timeout)
    if source.kind == "website":
        return GenericWebsiteProvider(source, timeout=timeout)
    raise ValueError(f"Unsupported source kind: {source.kind!r}")
