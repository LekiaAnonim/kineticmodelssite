"""Small bar charts of daily counts, drawn as inline SVG on the server (no script, no CDN).

One chart per metric with its own y scale, one bar per day (per week when the range is longer
than 92 days). White background, black frame and text, ticks inside, no grid; the bar colour is
the metric's colour in report.SERIES.
"""

import datetime as dt
import math

from django.utils.html import escape
from django.utils.safestring import mark_safe

WIDTH, HEIGHT = 400, 170
LEFT, RIGHT, TOP, BOTTOM = 48, 8, 10, 28
FONT = 14


def nice_max(value):
    if value <= 0:
        return 1
    power = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 2.5, 5, 10):
        limit = step * power
        if value <= limit:
            return int(limit) if float(limit).is_integer() else limit
    return 10 * power


def buckets(series, field):
    """[(first day, last day, value)]: days, or weeks when there are more than 92 days."""
    if len(series) <= 92:
        return [(row["date"], row["date"], row[field]) for row in series]
    weeks = []
    for row in series:
        week = row["date"] - dt.timedelta(days=row["date"].weekday())
        if weeks and weeks[-1][0] == week:
            weeks[-1][1] = row["date"]
            weeks[-1][2] += row[field]
        else:
            weeks.append([week, row["date"], row[field]])
    return [tuple(week) for week in weeks]


def _number(value):
    return f"{value:,}" if isinstance(value, int) else f"{value:g}"


def bar_chart(series, field, colour, label):
    bars = buckets(series, field)
    top = nice_max(max((value for _, _, value in bars), default=0))
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    step = plot_w / max(len(bars), 1)
    gap = min(2.0, step * 0.25)
    title = label
    if bars:
        title = (
            f"{label} per {'day' if len(bars) == len(series) else 'week'}, "
            f"{bars[0][0]:%d %b %Y} to {bars[-1][1]:%d %b %Y}"
        )
    parts = [
        f'<svg class="an-chart" viewBox="0 0 {WIDTH} {HEIGHT}" role="img" '
        f'aria-label="{escape(title)}">',
        f'<rect x="0" y="0" width="{WIDTH}" height="{HEIGHT}" fill="#fff"/>',
    ]
    for index, (first, last, value) in enumerate(bars):
        if not value:
            continue
        bar_h = plot_h * value / top
        when = f"{first:%d %b %Y}" if first == last else f"{first:%d %b} to {last:%d %b %Y}"
        parts.append(
            f'<rect x="{LEFT + index * step + gap / 2:.2f}" y="{TOP + plot_h - bar_h:.2f}" '
            f'width="{max(step - gap, 0.8):.2f}" height="{bar_h:.2f}" fill="{escape(colour)}">'
            f"<title>{escape(when)}: {_number(value)}</title></rect>"
        )
    # Frame, ticks inside, y labels at 0, half and the top
    parts.append(
        f'<rect x="{LEFT}" y="{TOP}" width="{plot_w}" height="{plot_h}" fill="none" '
        f'stroke="#000" stroke-width="2"/>'
    )
    for fraction in (0, 0.5, 1):
        y = TOP + plot_h * (1 - fraction)
        tick = top * fraction
        tick_label = _number(int(tick) if float(tick).is_integer() else tick)
        parts.append(
            f'<line x1="{LEFT}" y1="{y:.1f}" x2="{LEFT + 7}" y2="{y:.1f}" '
            f'stroke="#000" stroke-width="2"/>'
            f'<text x="{LEFT - 6}" y="{y:.1f}" text-anchor="end" dominant-baseline="middle" '
            f'font-size="{FONT}" fill="#000">{tick_label}</text>'
        )
    if bars:
        base = TOP + plot_h + 20
        parts.append(
            f'<text x="{LEFT}" y="{base}" font-size="{FONT}" fill="#000">'
            f"{bars[0][0]:%d %b}</text>"
            f'<text x="{WIDTH - RIGHT}" y="{base}" text-anchor="end" '
            f'font-size="{FONT}" fill="#000">'
            f"{bars[-1][1]:%d %b %Y}</text>"
        )
    parts.append("</svg>")
    return mark_safe("".join(parts))


def charts(series, definitions, totals):
    return [
        {
            "field": field,
            "label": label,
            "colour": colour,
            "total": totals.get(field, 0),
            "svg": bar_chart(series, field, colour, label),
        }
        for field, label, colour in definitions
    ]
