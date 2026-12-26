"""Sum the raw events of each day into DailySummary and DailyCount, and delete old events.

Bots and staff are left out of every count but their own (bot_requests, staff_requests and the
"bot" metric). A visitor counts once a day: the visitor hash changes every day, so visitors of
several days are summed, not deduplicated.
"""

import datetime as dt
from collections import Counter, defaultdict

from django.db import IntegrityError, transaction
from django.utils import timezone

from . import conf
from .models import DailyCount, DailySalt, DailySummary, Event

OTHER_KEY = "(other)"
# Separates the parts of a key, e.g. "<url name>\t<search terms>"
SEP = "\t"

SUMMARY_FIELDS = (
    "requests",
    "page_views",
    "visitors",
    "downloads",
    "searches",
    "empty_searches",
    "api_requests",
    "api_clients",
    "not_found",
    "server_errors",
    "bot_requests",
    "staff_requests",
    "total_ms",
)

EVENT_COLUMNS = (
    "created",
    "kind",
    "method",
    "view",
    "path",
    "status",
    "duration_ms",
    "content_type",
    "visitor",
    "agent",
    "client",
    "staff",
    "referrer",
    "country",
    "search",
    "result_count",
    "download_format",
)


def day_start(day):
    return dt.datetime.combine(day, dt.time.min, tzinfo=dt.timezone.utc)


def search_key(view, terms):
    text = " ".join(f"{key}={value}" for key, value in sorted(terms.items()))
    return f"{view}{SEP}{' '.join(text.lower().split())}"


class DayTotals:
    """The summary and the per-key counts of one day, built one event at a time."""

    def __init__(self):
        self.summary = Counter()
        self.visitors = set()
        self.api_visitors = set()
        # (metric, key) -> [count, visitor hashes, total ms]
        self.counts = defaultdict(lambda: [0, set(), 0])

    def add(self, metric, key, visitor, ms):
        entry = self.counts[(metric, key[:255])]
        entry[0] += 1
        entry[1].add(visitor)
        entry[2] += ms

    def add_event(self, e):
        visitor, ms, status = e["visitor"], e["duration_ms"], e["status"]
        if e["agent"] == Event.BOT:
            self.summary["bot_requests"] += 1
            self.add("bot", e["client"] or "Other bot", visitor, ms)
            return
        if e["staff"]:
            self.summary["staff_requests"] += 1
            return
        self.summary["requests"] += 1
        self.summary["total_ms"] += ms
        self.visitors.add(visitor)
        self.add("client", e["client"] or "(none)", visitor, ms)
        if e["country"]:
            self.add("country", e["country"], visitor, ms)
        target = e["view"] or e["path"]
        ok = 200 <= status < 300
        if status == 404:
            self.summary["not_found"] += 1
            self.add("not_found", e["path"], visitor, ms)
        elif status >= 500:
            self.summary["server_errors"] += 1
            self.add("error", target, visitor, ms)
        if e["method"] != "GET":
            self.add("action", f"{e['method']} {target}", visitor, ms)

        kind = e["kind"]
        if kind == Event.PAGE and e["method"] == "GET" and ok:
            self.summary["page_views"] += 1
            self.add("page", target, visitor, ms)
            self.add("page_path", e["path"], visitor, ms)
            if e["referrer"]:
                self.add("referrer", e["referrer"], visitor, ms)
        elif kind == Event.DOWNLOAD and ok:
            self.summary["downloads"] += 1
            fmt = e["download_format"] or "(unknown)"
            self.add("download", f"{e['path']}{SEP}{fmt}{SEP}{e['view']}", visitor, ms)
            self.add("download_format", fmt, visitor, ms)
        elif kind == Event.API:
            self.summary["api_requests"] += 1
            self.api_visitors.add(visitor)
            self.add("api", e["view"] or "(no match)", visitor, ms)
            self.add("api_status", str(status), visitor, ms)
            self.add("api_client", e["client"] or "(none)", visitor, ms)
        elif kind == Event.OTHER and ok:
            self.add("other", f"{target}{SEP}{e['content_type']}", visitor, ms)

        if e["search"] is not None and ok:
            key = search_key(e["view"], e["search"])
            self.summary["searches"] += 1
            self.add("search", key, visitor, ms)
            if e["result_count"] == 0:
                self.summary["empty_searches"] += 1
                self.add("search_empty", key, visitor, ms)

    def summary_values(self):
        values = {field: self.summary[field] for field in SUMMARY_FIELDS}
        values["visitors"] = len(self.visitors)
        values["api_clients"] = len(self.api_visitors)
        return values

    def count_rows(self, top=None):
        """[(metric, key, count, visitors, total_ms)], each metric cut to its `top` keys."""
        by_metric = defaultdict(list)
        for (metric, key), (count, visitors, ms) in self.counts.items():
            by_metric[metric].append((key, count, visitors, ms))
        rows = []
        for metric, items in by_metric.items():
            items.sort(key=lambda item: (-item[1], item[0]))
            kept, rest = (items, []) if top is None else (items[:top], items[top:])
            rows.extend(
                (metric, key, count, len(visitors), ms) for key, count, visitors, ms in kept
            )
            if rest:
                rows.append(
                    (
                        metric,
                        OTHER_KEY,
                        sum(item[1] for item in rest),
                        len(set().union(*(item[2] for item in rest))),
                        sum(item[3] for item in rest),
                    )
                )
        return rows


