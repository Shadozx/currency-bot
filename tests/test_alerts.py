from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from currency_bot.alerts import evaluate_alerts_for_user
from currency_bot.models import CurrencyRate, SourceConfig, SourceUpdate
from currency_bot.storage import RateStorage


def _upd(
    post_id: int,
    dt: datetime,
    usd_buy: float,
    usd_sell: float,
    *,
    eur_buy: float = 48.3,
    eur_sell: float = 48.6,
    source_id: str = "obmen24_lviv",
) -> SourceUpdate:
    return SourceUpdate(
        source_id=source_id,
        external_ref=str(post_id),
        published_at=dt,
        source_url=f"https://t.me/obmen24Lviv/{post_id}",
        rates={
            "USD": CurrencyRate("USD", usd_buy, usd_sell),
            "EUR": CurrencyRate("EUR", eur_buy, eur_sell),
        },
    )


def test_step_and_daily_alerts_with_dedup():
    storage = RateStorage(":memory:")
    tz = ZoneInfo("Europe/Kyiv")
    user = storage.ensure_user(12345)  # defaults: step=0.5%, daily=1.0%

    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    s1, _ = storage.save_update_if_changed(_upd(1, t0, 44.0, 44.2))

    # Small move (+0.23%): should NOT alert
    s2, _ = storage.save_update_if_changed(_upd(2, t0 + timedelta(hours=1), 44.1, 44.3))
    events = evaluate_alerts_for_user(storage, user, current=s2, previous=s1, day_start=s1, tz=tz)
    assert events == []

    # Sharp step move (+0.9% vs s2, +1.13% vs s1): triggers both step and daily
    s3, _ = storage.save_update_if_changed(_upd(3, t0 + timedelta(hours=2), 44.5, 44.7))
    events = evaluate_alerts_for_user(storage, user, current=s3, previous=s2, day_start=s1, tz=tz)
    kinds = {e.kind for e in events}
    assert kinds == {"step", "daily"}

    # Tiny additional drift (+0.11% vs s3, +1.24% vs s1): should NOT re-spam daily alert
    s4, _ = storage.save_update_if_changed(_upd(4, t0 + timedelta(hours=3), 44.55, 44.75))
    events = evaluate_alerts_for_user(storage, user, current=s4, previous=s3, day_start=s1, tz=tz)
    assert events == []

    storage.close()


def test_usd_new_price_watch_triggers_and_removes():
    storage = RateStorage(":memory:")
    tz = ZoneInfo("Europe/Kyiv")
    user = storage.ensure_user(999)
    storage.add_watch(999, "USD_NEW", "sell", "<=", 45.10, keep_tracking=False)

    src_tg = SourceConfig(
        id="obmen24_lviv",
        name="Обмін24",
        kind="telegram",
        url="https://t.me/obmen24Lviv",
    )
    t0 = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    s1, _ = storage.save_update_if_changed(_upd(1, t0, 44.9, 45.2))  # USD_NEW sell = 45.30
    assert (
        evaluate_alerts_for_user(
            storage, user, current=s1, previous=None, day_start=s1, tz=tz, source=src_tg
        )
        == []
    )

    s2, _ = storage.save_update_if_changed(_upd(2, t0 + timedelta(hours=1), 44.7, 45.0))  # 45.10
    events = evaluate_alerts_for_user(
        storage, user, current=s2, previous=s1, day_start=s1, tz=tz, source=src_tg
    )
    assert len(events) == 1
    assert events[0].kind == "watch"
    assert events[0].currency == "USD_NEW"
    assert events[0].new_value == 45.10
    assert storage.list_watches(999) == []

    storage.close()


def test_smart_goal_keep_tracking_better_rates_and_reset():
    storage = RateStorage(":memory:")
    tz = ZoneInfo("Europe/Kyiv")
    user = storage.ensure_user(777)
    # Disable percentage alerts to isolate goal behavior
    storage.update_user_alerts_enabled(777, False)
    user = storage.ensure_user(777)

    # Goal: exchange EUR for UAH at >= 50.00 (exchanger buy >= 50.00)
    storage.add_watch(777, "EUR", "buy", ">=", 50.00, keep_tracking=True, note="на авто")

    t0 = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)

    # 48.40 -> below target, no alert
    s1, _ = storage.save_update_if_changed(_upd(1, t0, 44.9, 45.2, eur_buy=48.40, eur_sell=48.70))
    assert evaluate_alerts_for_user(storage, user, current=s1, previous=None, day_start=s1, tz=tz) == []

    # 50.00 -> target reached! Alert fires, goal remains active
    s2, _ = storage.save_update_if_changed(_upd(2, t0 + timedelta(hours=1), 44.9, 45.2, eur_buy=50.00, eur_sell=50.30))
    ev2 = evaluate_alerts_for_user(storage, user, current=s2, previous=s1, day_start=s1, tz=tz)
    assert len(ev2) == 1
    assert ev2[0].is_better_follow_up is False
    assert ev2[0].watch_keep_tracking is True
    assert len(storage.list_watches(777)) == 1

    # 50.02 -> tiny move (< 0.05), no spam
    s3, _ = storage.save_update_if_changed(_upd(3, t0 + timedelta(hours=2), 44.9, 45.2, eur_buy=50.02, eur_sell=50.32))
    assert evaluate_alerts_for_user(storage, user, current=s3, previous=s2, day_start=s1, tz=tz) == []

    # 50.15 -> even better rate! Follow-up alert fires
    s4, _ = storage.save_update_if_changed(_upd(4, t0 + timedelta(hours=3), 44.9, 45.2, eur_buy=50.15, eur_sell=50.45))
    ev4 = evaluate_alerts_for_user(storage, user, current=s4, previous=s3, day_start=s1, tz=tz)
    assert len(ev4) == 1
    assert ev4[0].is_better_follow_up is True
    assert ev4[0].old_value == 50.00
    assert ev4[0].new_value == 50.15

    # 49.80 -> drops below 50, resets notification state silently
    s5, _ = storage.save_update_if_changed(_upd(5, t0 + timedelta(hours=4), 44.9, 45.2, eur_buy=49.80, eur_sell=50.10))
    assert evaluate_alerts_for_user(storage, user, current=s5, previous=s4, day_start=s1, tz=tz) == []

    # 50.05 -> re-crosses 50.00+, alerts again!
    s6, _ = storage.save_update_if_changed(_upd(6, t0 + timedelta(hours=5), 44.9, 45.2, eur_buy=50.05, eur_sell=50.35))
    ev6 = evaluate_alerts_for_user(storage, user, current=s6, previous=s5, day_start=s1, tz=tz)
    assert len(ev6) == 1
    assert ev6[0].is_better_follow_up is False

    storage.close()
