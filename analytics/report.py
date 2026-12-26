"""The numbers of the analytics dashboard for a range of days.

Finished days come from the rollup tables; the days after the last rollup (normally only today)
are summed from the raw events while the page loads. Opening the dashboard first rolls up any
finished day that the nightly task has not, so it never sums more than today live.
"""

import datetime as dt
from collections import defaultdict

from django.apps import apps
from django.db.models import Sum
from django.urls import Resolver404, resolve
from django.utils import timezone

from . import rollup
from .models import DailyCount, DailySummary

TOP = 20
# Rows read from the rollups per metric before today's live counts are merged in
DB_TOP = 60

# Downloads whose URL holds the pk of a record of another model than the view's
DOWNLOAD_MODELS = {
    "kinetic-model-download": "database.KineticModel",
    "chemked_database:dataset-export": "chemked_database.ExperimentDataset",
    "analysis:api-run-log": "analysis.SimulationRun",
}

# One colour per metric, the same in the tiles and the charts (Okabe-Ito; purple darkened)
SERIES = [
    ("page_views", "Page views", "#000000"),
    ("visitors", "Visitors", "#0072B2"),
    ("downloads", "Downloads", "#009E73"),
    ("searches", "Searches", "#D55E00"),
    ("api_requests", "API requests", "#B4508C"),
]


def _day_range(start, end):
    return [start + dt.timedelta(days=offset) for offset in range((end - start).days + 1)]


def _record_label(path, view_name=None):
    """The name of the record a path shows or downloads, or ""."""
    try:
        match = resolve(path)
    except Resolver404:
        return ""
    pk = match.kwargs.get("pk")
    if pk is None:
        return ""
    label = DOWNLOAD_MODELS.get(view_name or match.view_name)
    model = (
        apps.get_model(label)
        if label
        else getattr(getattr(match.func, "view_class", None), "model", None)
    )
    if model is None:
        return ""
    obj = model._default_manager.filter(pk=pk).first()
    return str(obj)[:120] if obj is not None else "(deleted)"


def _rows(metric, entries):
    rows = []
    for key, (count, visitors, total_ms) in entries:
        parts = key.split(rollup.SEP)
        row = {
            "key": key,
            "parts": parts,
            "count": count,
            "visitors": visitors,
            "mean_ms": round(total_ms / count) if count else 0,
        }
        if metric == "search" or metric == "search_empty":
            row["where"], row["terms"] = (parts + [""])[:2]
        elif metric == "download":
            row["path"], row["format"], row["view"] = (parts + ["", ""])[:3]
        elif metric == "other":
            row["target"], row["content_type"] = (parts + [""])[:2]
        rows.append(row)
    return rows


def build(start, end, today=None):
    today = today or timezone.now().date()
    rollup.rollup_pending(today, full=False)

    days = _day_range(start, end)
    series = {day: {field: 0 for field in rollup.SUMMARY_FIELDS} for day in days}
    for summary in DailySummary.objects.filter(date__range=(start, end)):
        series[summary.date] = {field: getattr(summary, field) for field in rollup.SUMMARY_FIELDS}

    counts = defaultdict(lambda: [0, 0, 0])
    metrics = (
        DailyCount.objects.filter(date__range=(start, end))
        .values_list("metric", flat=True)
        .distinct()
    )
    for metric in metrics:
        top = (
            DailyCount.objects.filter(metric=metric, date__range=(start, end))
            .values("key")
            .annotate(n=Sum("count"), v=Sum("visitors"), ms=Sum("total_ms"))
            .order_by("-n", "key")[:DB_TOP]
        )
        for row in top:
            entry = counts[(metric, row["key"])]
            entry[0] += row["n"]
            entry[1] += row["v"]
            entry[2] += row["ms"]

    # Days not rolled up yet: today, and any day after the last rollup
    last = DailySummary.objects.order_by("-date").values_list("date", flat=True).first()
    live_from = max(start, last + dt.timedelta(days=1)) if last else start
    if live_from <= end:
        live = rollup.totals_by_day(
            rollup.day_start(live_from), rollup.day_start(end + dt.timedelta(days=1))
        )
        for day, totals in live.items():
            if day in series:
                series[day] = totals.summary_values()
                for metric, key, count, visitors, ms in totals.count_rows():
                    entry = counts[(metric, key)]
                    entry[0] += count
                    entry[1] += visitors
                    entry[2] += ms

    by_metric = defaultdict(list)
    for (metric, key), values in counts.items():
        by_metric[metric].append((key, values))
    tops = {}
    for metric, entries in by_metric.items():
        entries.sort(key=lambda item: (-item[1][0], item[0]))
        tops[metric] = _rows(metric, entries[:TOP])
    for row in tops.get("download", []):
        row["label"] = _record_label(row["path"], row["view"])
    for row in tops.get("page_path", []):
        row["label"] = _record_label(row["key"])

    totals = {
        field: sum(values[field] for values in series.values()) for field in rollup.SUMMARY_FIELDS
    }
    totals["mean_ms"] = round(totals["total_ms"] / totals["requests"]) if totals["requests"] else 0
    return {
        "start": start,
        "end": end,
        "days": days,
        "series": [{"date": day, **series[day]} for day in days],
        "totals": totals,
        "tops": tops,
        "live_from": live_from if live_from <= end else None,
    }