def totals_by_day(start, end):
    """{date: DayTotals} of the events from `start` to `end` (datetimes, end excluded)."""
    days = defaultdict(DayTotals)
    events = Event.objects.filter(created__gte=start, created__lt=end).values(*EVENT_COLUMNS)
    for event in events.iterator(chunk_size=5000):
        days[event["created"].astimezone(dt.timezone.utc).date()].add_event(event)
    return days


def rollup_day(day):
    """Write the summary and counts of `day`, replacing any earlier rollup of it."""
    totals = totals_by_day(day_start(day), day_start(day + dt.timedelta(days=1))).get(
        day, DayTotals()
    )
    rows = totals.count_rows(top=conf.get("ROLLUP_TOP"))
    with transaction.atomic():
        DailyCount.objects.filter(date=day).delete()
        DailySummary.objects.update_or_create(
            date=day, defaults={**totals.summary_values(), "rolled_up": timezone.now()}
        )
        DailyCount.objects.bulk_create(
            [
                DailyCount(date=day, metric=m, key=k, count=c, visitors=v, total_ms=ms)
                for m, k, c, v, ms in rows
            ],
            batch_size=1000,
        )
    return totals


def pending_days(today=None, full=True):
    """Days before today that have events and no rollup, oldest first. With full=False only the
    days after the last rolled-up day are looked at, which is quick."""
    today = today or timezone.now().date()
    events = Event.objects.filter(created__lt=day_start(today))
    if not full:
        last = DailySummary.objects.order_by("-date").values_list("date", flat=True).first()
        if last is not None:
            events = events.filter(created__gte=day_start(last + dt.timedelta(days=1)))
    with_events = events.datetimes("created", "day", tzinfo=dt.timezone.utc)
    days = {value.date() for value in with_events}
    done = set(DailySummary.objects.filter(date__in=days).values_list("date", flat=True))
    return sorted(days - done)


def rollup_pending(today=None, full=True):
    """Roll up every finished day that is not rolled up yet. Two runs at the same time skip each
    other's days."""
    rolled = []
    for day in pending_days(today, full=full):
        try:
            rollup_day(day)
        except IntegrityError:
            continue  # another run wrote this day at the same moment
        rolled.append(day)
    return rolled


def prune(today=None):
    """Delete raw events past their retention (only of days that are rolled up), old salts and,
    when ANALYTICS_ROLLUP_RETENTION_DAYS is set, old rollups."""
    today = today or timezone.now().date()
    pending = pending_days(today)
    # Never delete the events of a day that is not rolled up
    limit = day_start(pending[0]) if pending else day_start(today)
    deleted = {}

    cutoff = min(day_start(today - dt.timedelta(days=conf.get("RETENTION_DAYS"))), limit)
    deleted["events"] = Event.objects.filter(created__lt=cutoff).delete()[0]
    bot_cutoff = min(day_start(today - dt.timedelta(days=conf.get("BOT_RETENTION_DAYS"))), limit)
    deleted["bot_events"] = Event.objects.filter(agent=Event.BOT, created__lt=bot_cutoff).delete()[
        0
    ]
    deleted["salts"] = DailySalt.objects.filter(date__lt=today).delete()[0]

    keep = conf.get("ROLLUP_RETENTION_DAYS")
    if keep is not None:
        oldest = today - dt.timedelta(days=keep)
        deleted["daily_counts"] = DailyCount.objects.filter(date__lt=oldest).delete()[0]
        deleted["daily_summaries"] = DailySummary.objects.filter(date__lt=oldest).delete()[0]
    return deleted


def run(today=None):
    """The nightly job: roll up the finished days, then prune."""
    rolled = rollup_pending(today)
    deleted = prune(today)
    return {"rolled_up": [day.isoformat() for day in rolled], "deleted": deleted}
