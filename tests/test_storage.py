import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from currency_bot.models import CurrencyRate, MarketOffer, SourceUpdate
from currency_bot.storage import RateStorage


def _make_update(
    post_id: int,
    dt: datetime,
    usd_buy: float,
    usd_sell: float,
    *,
    source_id: str = "obmen24_lviv",
) -> SourceUpdate:
    return SourceUpdate(
        source_id=source_id,
        external_ref=str(post_id),
        published_at=dt,
        source_url=f"https://t.me/obmen24Lviv/{post_id}",
        rates={
            "USD": CurrencyRate("USD", usd_buy, usd_sell),
            "EUR": CurrencyRate("EUR", 48.3, 48.6),
        },
        offers=[MarketOffer(entity="Обмін24", currency="USD", buy=usd_buy, sell=usd_sell)],
    )


def test_storage_deduplication_and_in_place_edit():
    storage = RateStorage(":memory:")
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)

    p1 = _make_update(100, t0, 44.9, 45.2)
    snap1, changed1 = storage.save_update_if_changed(p1)
    assert changed1 is True
    assert snap1.rates["USD"].sell == 45.2

    # Repost with identical values should not create a duplicate snapshot
    p2 = _make_update(101, t0 + timedelta(minutes=10), 44.9, 45.2)
    snap2, changed2 = storage.save_update_if_changed(p2)
    assert changed2 is False
    assert snap2.id == snap1.id

    # In-place edit of same post_id with new rates MUST be saved
    p3 = _make_update(100, t0 + timedelta(minutes=20), 45.0, 45.4)
    snap3, changed3 = storage.save_update_if_changed(p3)
    assert changed3 is True
    assert snap3.id > snap1.id
    assert snap3.rates["USD"].sell == 45.4

    storage.close()


def test_storage_multi_source_isolation_and_stats():
    storage = RateStorage(":memory:")
    tz = ZoneInfo("Europe/Kyiv")
    t1 = datetime(2026, 12, 24, 7, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc)

    storage.save_update_if_changed(_make_update(1, t1, 44.5, 44.8, source_id="src_a"))
    storage.save_update_if_changed(_make_update(2, t2, 45.0, 45.3, source_id="src_a"))
    storage.save_update_if_changed(_make_update(3, t3, 44.8, 45.1, source_id="src_a"))
    storage.save_update_if_changed(_make_update(10, t2, 44.1, 44.9, source_id="src_b"))

    latest_map = storage.get_latest_snapshots_by_source()
    assert set(latest_map.keys()) == {"src_a", "src_b"}
    assert latest_map["src_a"].rates["USD"].sell == 45.1
    assert latest_map["src_b"].rates["USD"].sell == 44.9

    day_start = storage.get_first_snapshot_for_local_day(tz, source_id="src_a", reference_utc=t3)
    assert day_start is not None
    assert day_start.post_id == 1

    st = storage.get_currency_stats("USD", since_utc=t1 - timedelta(hours=1), source_id="src_a")
    assert st is not None
    assert st.samples == 3
    assert st.min_sell == 44.8
    assert st.max_sell == 45.3
    assert st.sell_change == 0.3

    storage.close()


def test_v1_database_auto_migration(tmp_path):
    db_file = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER NOT NULL,
            posted_at TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            cross_rates_json TEXT NOT NULL,
            usdt_tariffs_json TEXT NOT NULL,
            signature TEXT NOT NULL
        );
        CREATE TABLE snapshot_rates (
            snapshot_id INTEGER NOT NULL,
            currency TEXT NOT NULL,
            buy REAL NOT NULL,
            sell REAL NOT NULL,
            PRIMARY KEY (snapshot_id, currency)
        );
        CREATE TABLE daily_alert_state (
            chat_id INTEGER NOT NULL,
            local_date TEXT NOT NULL,
            currency TEXT NOT NULL,
            side TEXT NOT NULL,
            last_notified_pct REAL NOT NULL,
            PRIMARY KEY (chat_id, local_date, currency, side)
        );
        CREATE TABLE price_watches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            currency TEXT NOT NULL,
            side TEXT NOT NULL,
            operator TEXT NOT NULL,
            target REAL NOT NULL,
            created_at TEXT NOT NULL
        );
        INSERT INTO snapshots (post_id, posted_at, recorded_at, cross_rates_json, usdt_tariffs_json, signature)
        VALUES (72748, '2026-12-24T11:06:38+00:00', '2026-12-24T11:07:00+00:00', '{}', '[]', 'sig1');
        INSERT INTO snapshot_rates (snapshot_id, currency, buy, sell) VALUES (1, 'USD', 44.9, 45.2);
        INSERT INTO daily_alert_state (chat_id, local_date, currency, side, last_notified_pct)
        VALUES (123, '2026-12-24', 'USD', 'sell', 1.1);
        INSERT INTO price_watches (chat_id, currency, side, operator, target, created_at)
        VALUES (123, 'USD', 'sell', '<=', 45.0, '2026-12-24T11:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    storage = RateStorage(db_file)
    snap = storage.get_latest_snapshot("obmen24_lviv")
    assert snap is not None
    assert snap.post_id == 72748
    assert snap.rates["USD"].sell == 45.2
    assert storage.get_daily_alert_pct(123, "2026-12-24", "USD", "sell", source_id="obmen24_lviv") == 1.1
    watches = storage.list_watches(123)
    assert len(watches) == 1
    assert watches[0].source_id == "*"
    storage.close()
