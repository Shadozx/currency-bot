from __future__ import annotations

import re
from abc import ABC, abstractmethod
from urllib.parse import urlparse

from currency_bot.models import SUPPORTED_CURRENCIES, SourceConfig, SourceUpdate

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8",
}

_CITY_NAMES_UA: dict[str, str] = {
    "lvov": "Львів",
    "lviv": "Львів",
    "kyiv": "Київ",
    "kiev": "Київ",
    "odessa": "Одеса",
    "odesa": "Одеса",
    "kharkov": "Харків",
    "kharkiv": "Харків",
    "dnepropetrovsk": "Дніпро",
    "dnipro": "Дніпро",
    "zaporozhye": "Запоріжжя",
    "vinnitsa": "Вінниця",
    "ternopil": "Тернопіль",
    "ivano-frankivsk": "Івано-Франківськ",
    "chernovtsy": "Чернівці",
    "uzhgorod": "Ужгород",
    "lutsk": "Луцьк",
    "rovno": "Рівне",
}


class RateProvider(ABC):
    def __init__(self, source: SourceConfig, timeout: float = 20.0) -> None:
        self.source = source
        self.timeout = timeout

    @abstractmethod
    async def fetch(self) -> list[SourceUpdate]:
        """Fetch latest rate update(s) from this source in chronological order."""


def slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug[:max_len] or "source"


def parse_number(raw: str) -> float | None:
    if not raw:
        return None
    cleaned = raw.replace("\xa0", " ").replace(" ", "").replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", cleaned)
    if not match:
        return None
    try:
        val = float(match.group(0))
        return val if val > 0 else None
    except ValueError:
        return None


def extract_telegram_username(raw: str) -> str | None:
    text = raw.strip()
    if text.startswith("@") and len(text) > 1:
        handle = text[1:].split("/")[0].strip()
        return handle if re.fullmatch(r"[A-Za-z0-9_]{3,}", handle) else None

    if "t.me/" in text.lower() or "telegram.me/" in text.lower():
        if not text.startswith(("http://", "https://")):
            text = "https://" + text
        parsed = urlparse(text)
        parts = [p for p in parsed.path.split("/") if p]
        if not parts:
            return None
        if parts[0].lower() == "s" and len(parts) >= 2:
            return parts[1]
        return parts[0]
    return None


def detect_source_from_input(
    raw_url_or_handle: str,
    *,
    custom_name: str | None = None,
) -> SourceConfig:
    """Auto-detect source kind, normalized URL, slug ID, city, and display name from user input."""
    raw = raw_url_or_handle.strip()

    # 1. Telegram channel (@handle or https://t.me/handle)
    tg_user = extract_telegram_username(raw)
    if tg_user:
        sid = slugify(tg_user)
        city = "Львів" if "lviv" in tg_user.lower() else ""
        name = custom_name.strip() if custom_name else f"@{tg_user}"
        return SourceConfig(
            id=sid,
            name=name,
            kind="telegram",
            url=f"https://t.me/{tg_user}",
            city=city,
            enabled=True,
            config={"apply_new_usd_offset": True},
        )

    url = raw if raw.startswith(("http://", "https://")) else "https://" + raw
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    path_parts = [p.lower() for p in parsed.path.split("/") if p]

    # 2. Minfin pages
    if host.endswith("minfin.com.ua"):
        # Auction: /ua/currency/auction/<ccy>/<buy|sell>/<city>/
        if "auction" in path_parts:
            idx = path_parts.index("auction")
            after = path_parts[idx + 1 :]
            ccy = next((p.upper() for p in after if p.upper() in SUPPORTED_CURRENCIES), "USD")
            city_slug = next(
                (p for p in after if p not in ("buy", "sell", ccy.lower()) and not p.isdigit()),
                "ukraine",
            )
            city_ua = _CITY_NAMES_UA.get(city_slug, city_slug.capitalize())
            sid = slugify(f"minfin_auction_{city_slug}_{ccy}")
            name = (
                custom_name.strip()
                if custom_name
                else f"Мінфін Аукціон — {city_ua} ({ccy})"
            )
            return SourceConfig(
                id=sid,
                name=name,
                kind="minfin_auction",
                url=url,
                city=city_ua,
                enabled=True,
                config={},
            )

        # Currency summary / banks: /ua/currency/usd/ or /ua/currency/
        if "currency" in path_parts:
            idx = path_parts.index("currency")
            after = path_parts[idx + 1 :]
            ccy = next((p.upper() for p in after if p.upper() in SUPPORTED_CURRENCIES), "")
            sid = slugify(f"minfin_{ccy}" if ccy else "minfin_all")
            default_name = (
                f"Мінфін — Банки / НБУ ({ccy})" if ccy else "Мінфін — Усі валюти"
            )
            return SourceConfig(
                id=sid,
                name=custom_name.strip() if custom_name else default_name,
                kind="minfin_currency",
                url=url,
                city="Україна",
                enabled=True,
                config={},
            )

    # 3. Any generic website
    path_tail = "_".join(path_parts[:2])
    sid = slugify(f"{host.split('.')[0]}_{path_tail}" if path_tail else host.split(".")[0])
    name = custom_name.strip() if custom_name else host
    return SourceConfig(
        id=sid,
        name=name,
        kind="website",
        url=url,
        city="",
        enabled=True,
        config={},
    )
