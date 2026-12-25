from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from currency_bot.charts import render_currency_chart


def test_render_currency_chart_single_and_multiple_points():
    tz = ZoneInfo("Europe/Kyiv")
    t0 = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)

    single = render_currency_chart("USD", [(t0, 44.9, 45.2)], tz, period_label="24 години")
    assert single.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(single) > 5000

    multi = render_currency_chart(
        "EUR",
        [
            (t0, 48.1, 48.4),
            (t0 + timedelta(hours=2), 48.3, 48.6),
            (t0 + timedelta(hours=5), 48.2, 48.55),
        ],
        tz,
        period_label="7 днів",
    )
    assert multi.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(multi) > 5000
