from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from currency_bot.models import AlertEvent, SourceConfig, StoredSnapshot, UserSettings
from currency_bot.storage import RateStorage


def _pct_change(old: float, new: float) -> float:
    if old <= 0:
        return 0.0
    return (new - old) / old * 100.0


def _pick_stronger_side(
    old_buy: float,
    new_buy: float,
    old_sell: float,
    new_sell: float,
    threshold_pct: float,
) -> tuple[str, float, float, float, float] | None:
    """Return (side, old_val, new_val, delta, delta_pct) for the strongest move >= threshold_pct."""
    candidates: list[tuple[str, float, float, float, float]] = []
    for side, old_val, new_val in (("buy", old_buy, new_buy), ("sell", old_sell, new_sell)):
        pct = _pct_change(old_val, new_val)
        if abs(pct) >= threshold_pct:
            candidates.append((side, old_val, new_val, round(new_val - old_val, 4), pct))
    if not candidates:
        return None
    candidates.sort(key=lambda item: abs(item[4]), reverse=True)
    return candidates[0]


def evaluate_alerts_for_user(
    storage: RateStorage,
    user: UserSettings,
    *,
    current: StoredSnapshot,
    previous: StoredSnapshot | None,
    day_start: StoredSnapshot | None,
    tz: ZoneInfo,
    source: SourceConfig | None = None,
) -> list[AlertEvent]:
    """Evaluate step %, daily %, and custom price watch alerts for a single user & source."""
    events: list[AlertEvent] = []
    source_id = current.source_id
    apply_offset = source.apply_new_usd_offset if source is not None else True

    if user.alerts_enabled:
        tracked = set(user.alert_currencies)
        local_date = current.posted_at.astimezone(tz).strftime("%Y-%m-%d")

        # 1. Step move vs previous snapshot of the same source
        if previous is not None and user.step_alert_pct > 0:
            for code, cur_rate in current.rates.items():
                if code not in tracked:
                    continue
                prev_rate = previous.rates.get(code)
                if prev_rate is None:
                    continue
                hit = _pick_stronger_side(
                    prev_rate.buy,
                    cur_rate.buy,
                    prev_rate.sell,
                    cur_rate.sell,
                    user.step_alert_pct,
                )
                if hit is not None:
                    side, old_val, new_val, delta, delta_pct = hit
                    events.append(
                        AlertEvent(
                            kind="step",
                            source_id=source_id,
                            currency=code,
                            side=side,
                            old_value=old_val,
                            new_value=new_val,
                            delta=delta,
                            delta_pct=delta_pct,
                            threshold_pct=user.step_alert_pct,
                        )
                    )

        # 2. Cumulative daily move vs start of local day for the same source
        if day_start is not None and day_start.id != current.id and user.daily_alert_pct > 0:
            step_bump = max(user.step_alert_pct, 0.5)
            for code, cur_rate in current.rates.items():
                if code not in tracked:
                    continue
                start_rate = day_start.rates.get(code)
                if start_rate is None:
                    continue
                hit = _pick_stronger_side(
                    start_rate.buy,
                    cur_rate.buy,
                    start_rate.sell,
                    cur_rate.sell,
                    user.daily_alert_pct,
                )
                if hit is None:
                    continue

                side, old_val, new_val, delta, delta_pct = hit
                last_pct = storage.get_daily_alert_pct(
                    user.chat_id, local_date, code, side, source_id=source_id
                )
                should_notify = False
                if last_pct is None:
                    should_notify = True
                elif (last_pct > 0) != (delta_pct > 0):
                    should_notify = True
                elif abs(delta_pct) >= abs(last_pct) + step_bump:
                    should_notify = True

                if should_notify:
                    storage.set_daily_alert_pct(
                        user.chat_id, local_date, code, side, delta_pct, source_id=source_id
                    )
                    events.append(
                        AlertEvent(
                            kind="daily",
                            source_id=source_id,
                            currency=code,
                            side=side,
                            old_value=old_val,
                            new_value=new_val,
                            delta=delta,
                            delta_pct=delta_pct,
                            threshold_pct=user.daily_alert_pct,
                        )
                    )

        # 2.5. Weekly (7d) & Monthly (30d) extremum alerts (new high to sell / new low to buy)
        if user.extremum_alerts_enabled:
            for code, cur_rate in current.rates.items():
                if code not in tracked:
                    continue
                high_fired = False
                low_fired = False
                for period_days, min_samples, min_span_hours in ((30, 10, 240), (7, 4, 48)):
                    since_utc = current.posted_at - timedelta(days=period_days)
                    bounds = storage.get_period_bounds(
                        code,
                        source_id=source_id,
                        since_utc=since_utc,
                        exclude_snapshot_id=current.id,
                    )
                    if bounds is None:
                        continue
                    min_buy, max_buy, min_sell, max_sell, count, oldest_dt = bounds
                    span_hours = (current.posted_at - oldest_dt).total_seconds() / 3600.0
                    if count < min_samples or span_hours < min_span_hours:
                        continue

                    # New period high on buy (best rate to exchange/sell your currency for UAH)
                    if not high_fired and cur_rate.buy > max_buy + 1e-6:
                        if not storage.has_extremum_alert(
                            user.chat_id, local_date, source_id, code, period_days, "max"
                        ):
                            storage.mark_extremum_alert(
                                user.chat_id, local_date, source_id, code, period_days, "max"
                            )
                            events.append(
                                AlertEvent(
                                    kind="extremum",
                                    source_id=source_id,
                                    currency=code,
                                    side="buy",
                                    old_value=max_buy,
                                    new_value=cur_rate.buy,
                                    delta=round(cur_rate.buy - max_buy, 4),
                                    delta_pct=_pct_change(max_buy, cur_rate.buy),
                                    extremum_period_days=period_days,
                                    extremum_type="max",
                                )
                            )
                            high_fired = True

                    # New period low on sell (cheapest rate to buy currency with UAH)
                    if not low_fired and cur_rate.sell < min_sell - 1e-6:
                        if not storage.has_extremum_alert(
                            user.chat_id, local_date, source_id, code, period_days, "min"
                        ):
                            storage.mark_extremum_alert(
                                user.chat_id, local_date, source_id, code, period_days, "min"
                            )
                            events.append(
                                AlertEvent(
                                    kind="extremum",
                                    source_id=source_id,
                                    currency=code,
                                    side="sell",
                                    old_value=min_sell,
                                    new_value=cur_rate.sell,
                                    delta=round(cur_rate.sell - min_sell, 4),
                                    delta_pct=_pct_change(min_sell, cur_rate.sell),
                                    extremum_period_days=period_days,
                                    extremum_type="min",
                                )
                            )
                            low_fired = True

    # 3. Custom price goals / watches (one-shot or continuous better-rate tracking)
    better_step_uah = 0.05
    for watch in storage.list_watches(user.chat_id):
        if watch.source_id not in ("*", source_id):
            continue
        if watch.currency == "USD_NEW" and not apply_offset:
            continue

        base_code = "USD" if watch.currency == "USD_NEW" else watch.currency
        cur_rate = current.rates.get(base_code)
        if cur_rate is None:
            continue

        cur_val = cur_rate.buy if watch.side == "buy" else cur_rate.sell
        if watch.currency == "USD_NEW":
            cur_val += (
                user.new_usd_buy_offset if watch.side == "buy" else user.new_usd_sell_offset
            )
            cur_val = round(cur_val, 4)

        triggered = (
            cur_val <= watch.target if watch.operator == "<=" else cur_val >= watch.target
        )
        if not triggered:
            # Left the target zone -> reset state so re-crossing later alerts again
            if watch.keep_tracking and watch.last_notified_value is not None:
                storage.update_watch_notified(watch.id, None)
            continue

        is_follow_up = False
        ref_val = cur_val
        if watch.keep_tracking:
            if watch.last_notified_value is not None:
                improved = (
                    cur_val <= watch.last_notified_value - better_step_uah
                    if watch.operator == "<="
                    else cur_val >= watch.last_notified_value + better_step_uah
                )
                if not improved:
                    continue
                is_follow_up = True
                ref_val = watch.last_notified_value
            storage.update_watch_notified(watch.id, cur_val)
        else:
            storage.remove_watch(user.chat_id, watch.id)

        if not is_follow_up and previous is not None and base_code in previous.rates:
            prev_rate = previous.rates[base_code]
            ref_val = prev_rate.buy if watch.side == "buy" else prev_rate.sell
            if watch.currency == "USD_NEW":
                ref_val += (
                    user.new_usd_buy_offset
                    if watch.side == "buy"
                    else user.new_usd_sell_offset
                )
                ref_val = round(ref_val, 4)

        events.append(
            AlertEvent(
                kind="watch",
                source_id=source_id,
                currency=watch.currency,
                side=watch.side,
                old_value=ref_val,
                new_value=cur_val,
                delta=round(cur_val - ref_val, 4),
                delta_pct=_pct_change(ref_val, cur_val),
                watch_id=watch.id,
                watch_operator=watch.operator,
                watch_target=watch.target,
                watch_keep_tracking=watch.keep_tracking,
                is_better_follow_up=is_follow_up,
                watch_note=watch.note,
            )
        )

    return events
