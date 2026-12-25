from __future__ import annotations

import csv
import gzip
import io
import json
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from currency_bot.models import (
    SUPPORTED_CURRENCIES,
    CrossRate,
    CurrencyRate,
    CurrencyStats,
    MarketOffer,
    PortfolioEntry,
    PriceWatch,
    SourceConfig,
    SourceUpdate,
    StoredSnapshot,
    UsdtTariff,
    UserSettings,
)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _serialize_offers(offers: list[MarketOffer]) -> str:
    return json.dumps(
        [
            {
                "entity": o.entity,
                "currency": o.currency,
                "buy": o.buy,
                "sell": o.sell,
                "location": o.location,
                "category": o.category,
                "updated_text": o.updated_text,
            }
            for o in offers
        ],
        ensure_ascii=False,
    )


def _deserialize_offers(raw_json: str | None) -> list[MarketOffer]:
    if not raw_json:
        return []
    try:
        items = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    return [
        MarketOffer(
            entity=str(item.get("entity", "")),
            currency=str(item.get("currency", "")),
            buy=float(item["buy"]) if item.get("buy") is not None else None,
            sell=float(item["sell"]) if item.get("sell") is not None else None,
            location=str(item.get("location", "")),
            category=str(item.get("category", "")),
            updated_text=str(item.get("updated_text", "")),
        )
        for item in items
    ]


