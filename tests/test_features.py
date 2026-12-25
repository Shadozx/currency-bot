import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from currency_bot.alerts import evaluate_alerts_for_user
from currency_bot.analytics import MarketAnalysis, NbuSnapshot, NewsHeadline, format_market_analysis
from currency_bot.calculator import format_calc_result, parse_calc_query
from currency_bot.formatting import format_portfolio
from currency_bot.models import CurrencyRate, SourceConfig, SourceUpdate
from currency_bot.storage import RateStorage


def _snap_upd(post_id: int, dt: datetime, eur_buy: float, eur_sell: float) -> SourceUpdate:
    return SourceUpdate(
        source_id="obmen24_lviv",
        external_ref=str(post_id),
        published_at=dt,
        source_url=f"https://t.me/obmen24Lviv/{post_id}",
        rates={
            "USD": CurrencyRate("USD", 44.9, 45.2),
            "EUR": CurrencyRate("EUR", eur_buy, eur_sell),
        },
    )


def test_calculator_parsing_and_goal_comparison():
    q1 = parse_calc_query("1000 eur")
    assert q1 is not None and q1.amount == 1000.0 and q1.currency == "EUR"

    q2 = parse_calc_query("$500")
    assert q2 is not None and q2.amount == 500.0 and q2.currency == "USD"

    q3 = parse_calc_query("50 000 грн")
    assert q3 is not None and q3.amount == 50000.0 and q3.currency == "UAH"

    assert parse_calc_query("привіт як справи") is None

    storage = RateStorage(":memory:")
    user = storage.ensure_user(1)
    storage.add_watch(1, "EUR", "buy", ">=", 50.0, keep_tracking=True)
    snap, _ = storage.save_update_if_changed(
        _snap_upd(1, datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc), 48.4, 48.7)
    )
    src = SourceConfig(
        id="obmen24_lviv", name="Обмін24", kind="telegram", url="https://t.me/obmen24Lviv"
    )
    text = format_calc_result(
        q1, source=src, snapshot=snap, user=user, watches=storage.list_watches(1)
    )
    assert "48 400.00 грн" in text
    assert "50 000.00 грн" in text
    assert "+1 600.00 грн" in text
    storage.close()


def test_portfolio_pnl_calculation():
    storage = RateStorage(":memory:")
    user = storage.ensure_user(1)
    storage.add_portfolio_entry(1, "EUR", 1000.0, 47.50, note="відпустка")
    snap, _ = storage.save_update_if_changed(
        _snap_upd(1, datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc), 48.50, 48.80)
    )
    src = SourceConfig(
        id="obmen24_lviv", name="Обмін24", kind="telegram", url="https://t.me/obmen24Lviv"
    )
    text = format_portfolio(
        storage.list_portfolio_entries(1), source=src, snapshot=snap, user=user
    )
    assert "48 500 грн" in text
    assert "+1 000 грн" in text
    storage.close()


def test_extremum_7d_alerts_and_daily_dedup():
    storage = RateStorage(":memory:")
    tz = ZoneInfo("Europe/Kyiv")
    user = storage.ensure_user(42)
    # Use high step/daily thresholds so only extremum fires
    user = storage.update_user_thresholds(42, 10.0, 20.0)

    base = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    # 4 historical snapshots spanning 4 days (> 48h minimum span)
    for i, (b, s) in enumerate([(48.1, 48.5), (48.2, 48.6), (48.3, 48.6), (48.2, 48.5)]):
        storage.save_update_if_changed(_snap_upd(i + 1, base + timedelta(days=i), b, s))

    # New 7-day HIGH on buy (48.50 > 48.30)
    s_high, _ = storage.save_update_if_changed(
        _snap_upd(10, base + timedelta(days=4), 48.50, 48.70)
    )
    prev = storage.get_previous_snapshot(s_high.id, source_id="obmen24_lviv")
    events = evaluate_alerts_for_user(
        storage, user, current=s_high, previous=prev, day_start=s_high, tz=tz
    )
    ext = [e for e in events if e.kind == "extremum"]
    assert len(ext) == 1
    assert ext[0].extremum_period_days == 7
    assert ext[0].extremum_type == "max"
    assert ext[0].currency == "EUR"

    # Second higher buy on the SAME day should be deduplicated
    s_high2, _ = storage.save_update_if_changed(
        _snap_upd(11, base + timedelta(days=4, hours=2), 48.60, 48.80)
    )
    events2 = evaluate_alerts_for_user(
        storage, user, current=s_high2, previous=s_high, day_start=s_high, tz=tz
    )
    assert [e for e in events2 if e.kind == "extremum"] == []
    storage.close()


