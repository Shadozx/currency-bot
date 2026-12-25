"""Rate providers for Telegram channels, Minfin pages, and arbitrary websites."""

from currency_bot.providers.base import RateProvider, detect_source_from_input
from currency_bot.providers.registry import create_provider

__all__ = ["RateProvider", "create_provider", "detect_source_from_input"]
