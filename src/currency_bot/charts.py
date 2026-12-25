from __future__ import annotations

import io
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402


def render_currency_chart(
    currency: str,
    points: list[tuple[datetime, float, float]],
    tz: ZoneInfo,
    *,
    source_name: str = "@obmen24Lviv",
    period_label: str = "7 днів",
    new_usd_buy_offset: float = 0.10,
    new_usd_sell_offset: float = 0.10,
    show_new_usd: bool = True,
) -> bytes:
    """Render a PNG chart of buy/sell rates (plus optional new-USD line) into memory."""
    if not points:
        raise ValueError(f"No data points available to render chart for {currency}.")

    times = [p[0].astimezone(tz) for p in points]
    buys = [p[1] for p in points]
    sells = [p[2] for p in points]

    bg_color = "#0f172a"
    panel_color = "#1e293b"
    text_color = "#e2e8f0"
    muted_color = "#94a3b8"
    grid_color = "#334155"

    fig, ax = plt.subplots(figsize=(9.5, 5.2), dpi=150)
    fig.patch.set_facecolor(bg_color)
    ax.set_facecolor(panel_color)

    marker = "o" if len(points) <= 25 else None
    ms = 5 if len(points) <= 25 else 0

    ax.plot(
        times,
        buys,
        label=f"Купівля ({buys[-1]:.2f})",
        color="#22c55e",
        linewidth=2.3,
        marker=marker,
        markersize=ms,
    )
    ax.plot(
        times,
        sells,
        label=f"Продаж ({sells[-1]:.2f})",
        color="#38bdf8",
        linewidth=2.3,
        marker=marker,
        markersize=ms,
    )

    if len(points) > 1:
        ax.fill_between(times, buys, sells, color="#38bdf8", alpha=0.08)

    plot_new_usd = (
        show_new_usd
        and currency.upper() == "USD"
        and (new_usd_buy_offset != 0 or new_usd_sell_offset != 0)
    )
    if plot_new_usd:
        new_sells = [round(v + new_usd_sell_offset, 4) for v in sells]
        ax.plot(
            times,
            new_sells,
            label=f"USD новий продаж (+{new_usd_sell_offset:.2f} -> {new_sells[-1]:.2f})",
            color="#f59e0b",
            linewidth=1.8,
            linestyle="--",
            marker=marker,
            markersize=max(0, ms - 1),
        )

    ax.set_title(
        f"{currency.upper()} / UAH — {source_name} ({period_label})",
        color=text_color,
        fontsize=12.5,
        fontweight="bold",
        pad=14,
    )
    ax.set_ylabel("Курс, грн", color=muted_color, fontsize=10)
    ax.grid(True, color=grid_color, linestyle="--", linewidth=0.7, alpha=0.6)

    for spine in ax.spines.values():
        spine.set_color(grid_color)
    ax.tick_params(colors=muted_color, labelsize=9)

    # Smart X-axis formatting (handle 1-point / zero-span charts cleanly without 01.01 fallback)
    span_hours = (times[-1] - times[0]).total_seconds() / 3600.0
    if len(times) == 1 or span_hours < 0.01:
        t_only = times[0]
        ax.set_xlim(t_only - timedelta(hours=3), t_only + timedelta(hours=3))
        ax.set_xticks([t_only])
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M\n%d.%m.%Y", tz=tz))
        # Annotate exact values next to the single-point dots
        for val, color in ((buys[0], "#22c55e"), (sells[0], "#38bdf8")):
            ax.annotate(
                f" {val:.2f}",
                xy=(t_only, val),
                xytext=(8, 0),
                textcoords="offset points",
                color=color,
                fontsize=9.5,
                fontweight="bold",
                va="center",
            )
        if plot_new_usd:
            new_s = round(sells[0] + new_usd_sell_offset, 4)
            ax.annotate(
                f" {new_s:.2f}",
                xy=(t_only, new_s),
                xytext=(8, 0),
                textcoords="offset points",
                color="#f59e0b",
                fontsize=9.5,
                fontweight="bold",
                va="center",
            )
    else:
        if span_hours <= 36:
            formatter = mdates.DateFormatter("%H:%M\n%d.%m", tz=tz)
        elif span_hours <= 24 * 45:
            formatter = mdates.DateFormatter("%d.%m\n%H:%M", tz=tz)
        elif span_hours <= 24 * 240:
            formatter = mdates.DateFormatter("%d.%m.%Y", tz=tz)
        else:
            formatter = mdates.DateFormatter("%m.%Y", tz=tz)
        ax.xaxis.set_major_formatter(formatter)
        ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=3, maxticks=7))

    all_vals = buys + sells
    if plot_new_usd:
        all_vals = all_vals + [v + new_usd_sell_offset for v in sells]
    y_min, y_max = min(all_vals), max(all_vals)
    pad = max((y_max - y_min) * 0.18, 0.08)
    ax.set_ylim(y_min - pad, y_max + pad)

    legend = ax.legend(
        loc="upper left",
        facecolor=bg_color,
        edgecolor=grid_color,
        labelcolor=text_color,
        fontsize=9.5,
    )
    legend.get_frame().set_alpha(0.9)

    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=bg_color)
    plt.close(fig)
    buf.seek(0)
    return buf.getvalue()
