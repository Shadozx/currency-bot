from __future__ import annotations

from currency_bot.models import SourceConfig, SourceUpdate
from currency_bot.providers.telegram import TelegramChannelProvider


class ChannelScraper:
    """Backward-compatible wrapper around TelegramChannelProvider."""

    def __init__(self, channel_username: str, timeout: float = 20.0) -> None:
        clean = channel_username.lstrip("@")
        self.channel_username = clean
        self._provider = TelegramChannelProvider(
            SourceConfig(
                id=clean.lower(),
                name=f"@{clean}",
                kind="telegram",
                url=f"https://t.me/{clean}",
            ),
            timeout=timeout,
        )

    async def fetch_rate_posts(self) -> list[SourceUpdate]:
        return await self._provider.fetch()