class RateStorage:
    def __init__(
        self,
        db_path: str | Path,
        *,
        default_new_usd_buy_offset: float = 0.10,
        default_new_usd_sell_offset: float = 0.10,
        default_step_alert_pct: float = 0.5,
        default_daily_alert_pct: float = 1.0,
    ) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._defaults = {
            "new_usd_buy_offset": default_new_usd_buy_offset,
            "new_usd_sell_offset": default_new_usd_sell_offset,
            "step_alert_pct": default_step_alert_pct,
            "daily_alert_pct": default_daily_alert_pct,
        }
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()
        self._migrate_schema()

    def close(self) -> None:
        self._conn.close()

    def _table_columns(self, table: str) -> set[str]:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {str(r["name"]) for r in rows}

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                url TEXT NOT NULL,
                city TEXT NOT NULL DEFAULT '',
                config_json TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1,
                last_checked_at TEXT,
                last_error TEXT,
                last_ref TEXT,
                last_published_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id TEXT NOT NULL DEFAULT 'obmen24_lviv',
                post_id INTEGER NOT NULL DEFAULT 0,
                external_ref TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                posted_at TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                cross_rates_json TEXT NOT NULL,
                usdt_tariffs_json TEXT NOT NULL,
                offers_json TEXT NOT NULL DEFAULT '[]',
                signature TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_snapshots_posted_at
                ON snapshots (posted_at);

            CREATE TABLE IF NOT EXISTS snapshot_rates (
                snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
                currency TEXT NOT NULL,
                buy REAL NOT NULL,
                sell REAL NOT NULL,
                PRIMARY KEY (snapshot_id, currency)
            );

            CREATE INDEX IF NOT EXISTS idx_snapshot_rates_currency
                ON snapshot_rates (currency, snapshot_id);

            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                chat_id INTEGER PRIMARY KEY,
                new_usd_buy_offset REAL NOT NULL,
                new_usd_sell_offset REAL NOT NULL,
                step_alert_pct REAL NOT NULL,
                daily_alert_pct REAL NOT NULL,
                alerts_enabled INTEGER NOT NULL DEFAULT 1,
                alert_currencies TEXT NOT NULL,
                digest_enabled INTEGER NOT NULL DEFAULT 0,
                digest_times TEXT NOT NULL DEFAULT '09:00,19:30',
                extremum_alerts_enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS daily_alert_state (
                chat_id INTEGER NOT NULL,
                local_date TEXT NOT NULL,
                source_id TEXT NOT NULL DEFAULT 'obmen24_lviv',
                currency TEXT NOT NULL,
                side TEXT NOT NULL,
                last_notified_pct REAL NOT NULL,
                PRIMARY KEY (chat_id, local_date, source_id, currency, side)
            );

            CREATE TABLE IF NOT EXISTS extremum_alert_state (
                chat_id INTEGER NOT NULL,
                local_date TEXT NOT NULL,
                source_id TEXT NOT NULL,
                currency TEXT NOT NULL,
                period_days INTEGER NOT NULL,
                extremum_type TEXT NOT NULL,
                PRIMARY KEY (chat_id, local_date, source_id, currency, period_days, extremum_type)
            );

            CREATE TABLE IF NOT EXISTS digest_log (
                chat_id INTEGER NOT NULL,
                local_date TEXT NOT NULL,
                slot_time TEXT NOT NULL,
                PRIMARY KEY (chat_id, local_date, slot_time)
            );

            CREATE TABLE IF NOT EXISTS portfolio_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                currency TEXT NOT NULL,
                amount REAL NOT NULL,
                entry_rate REAL NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS price_watches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                source_id TEXT NOT NULL DEFAULT '*',
                currency TEXT NOT NULL,
                side TEXT NOT NULL,
                operator TEXT NOT NULL,
                target REAL NOT NULL,
                keep_tracking INTEGER NOT NULL DEFAULT 1,
                last_notified_value REAL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def _migrate_schema(self) -> None:
        """Safely upgrade v1 single-channel databases in-place without data loss."""
        snap_cols = self._table_columns("snapshots")
        if "source_id" not in snap_cols:
            self._conn.execute(
                "ALTER TABLE snapshots ADD COLUMN source_id TEXT NOT NULL DEFAULT 'obmen24_lviv'"
            )
        if "external_ref" not in snap_cols:
            self._conn.execute(
                "ALTER TABLE snapshots ADD COLUMN external_ref TEXT NOT NULL DEFAULT ''"
            )
            self._conn.execute(
                "UPDATE snapshots SET external_ref = CAST(post_id AS TEXT) WHERE external_ref = ''"
            )
        if "source_url" not in snap_cols:
            self._conn.execute(
                "ALTER TABLE snapshots ADD COLUMN source_url TEXT NOT NULL DEFAULT ''"
            )
        if "offers_json" not in snap_cols:
            self._conn.execute(
                "ALTER TABLE snapshots ADD COLUMN offers_json TEXT NOT NULL DEFAULT '[]'"
            )

        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_snapshots_source_time ON snapshots (source_id, posted_at)"
        )

        watch_cols = self._table_columns("price_watches")
        if "source_id" not in watch_cols:
            self._conn.execute(
                "ALTER TABLE price_watches ADD COLUMN source_id TEXT NOT NULL DEFAULT '*'"
            )
        if "keep_tracking" not in watch_cols:
            self._conn.execute(
                "ALTER TABLE price_watches ADD COLUMN keep_tracking INTEGER NOT NULL DEFAULT 1"
            )
        if "last_notified_value" not in watch_cols:
            self._conn.execute(
                "ALTER TABLE price_watches ADD COLUMN last_notified_value REAL"
            )
        if "note" not in watch_cols:
            self._conn.execute(
                "ALTER TABLE price_watches ADD COLUMN note TEXT NOT NULL DEFAULT ''"
            )

        daily_cols = self._table_columns("daily_alert_state")
        if "source_id" not in daily_cols:
            self._conn.executescript(
                """
                ALTER TABLE daily_alert_state RENAME TO daily_alert_state_v1;
                CREATE TABLE daily_alert_state (
                    chat_id INTEGER NOT NULL,
                    local_date TEXT NOT NULL,
                    source_id TEXT NOT NULL DEFAULT 'obmen24_lviv',
                    currency TEXT NOT NULL,
                    side TEXT NOT NULL,
                    last_notified_pct REAL NOT NULL,
                    PRIMARY KEY (chat_id, local_date, source_id, currency, side)
                );
                INSERT INTO daily_alert_state (chat_id, local_date, source_id, currency, side, last_notified_pct)
                SELECT chat_id, local_date, 'obmen24_lviv', currency, side, last_notified_pct
                FROM daily_alert_state_v1;
                DROP TABLE daily_alert_state_v1;
                """
            )

        user_cols = self._table_columns("users")
        if "digest_enabled" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN digest_enabled INTEGER NOT NULL DEFAULT 0"
            )
        if "digest_times" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN digest_times TEXT NOT NULL DEFAULT '09:00,19:30'"
            )
        if "extremum_alerts_enabled" not in user_cols:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN extremum_alerts_enabled INTEGER NOT NULL DEFAULT 1"
            )

        self._conn.commit()

    # ── Sources ───────────────────────────────────────────────────────────────

    def _row_to_source(self, row: sqlite3.Row) -> SourceConfig:
        try:
            cfg = json.loads(row["config_json"] or "{}")
        except json.JSONDecodeError:
            cfg = {}
        return SourceConfig(
            id=row["id"],
            name=row["name"],
            kind=row["kind"],
            url=row["url"],
            city=row["city"] or "",
            enabled=bool(row["enabled"]),
            config=cfg,
            last_checked_at=_parse_iso(row["last_checked_at"]),
            last_error=row["last_error"],
            last_ref=row["last_ref"],
            last_published_at=_parse_iso(row["last_published_at"]),
        )

    def seed_sources(self, sources: list[SourceConfig]) -> None:
        """Insert any seed sources not yet present in the database."""
        now = _iso_utc(datetime.now(timezone.utc))
        for src in sources:
            existing = self._conn.execute(
                "SELECT id FROM sources WHERE id = ?", (src.id,)
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO sources (
                        id, name, kind, url, city, config_json, enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        src.id,
                        src.name,
                        src.kind,
                        src.url,
                        src.city,
                        json.dumps(src.config, ensure_ascii=False),
                        1 if src.enabled else 0,
                        now,
                    ),
                )
        self._conn.commit()

    def upsert_source(self, source: SourceConfig) -> SourceConfig:
        now = _iso_utc(datetime.now(timezone.utc))
        self._conn.execute(
            """
            INSERT INTO sources (id, name, kind, url, city, config_json, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                kind = excluded.kind,
                url = excluded.url,
                city = excluded.city,
                config_json = excluded.config_json,
                enabled = excluded.enabled
            """,
            (
                source.id,
                source.name,
                source.kind,
                source.url,
                source.city,
                json.dumps(source.config, ensure_ascii=False),
                1 if source.enabled else 0,
                now,
            ),
        )
        self._conn.commit()
        return self.get_source(source.id) or source

    def get_source(self, source_id: str) -> SourceConfig | None:
        row = self._conn.execute(
            "SELECT * FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
        return self._row_to_source(row) if row else None

    def list_sources(self, *, enabled_only: bool = False) -> list[SourceConfig]:
        if enabled_only:
            rows = self._conn.execute(
                "SELECT * FROM sources WHERE enabled = 1 ORDER BY created_at ASC, id ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM sources ORDER BY created_at ASC, id ASC"
            ).fetchall()
        return [self._row_to_source(r) for r in rows]

    def set_source_enabled(self, source_id: str, enabled: bool) -> SourceConfig | None:
        cur = self._conn.execute(
            "UPDATE sources SET enabled = ? WHERE id = ?",
            (1 if enabled else 0, source_id),
        )
        self._conn.commit()
        return self.get_source(source_id) if cur.rowcount > 0 else None

    def delete_source(self, source_id: str) -> bool:
        cur = self._conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        self._conn.commit()
        return cur.rowcount > 0

    def record_source_check(
        self,
        source_id: str,
        *,
        error: str | None = None,
        external_ref: str | None = None,
        published_at: datetime | None = None,
    ) -> None:
        now = _iso_utc(datetime.now(timezone.utc))
        existing = self._conn.execute(
            "SELECT last_ref FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
        if existing is None:
            return

        # Guard against overwriting newer Telegram numeric post_id with older one
        update_ref = False
        if external_ref is not None:
            prev_ref = existing["last_ref"] or ""
            if external_ref.isdigit() and prev_ref.isdigit():
                update_ref = int(external_ref) >= int(prev_ref)
            else:
                update_ref = True

        if update_ref:
            self._conn.execute(
                """
                UPDATE sources
                SET last_checked_at = ?, last_error = ?, last_ref = ?, last_published_at = ?
                WHERE id = ?
                """,
                (
                    now,
                    error,
                    external_ref,
                    _iso_utc(published_at) if published_at else None,
                    source_id,
                ),
            )
        else:
            self._conn.execute(
                "UPDATE sources SET last_checked_at = ?, last_error = ? WHERE id = ?",
                (now, error, source_id),
            )
        self._conn.commit()

    # ── Metadata (legacy compatibility helpers) ───────────────────────────────

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    # ── Snapshots & Rates ─────────────────────────────────────────────────────

    def _hydrate_snapshot(self, row: sqlite3.Row) -> StoredSnapshot:
        rate_rows = self._conn.execute(
            "SELECT currency, buy, sell FROM snapshot_rates WHERE snapshot_id = ?",
            (row["id"],),
        ).fetchall()
        rates = {
            r["currency"]: CurrencyRate(currency=r["currency"], buy=r["buy"], sell=r["sell"])
            for r in rate_rows
        }
        cross_raw = json.loads(row["cross_rates_json"])
        cross_rates = {
            pair: CrossRate(pair=pair, value=float(val)) for pair, val in cross_raw.items()
        }
        usdt_raw = json.loads(row["usdt_tariffs_json"])
        usdt_tariffs = [
            UsdtTariff(label=item["label"], rate_text=item["rate_text"]) for item in usdt_raw
        ]
        offers = _deserialize_offers(row["offers_json"])
        return StoredSnapshot(
            id=row["id"],
            source_id=row["source_id"],
            post_id=int(row["post_id"]),
            external_ref=row["external_ref"] or str(row["post_id"]),
            source_url=row["source_url"] or "",
            posted_at=_parse_iso(row["posted_at"]) or datetime.now(timezone.utc),
            recorded_at=_parse_iso(row["recorded_at"]) or datetime.now(timezone.utc),
            rates=rates,
            cross_rates=cross_rates,
            usdt_tariffs=usdt_tariffs,
            offers=offers,
        )

    def get_latest_snapshot(self, source_id: str | None = None) -> StoredSnapshot | None:
        if source_id is not None:
            row = self._conn.execute(
                "SELECT * FROM snapshots WHERE source_id = ? ORDER BY id DESC LIMIT 1",
                (source_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT * FROM snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._hydrate_snapshot(row) if row else None

    def get_latest_snapshots_by_source(self) -> dict[str, StoredSnapshot]:
        rows = self._conn.execute(
            """
            SELECT s.*
            FROM snapshots s
            JOIN (
                SELECT source_id, MAX(id) AS max_id
                FROM snapshots
                GROUP BY source_id
            ) latest ON s.id = latest.max_id
            """
        ).fetchall()
        return {r["source_id"]: self._hydrate_snapshot(r) for r in rows}

    def get_previous_snapshot(
        self,
        before_snapshot_id: int,
        *,
        source_id: str | None = None,
    ) -> StoredSnapshot | None:
        if source_id is not None:
            row = self._conn.execute(
                "SELECT * FROM snapshots WHERE source_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
                (source_id, before_snapshot_id),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT * FROM snapshots WHERE id < ? ORDER BY id DESC LIMIT 1",
                (before_snapshot_id,),
            ).fetchone()
        return self._hydrate_snapshot(row) if row else None

    def get_snapshot_count(self, source_id: str | None = None) -> int:
        if source_id is not None:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM snapshots WHERE source_id = ?",
                (source_id,),
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM snapshots").fetchone()
        return int(row["cnt"])

    def save_update_if_changed(
        self,
        update: SourceUpdate,
        *,
        recorded_at: datetime | None = None,
    ) -> tuple[StoredSnapshot, bool]:
        """Insert a new snapshot if parsed rates/cross-rates/tariffs changed vs latest for that source."""
        signature = json.dumps(update.content_signature(), ensure_ascii=False)
        offers_json = _serialize_offers(update.offers)

        latest_row = self._conn.execute(
            "SELECT * FROM snapshots WHERE source_id = ? ORDER BY id DESC LIMIT 1",
            (update.source_id,),
        ).fetchone()

        if latest_row is not None:
            # Skip older Telegram posts we already surpassed
            if (
                update.numeric_post_id > 0
                and int(latest_row["post_id"]) > 0
                and update.numeric_post_id < int(latest_row["post_id"])
            ):
                return self._hydrate_snapshot(latest_row), False

            if latest_row["signature"] == signature:
                # Rates unchanged, but refresh live concrete offers (exchangers/banks) in-place
                if update.offers and latest_row["offers_json"] != offers_json:
                    self._conn.execute(
                        "UPDATE snapshots SET offers_json = ? WHERE id = ?",
                        (offers_json, latest_row["id"]),
                    )
                    self._conn.commit()
                    latest_row = self._conn.execute(
                        "SELECT * FROM snapshots WHERE id = ?", (latest_row["id"],)
                    ).fetchone()
                return self._hydrate_snapshot(latest_row), False

        now = recorded_at or datetime.now(timezone.utc)
        cross_json = json.dumps(
            {pair: cr.value for pair, cr in update.cross_rates.items()},
            ensure_ascii=False,
        )
        usdt_json = json.dumps(
            [{"label": t.label, "rate_text": t.rate_text} for t in update.usdt_tariffs],
            ensure_ascii=False,
        )

        cur = self._conn.execute(
            """
            INSERT INTO snapshots (
                source_id, post_id, external_ref, source_url,
                posted_at, recorded_at, cross_rates_json, usdt_tariffs_json,
                offers_json, signature
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                update.source_id,
                update.numeric_post_id,
                update.external_ref,
                update.source_url,
                _iso_utc(update.published_at),
                _iso_utc(now),
                cross_json,
                usdt_json,
                offers_json,
                signature,
            ),
        )
        snapshot_id = int(cur.lastrowid)
        self._conn.executemany(
            "INSERT INTO snapshot_rates (snapshot_id, currency, buy, sell) VALUES (?, ?, ?, ?)",
            [(snapshot_id, code, r.buy, r.sell) for code, r in update.rates.items()],
        )
        self._conn.commit()

        row = self._conn.execute(
            "SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)
        ).fetchone()
        return self._hydrate_snapshot(row), True

    # Backward-compatible alias
    save_post_if_changed = save_update_if_changed

    def get_first_snapshot_for_local_day(
        self,
        tz: ZoneInfo,
        *,
        source_id: str | None = None,
        reference_utc: datetime | None = None,
    ) -> StoredSnapshot | None:
        """Return earliest snapshot for the source on the same local calendar day (or latest before it)."""
        ref = (reference_utc or datetime.now(timezone.utc)).astimezone(tz)
        day_start_utc = ref.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(
            timezone.utc
        )

        if source_id is not None:
            row = self._conn.execute(
                """
                SELECT * FROM snapshots
                WHERE source_id = ? AND posted_at >= ?
                ORDER BY posted_at ASC, id ASC LIMIT 1
                """,
                (source_id, _iso_utc(day_start_utc)),
            ).fetchone()
            if row is not None:
                return self._hydrate_snapshot(row)
            prev = self._conn.execute(
                """
                SELECT * FROM snapshots
                WHERE source_id = ? AND posted_at < ?
                ORDER BY posted_at DESC, id DESC LIMIT 1
                """,
                (source_id, _iso_utc(day_start_utc)),
            ).fetchone()
            return self._hydrate_snapshot(prev) if prev else None

        row = self._conn.execute(
            "SELECT * FROM snapshots WHERE posted_at >= ? ORDER BY posted_at ASC, id ASC LIMIT 1",
            (_iso_utc(day_start_utc),),
        ).fetchone()
        if row is not None:
            return self._hydrate_snapshot(row)
        prev = self._conn.execute(
            "SELECT * FROM snapshots WHERE posted_at < ? ORDER BY posted_at DESC, id DESC LIMIT 1",
            (_iso_utc(day_start_utc),),
        ).fetchone()
        return self._hydrate_snapshot(prev) if prev else None

    def get_currency_history(
        self,
        currency: str,
        *,
        source_id: str | None = None,
        since_utc: datetime | None = None,
        limit: int | None = None,
    ) -> list[tuple[datetime, float, float]]:
        """Return chronological (posted_at, buy, sell) points for a currency."""
        code = currency.upper()
        where = ["r.currency = ?"]
        params: list[object] = [code]
        if source_id is not None:
            where.append("s.source_id = ?")
            params.append(source_id)
        if since_utc is not None:
            where.append("s.posted_at >= ?")
            params.append(_iso_utc(since_utc))

        where_sql = " AND ".join(where)
        if limit is not None and since_utc is None:
            rows = self._conn.execute(
                f"""
                SELECT posted_at, buy, sell FROM (
                    SELECT s.id, s.posted_at, r.buy, r.sell
                    FROM snapshot_rates r
                    JOIN snapshots s ON s.id = r.snapshot_id
                    WHERE {where_sql}
                    ORDER BY s.posted_at DESC, s.id DESC
                    LIMIT ?
                ) sub
                ORDER BY posted_at ASC, id ASC
                """,
                (*params, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                f"""
                SELECT s.posted_at, r.buy, r.sell
                FROM snapshot_rates r
                JOIN snapshots s ON s.id = r.snapshot_id
                WHERE {where_sql}
                ORDER BY s.posted_at ASC, s.id ASC
                """,
                tuple(params),
            ).fetchall()

        return [
            (_parse_iso(r["posted_at"]) or datetime.now(timezone.utc), float(r["buy"]), float(r["sell"]))
            for r in rows
        ]

    def get_currency_stats(
        self,
        currency: str,
        *,
        since_utc: datetime | None = None,
        source_id: str | None = None,
    ) -> CurrencyStats | None:
        points = self.get_currency_history(currency, source_id=source_id, since_utc=since_utc)
        if not points:
            latest = self.get_currency_history(currency, source_id=source_id, limit=1)
            if not latest:
                return None
            points = latest

        buys = [p[1] for p in points]
        sells = [p[2] for p in points]
        return CurrencyStats(
            currency=currency.upper(),
            samples=len(points),
            current_buy=buys[-1],
            current_sell=sells[-1],
            first_buy=buys[0],
            first_sell=sells[0],
            min_buy=min(buys),
            max_buy=max(buys),
            avg_buy=sum(buys) / len(buys),
            min_sell=min(sells),
            max_sell=max(sells),
            avg_sell=sum(sells) / len(sells),
        )

    def get_all_stats(
        self,
        *,
        since_utc: datetime | None = None,
        source_id: str | None = None,
    ) -> dict[str, CurrencyStats]:
        stats: dict[str, CurrencyStats] = {}
        for code in SUPPORTED_CURRENCIES:
            item = self.get_currency_stats(code, since_utc=since_utc, source_id=source_id)
            if item is not None:
                stats[code] = item
        return stats

    # ── Users & Settings ──────────────────────────────────────────────────────

    def _row_to_user(self, row: sqlite3.Row) -> UserSettings:
        currencies = tuple(c for c in row["alert_currencies"].split(",") if c)
        digest_times = tuple(t.strip() for t in (row["digest_times"] or "").split(",") if t.strip())
        return UserSettings(
            chat_id=int(row["chat_id"]),
            new_usd_buy_offset=float(row["new_usd_buy_offset"]),
            new_usd_sell_offset=float(row["new_usd_sell_offset"]),
            step_alert_pct=float(row["step_alert_pct"]),
            daily_alert_pct=float(row["daily_alert_pct"]),
            alerts_enabled=bool(row["alerts_enabled"]),
            alert_currencies=currencies or SUPPORTED_CURRENCIES,
            digest_enabled=bool(row["digest_enabled"]),
            digest_times=digest_times or ("09:00", "19:30"),
            extremum_alerts_enabled=bool(row["extremum_alerts_enabled"]),
        )

    def ensure_user(self, chat_id: int) -> UserSettings:
        row = self._conn.execute(
            "SELECT * FROM users WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        if row is not None:
            return self._row_to_user(row)

        now = _iso_utc(datetime.now(timezone.utc))
        self._conn.execute(
            """
            INSERT INTO users (
                chat_id, new_usd_buy_offset, new_usd_sell_offset,
                step_alert_pct, daily_alert_pct, alerts_enabled,
                alert_currencies, created_at
            ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                chat_id,
                self._defaults["new_usd_buy_offset"],
                self._defaults["new_usd_sell_offset"],
                self._defaults["step_alert_pct"],
                self._defaults["daily_alert_pct"],
                ",".join(SUPPORTED_CURRENCIES),
                now,
            ),
        )
        self._conn.commit()
        return self.ensure_user(chat_id)

    def list_users(self) -> list[UserSettings]:
        rows = self._conn.execute("SELECT * FROM users").fetchall()
        return [self._row_to_user(r) for r in rows]

    def update_user_offsets(
        self, chat_id: int, buy_offset: float, sell_offset: float
    ) -> UserSettings:
        self.ensure_user(chat_id)
        self._conn.execute(
            "UPDATE users SET new_usd_buy_offset = ?, new_usd_sell_offset = ? WHERE chat_id = ?",
            (buy_offset, sell_offset, chat_id),
        )
        self._conn.commit()
        return self.ensure_user(chat_id)

    def update_user_thresholds(
        self, chat_id: int, step_pct: float, daily_pct: float
    ) -> UserSettings:
        self.ensure_user(chat_id)
        self._conn.execute(
            "UPDATE users SET step_alert_pct = ?, daily_alert_pct = ? WHERE chat_id = ?",
            (step_pct, daily_pct, chat_id),
        )
        self._conn.commit()
        return self.ensure_user(chat_id)

    def update_user_alerts_enabled(self, chat_id: int, enabled: bool) -> UserSettings:
        self.ensure_user(chat_id)
        self._conn.execute(
            "UPDATE users SET alerts_enabled = ? WHERE chat_id = ?",
            (1 if enabled else 0, chat_id),
        )
        self._conn.commit()
        return self.ensure_user(chat_id)

    def update_user_currencies(self, chat_id: int, currencies: list[str]) -> UserSettings:
        self.ensure_user(chat_id)
        valid = [c.upper() for c in currencies if c.upper() in SUPPORTED_CURRENCIES]
        if not valid:
            valid = list(SUPPORTED_CURRENCIES)
        self._conn.execute(
            "UPDATE users SET alert_currencies = ? WHERE chat_id = ?",
            (",".join(dict.fromkeys(valid)), chat_id),
        )
        self._conn.commit()
        return self.ensure_user(chat_id)

    def update_user_digest(
        self,
        chat_id: int,
        *,
        enabled: bool | None = None,
        times: list[str] | None = None,
    ) -> UserSettings:
        self.ensure_user(chat_id)
        if enabled is not None:
            self._conn.execute(
                "UPDATE users SET digest_enabled = ? WHERE chat_id = ?",
                (1 if enabled else 0, chat_id),
            )
        if times is not None and times:
            self._conn.execute(
                "UPDATE users SET digest_times = ? WHERE chat_id = ?",
                (",".join(times), chat_id),
            )
        self._conn.commit()
        return self.ensure_user(chat_id)

    def update_user_extremum_alerts(self, chat_id: int, enabled: bool) -> UserSettings:
        self.ensure_user(chat_id)
        self._conn.execute(
            "UPDATE users SET extremum_alerts_enabled = ? WHERE chat_id = ?",
            (1 if enabled else 0, chat_id),
        )
        self._conn.commit()
        return self.ensure_user(chat_id)

    # ── Extremum Bounds & Dedup ───────────────────────────────────────────────

    def get_period_bounds(
        self,
        currency: str,
        *,
        source_id: str,
        since_utc: datetime,
        exclude_snapshot_id: int,
    ) -> tuple[float, float, float, float, int, datetime] | None:
        """Return (min_buy, max_buy, min_sell, max_sell, count, oldest_posted_at) before current."""
        row = self._conn.execute(
            """
            SELECT
                MIN(r.buy) AS min_buy,
                MAX(r.buy) AS max_buy,
                MIN(r.sell) AS min_sell,
                MAX(r.sell) AS max_sell,
                COUNT(*) AS cnt,
                MIN(s.posted_at) AS oldest
            FROM snapshot_rates r
            JOIN snapshots s ON s.id = r.snapshot_id
            WHERE r.currency = ? AND s.source_id = ? AND s.posted_at >= ? AND s.id < ?
            """,
            (currency.upper(), source_id, _iso_utc(since_utc), exclude_snapshot_id),
        ).fetchone()
        if row is None or not row["cnt"] or row["oldest"] is None:
            return None
        return (
            float(row["min_buy"]),
            float(row["max_buy"]),
            float(row["min_sell"]),
            float(row["max_sell"]),
            int(row["cnt"]),
            _parse_iso(row["oldest"]) or datetime.now(timezone.utc),
        )

    def has_extremum_alert(
        self,
        chat_id: int,
        local_date: str,
        source_id: str,
        currency: str,
        period_days: int,
        extremum_type: str,
    ) -> bool:
        row = self._conn.execute(
            """
            SELECT 1 FROM extremum_alert_state
            WHERE chat_id = ? AND local_date = ? AND source_id = ?
              AND currency = ? AND period_days = ? AND extremum_type = ?
            """,
            (chat_id, local_date, source_id, currency, period_days, extremum_type),
        ).fetchone()
        return row is not None

    def mark_extremum_alert(
        self,
        chat_id: int,
        local_date: str,
        source_id: str,
        currency: str,
        period_days: int,
        extremum_type: str,
    ) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO extremum_alert_state (
                chat_id, local_date, source_id, currency, period_days, extremum_type
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (chat_id, local_date, source_id, currency, period_days, extremum_type),
        )
        self._conn.commit()

    # ── Digest Log ────────────────────────────────────────────────────────────

    def has_digest_sent(self, chat_id: int, local_date: str, slot_time: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM digest_log WHERE chat_id = ? AND local_date = ? AND slot_time = ?",
            (chat_id, local_date, slot_time),
        ).fetchone()
        return row is not None

    def mark_digest_sent(self, chat_id: int, local_date: str, slot_time: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO digest_log (chat_id, local_date, slot_time) VALUES (?, ?, ?)",
            (chat_id, local_date, slot_time),
        )
        self._conn.commit()

    # ── Portfolio / Entry Tracker ─────────────────────────────────────────────

    def add_portfolio_entry(
        self,
        chat_id: int,
        currency: str,
        amount: float,
        entry_rate: float,
        *,
        note: str = "",
    ) -> PortfolioEntry:
        now = datetime.now(timezone.utc)
        cur = self._conn.execute(
            """
            INSERT INTO portfolio_entries (chat_id, currency, amount, entry_rate, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (chat_id, currency.upper(), amount, entry_rate, note.strip(), _iso_utc(now)),
        )
        self._conn.commit()
        return PortfolioEntry(
            id=int(cur.lastrowid),
            chat_id=chat_id,
            currency=currency.upper(),
            amount=amount,
            entry_rate=entry_rate,
            note=note.strip(),
            created_at=now,
        )

    def list_portfolio_entries(self, chat_id: int) -> list[PortfolioEntry]:
        rows = self._conn.execute(
            "SELECT * FROM portfolio_entries WHERE chat_id = ? ORDER BY id ASC",
            (chat_id,),
        ).fetchall()
        return [
            PortfolioEntry(
                id=int(r["id"]),
                chat_id=int(r["chat_id"]),
                currency=r["currency"],
                amount=float(r["amount"]),
                entry_rate=float(r["entry_rate"]),
                note=r["note"] or "",
                created_at=_parse_iso(r["created_at"]) or datetime.now(timezone.utc),
            )
            for r in rows
        ]

    def remove_portfolio_entry(self, chat_id: int, entry_id: int) -> bool:
        cur = self._conn.execute(
            "DELETE FROM portfolio_entries WHERE id = ? AND chat_id = ?",
            (entry_id, chat_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    # ── Online Backup & CSV Export ────────────────────────────────────────────

    def create_backup(
        self,
        backup_dir: Path,
        *,
        keep_last: int = 30,
        tag: str | None = None,
    ) -> tuple[Path, int]:
        """Create a WAL-safe gzipped SQLite backup (.db.gz) and prune old archives.

        Returns (archive_path, raw_sqlite_size_bytes).
        """
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = tag or datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
        dest = backup_dir / f"rates-{stamp}.db.gz"

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = Path(tmpdir) / "backup.db"
            dst_conn = sqlite3.connect(str(tmp_db))
            try:
                self._conn.backup(dst_conn)
            finally:
                dst_conn.close()
            raw_bytes = tmp_db.read_bytes()

        gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
        dest.write_bytes(gz_bytes)

        existing = sorted(
            backup_dir.glob("rates-*.db.gz"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old_file in existing[keep_last:]:
            try:
                old_file.unlink()
            except OSError:
                pass
        return dest, len(raw_bytes)

    def export_history_csv(
        self,
        *,
        source_id: str | None = None,
        currency: str | None = None,
        tz: ZoneInfo | None = None,
    ) -> bytes:
        """Export historical rates to UTF-8 BOM CSV bytes (Excel-friendly)."""
        where: list[str] = []
        params: list[object] = []
        if source_id:
            where.append("s.source_id = ?")
            params.append(source_id)
        if currency:
            where.append("r.currency = ?")
            params.append(currency.upper())
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""

        rows = self._conn.execute(
            f"""
            SELECT s.id, s.source_id, s.posted_at, s.recorded_at, s.source_url,
                   r.currency, r.buy, r.sell
            FROM snapshot_rates r
            JOIN snapshots s ON s.id = r.snapshot_id
            {where_sql}
            ORDER BY s.posted_at ASC, s.id ASC, r.currency ASC
            """,
            tuple(params),
        ).fetchall()

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "snapshot_id",
                "source_id",
                "posted_at_local",
                "posted_at_utc",
                "currency",
                "buy",
                "sell",
                "spread",
                "source_url",
            ]
        )
        for row in rows:
            dt_utc = _parse_iso(row["posted_at"]) or datetime.now(timezone.utc)
            dt_local = dt_utc.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S") if tz else row["posted_at"]
            buy = float(row["buy"])
            sell = float(row["sell"])
            writer.writerow(
                [
                    row["id"],
                    row["source_id"],
                    dt_local,
                    row["posted_at"],
                    row["currency"],
                    f"{buy:.4f}",
                    f"{sell:.4f}",
                    f"{sell - buy:.4f}",
                    row["source_url"],
                ]
            )
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    # ── Daily Alert Deduplication ─────────────────────────────────────────────

    def get_daily_alert_pct(
        self,
        chat_id: int,
        local_date: str,
        currency: str,
        side: str,
        *,
        source_id: str = "obmen24_lviv",
    ) -> float | None:
        row = self._conn.execute(
            """
            SELECT last_notified_pct FROM daily_alert_state
            WHERE chat_id = ? AND local_date = ? AND source_id = ? AND currency = ? AND side = ?
            """,
            (chat_id, local_date, source_id, currency, side),
        ).fetchone()
        return float(row["last_notified_pct"]) if row else None

    def set_daily_alert_pct(
        self,
        chat_id: int,
        local_date: str,
        currency: str,
        side: str,
        pct: float,
        *,
        source_id: str = "obmen24_lviv",
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO daily_alert_state (
                chat_id, local_date, source_id, currency, side, last_notified_pct
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, local_date, source_id, currency, side)
            DO UPDATE SET last_notified_pct = excluded.last_notified_pct
            """,
            (chat_id, local_date, source_id, currency, side, pct),
        )
        self._conn.commit()

    # ── Price Watches ─────────────────────────────────────────────────────────

    def add_watch(
        self,
        chat_id: int,
        currency: str,
        side: str,
        operator: str,
        target: float,
        *,
        source_id: str = "*",
        keep_tracking: bool = True,
        note: str = "",
    ) -> PriceWatch:
        now = datetime.now(timezone.utc)
        cur = self._conn.execute(
            """
            INSERT INTO price_watches (
                chat_id, source_id, currency, side, operator, target,
                keep_tracking, last_notified_value, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                chat_id,
                source_id,
                currency.upper(),
                side.lower(),
                operator,
                target,
                1 if keep_tracking else 0,
                note.strip(),
                _iso_utc(now),
            ),
        )
        self._conn.commit()
        return PriceWatch(
            id=int(cur.lastrowid),
            chat_id=chat_id,
            source_id=source_id,
            currency=currency.upper(),
            side=side.lower(),
            operator=operator,
            target=target,
            keep_tracking=keep_tracking,
            last_notified_value=None,
            note=note.strip(),
            created_at=now,
        )

    def list_watches(self, chat_id: int) -> list[PriceWatch]:
        rows = self._conn.execute(
            "SELECT * FROM price_watches WHERE chat_id = ? ORDER BY id ASC",
            (chat_id,),
        ).fetchall()
        return [
            PriceWatch(
                id=int(r["id"]),
                chat_id=int(r["chat_id"]),
                source_id=r["source_id"] or "*",
                currency=r["currency"],
                side=r["side"],
                operator=r["operator"],
                target=float(r["target"]),
                keep_tracking=bool(r["keep_tracking"]),
                last_notified_value=(
                    float(r["last_notified_value"])
                    if r["last_notified_value"] is not None
                    else None
                ),
                note=r["note"] or "",
                created_at=_parse_iso(r["created_at"]) or datetime.now(timezone.utc),
            )
            for r in rows
        ]

    def update_watch_notified(self, watch_id: int, value: float | None) -> None:
        self._conn.execute(
            "UPDATE price_watches SET last_notified_value = ? WHERE id = ?",
            (value, watch_id),
        )
        self._conn.commit()

    def remove_watch(self, chat_id: int, watch_id: int) -> bool:
        cur = self._conn.execute(
            "DELETE FROM price_watches WHERE id = ? AND chat_id = ?",
            (watch_id, chat_id),
        )
        self._conn.commit()
        return cur.rowcount > 0
