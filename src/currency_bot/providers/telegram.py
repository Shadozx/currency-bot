from __future__ import annotations

import logging

import httpx

from currency_bot.models import SourceConfig, SourceUpdate
from currency_bot.parser import parse_channel_html
from currency_bot.providers.base import (
    DEFAULT_HEADERS,
    RateProvider,
    extract_telegram_username,
)

logger = logging.getLogger(__name__)


class TelegramChannelProvider(RateProvider):
    def __init__(self, source: SourceConfig, timeout: float = 20.0) -> None:
        super().__init__(source, timeout=timeout)
        username = extract_telegram_username(source.url)
        if not username:
            raise ValueError(f"Could not extract Telegram username from {source.url!r}")
        self.channel_username = username
        self._web_url = f"https://t.me/s/{username}"

    async def fetch(self) -> list[SourceUpdate]:
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=self.timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.get(self._web_url)
            resp.raise_for_status()
            updates = parse_channel_html(
                resp.text,
                self.channel_username,
                source_id=self.source.id,
                source_name=self.source.name,
            )
            logger.debug(
                "Telegram provider %s fetched %d rate post(s)",
                self.source.id,
                len(updates),
            )
            return updates