def test_online_backup_pruning_and_csv_export(tmp_path):
    import gzip

    db_path = tmp_path / "rates.db"
    bkp_dir = tmp_path / "backups"
    storage = RateStorage(db_path)
    storage.save_update_if_changed(
        _snap_upd(1, datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc), 48.4, 48.7)
    )

    p1, _ = storage.create_backup(bkp_dir, keep_last=2, tag="2026-12-23_0300")
    p2, _ = storage.create_backup(bkp_dir, keep_last=2, tag="2026-12-24_0300")
    p3, raw_size = storage.create_backup(bkp_dir, keep_last=2, tag="2026-12-25_0300")
    assert len(list(bkp_dir.glob("rates-*.db.gz"))) == 2
    assert p3.exists() and p3.name.endswith(".db.gz")
    assert raw_size > p3.stat().st_size

    # Decompress archive and verify it is a valid standalone SQLite DB with our rows
    restored = tmp_path / "restored.db"
    restored.write_bytes(gzip.decompress(p3.read_bytes()))
    conn = sqlite3.connect(str(restored))
    cnt = conn.execute("SELECT COUNT(*) FROM snapshot_rates").fetchone()[0]
    conn.close()
    assert cnt == 2

    # Verify UTF-8 BOM CSV export
    csv_bytes = storage.export_history_csv(currency="EUR", tz=ZoneInfo("Europe/Kyiv"))
    text = csv_bytes.decode("utf-8-sig")
    assert "snapshot_id,source_id" in text
    assert "EUR,48.4000,48.7000" in text
    storage.close()


def test_market_analysis_formatter():
    analysis = MarketAnalysis(
        currency="EUR",
        source_name="Обмін24 Львів",
        cash_buy=48.4,
        cash_sell=48.7,
        nbu=NbuSnapshot(currency="EUR", current=48.05, week_ago=48.30, month_ago=47.70, eur_usd_nbu=1.072),
        stats_7d=None,
        stats_30d=None,
        eur_usd_cash=1.073,
        headlines=[NewsHeadline(title="НБУ оновив офіційний курс", link="https://example.com", source="ЕП")],
    )
    rendered = format_market_analysis(analysis)
    assert "EUR / UAH" in rendered
    assert "48.0500" in rendered
    assert "EUR/USD" in rendered
    assert "НБУ оновив офіційний курс" in rendered


def test_long_horizon_periods_and_all_time_stats():
    from currency_bot.handlers import parse_period

    assert parse_period("6m") == ("6m", timedelta(days=180), "пів року")
    assert parse_period("1y") == ("1y", timedelta(days=365), "1 рік")
    assert parse_period("2y") == ("2y", timedelta(days=730), "2 роки")
    assert parse_period("3y") == ("3y", timedelta(days=1095), "3 роки")
    assert parse_period("5y") == ("5y", timedelta(days=1825), "5 років")
    assert parse_period("18m") == ("18m", timedelta(days=540), "18 міс.")
    assert parse_period("all") == ("all", None, "весь час")

    storage = RateStorage(":memory:")
    t0 = datetime(2024, 1, 10, 10, 0, tzinfo=timezone.utc)
    storage.save_update_if_changed(_snap_upd(1, t0, 41.0, 41.5))
    storage.save_update_if_changed(_snap_upd(2, t0 + timedelta(days=700), 48.4, 48.7))

    st_all = storage.get_currency_stats("EUR", since_utc=None, source_id="obmen24_lviv")
    assert st_all is not None
    assert st_all.samples == 2
    assert st_all.min_buy == 41.0
    assert st_all.max_sell == 48.7
    storage.close()


def test_admin_chat_ids_fallback_to_allowed(monkeypatch, tmp_path):
    from currency_bot.config import load_config

    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("ALLOWED_CHAT_IDS", "111,222")
    monkeypatch.delenv("ADMIN_CHAT_IDS", raising=False)
    cfg = load_config(env_path=env_file, require_token=False)
    assert cfg.admin_chat_ids == frozenset({111, 222})

    monkeypatch.setenv("ADMIN_CHAT_IDS", "111")
    cfg2 = load_config(env_path=env_file, require_token=False)
    assert cfg2.admin_chat_ids == frozenset({111})
