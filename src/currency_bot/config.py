from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from currency_bot.models import SourceConfig


@dataclass(frozen=True)
class Config:
    bot_token: str
    channel_username: str
    poll_interval_seconds: int
    timezone_name: str
    db_path: Path
    sources_path: Path
    backup_dir: Path
    backup_keep_days: int
    backup_hour: int
    backup_send_to_admin: bool
    log_dir: Path
    log_retention_days: int
    allowed_chat_ids: frozenset[int]
    admin_chat_ids: frozenset[int]
    default_new_usd_buy_offset: float
    default_new_usd_sell_offset: float
    default_step_alert_pct: float
    default_daily_alert_pct: float
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    @property
    def channel_web_url(self) -> str:
        return f"https://t.me/s/{self.channel_username}"

    def post_url(self, post_id: int) -> str:
        return f"https://t.me/{self.channel_username}/{post_id}"


def _parse_chat_ids(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned:
            ids.add(int(cleaned))
    return frozenset(ids)


def load_seed_sources(sources_path: Path, fallback_channel: str = "obmen24Lviv") -> list[SourceConfig]:
    """Load initial sources from sources.json if present, otherwise return default Telegram source."""
    if sources_path.exists():
        raw = json.loads(sources_path.read_text(encoding="utf-8"))
        items = raw.get("sources", raw) if isinstance(raw, dict) else raw
        sources: list[SourceConfig] = []
        for item in items:
            sources.append(
                SourceConfig(
                    id=str(item["id"]).strip(),
                    name=str(item["name"]).strip(),
                    kind=str(item["kind"]).strip(),
                    url=str(item["url"]).strip(),
                    city=str(item.get("city", "")).strip(),
                    enabled=bool(item.get("enabled", True)),
                    config=dict(item.get("config") or {}),
                )
            )
        if sources:
            return sources

    ch = fallback_channel.lstrip("@")
    return [
        SourceConfig(
            id="obmen24_lviv" if ch.lower() == "obmen24lviv" else ch.lower(),
            name=f"@{ch}",
            kind="telegram",
            url=f"https://t.me/{ch}",
            city="Львів" if "lviv" in ch.lower() else "",
            enabled=True,
            config={"apply_new_usd_offset": True},
        )
    ]


def load_config(env_path: str | Path | None = None, *, require_token: bool = True) -> Config:
    if env_path is not None:
        load_dotenv(env_path)
    else:
        load_dotenv()

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if require_token and (not bot_token or bot_token == "your_telegram_bot_token_here"):
        raise ValueError(
            "BOT_TOKEN is not configured. Copy .env.example to .env and set your token from @BotFather."
        )

    channel_username = os.getenv("CHANNEL_USERNAME", "obmen24Lviv").strip().lstrip("@")
    poll_interval_seconds = max(30, int(os.getenv("POLL_INTERVAL_SECONDS", "60")))
    timezone_name = os.getenv("TIMEZONE", "Europe/Kyiv").strip()
    db_path = Path(os.getenv("DB_PATH", "data/rates.db"))
    sources_path = Path(os.getenv("SOURCES_PATH", "sources.json"))
    backup_dir = Path(os.getenv("BACKUP_DIR", str(db_path.parent / "backups")))
    backup_keep_days = max(1, int(os.getenv("BACKUP_KEEP_DAYS", "30")))
    backup_hour = max(0, min(23, int(os.getenv("BACKUP_HOUR", "3"))))
    backup_send_to_admin = os.getenv("BACKUP_SEND_TO_ADMIN", "true").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    log_dir = Path(os.getenv("LOG_DIR", str(db_path.parent / "logs")))
    log_retention_days = max(1, int(os.getenv("LOG_RETENTION_DAYS", "30")))
    allowed_chat_ids = _parse_chat_ids(os.getenv("ALLOWED_CHAT_IDS", ""))
    admin_chat_ids = _parse_chat_ids(os.getenv("ADMIN_CHAT_IDS", "")) or allowed_chat_ids

    return Config(
        bot_token=bot_token,
        channel_username=channel_username,
        poll_interval_seconds=poll_interval_seconds,
        timezone_name=timezone_name,
        db_path=db_path,
        sources_path=sources_path,
        backup_dir=backup_dir,
        backup_keep_days=backup_keep_days,
        backup_hour=backup_hour,
        backup_send_to_admin=backup_send_to_admin,
        log_dir=log_dir,
        log_retention_days=log_retention_days,
        allowed_chat_ids=allowed_chat_ids,
        admin_chat_ids=admin_chat_ids,
        default_new_usd_buy_offset=float(os.getenv("DEFAULT_NEW_USD_BUY_OFFSET", "0.10")),
        default_new_usd_sell_offset=float(os.getenv("DEFAULT_NEW_USD_SELL_OFFSET", "0.10")),
        default_step_alert_pct=float(os.getenv("DEFAULT_STEP_ALERT_PCT", "0.5")),
        default_daily_alert_pct=float(os.getenv("DEFAULT_DAILY_ALERT_PCT", "1.0")),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
    )
