"""Usage records of the site, kept on this server only.

An Event is one request (analytics.middleware). It holds no IP address, no user agent string and
no user id: a visitor is a hash of IP and user agent with a random salt of the day (DailySalt),
which is deleted when the day ends, so a hash cannot be traced back to an address or linked to
the same visitor on another day. analytics.rollup sums the events of each day into DailySummary
and DailyCount and deletes events older than ANALYTICS_RETENTION_DAYS.
"""

from django.db import models
from django.utils import timezone


class Event(models.Model):
    PAGE = "page"
    DOWNLOAD = "download"
    API = "api"
    OTHER = "other"
    KINDS = [(PAGE, "Page"), (DOWNLOAD, "Download"), (API, "API"), (OTHER, "Other")]

    BROWSER = "browser"
    SCRIPT = "script"
    BOT = "bot"
    UNKNOWN = "unknown"
    AGENTS = [
        (BROWSER, "Browser"),
        (SCRIPT, "Script or library"),
        (BOT, "Bot or crawler"),
        (UNKNOWN, "No user agent"),
    ]

    created = models.DateTimeField(default=timezone.now, db_index=True)
    kind = models.CharField(max_length=8, choices=KINDS)
    method = models.CharField(max_length=7)
    # The URL name with its namespace (chemked_database:dataset-list); blank when no URL matched
    view = models.CharField(max_length=100, blank=True)
    # Without the query string
    path = models.CharField(max_length=200)
    status = models.PositiveSmallIntegerField()
    duration_ms = models.PositiveIntegerField()
    content_type = models.CharField(max_length=60, blank=True)
    # Salted hash of IP and user agent; the salt changes every day
    visitor = models.CharField(max_length=16)
    agent = models.CharField(max_length=8, choices=AGENTS)
    # The family of browser, library or crawler (Firefox, python-requests, Googlebot), never the
    # user agent string
    client = models.CharField(max_length=40, blank=True)
    signed_in = models.BooleanField(default=False)
    staff = models.BooleanField(default=False)
    # The host of an external referring page (google.com), never its path
    referrer = models.CharField(max_length=100, blank=True)
    # Cloudflare's CF-IPCountry, when the site is behind Cloudflare
    country = models.CharField(max_length=2, blank=True)
    # The search terms of a list page or API list request ({"q": "methane"}); null when not a search
    search = models.JSONField(null=True, blank=True)
    # The number of results of a search, when the response tells it
    result_count = models.PositiveIntegerField(null=True, blank=True)
    # The format of a download (chemkin, yaml, csv), from the URL or the file name
    download_format = models.CharField(max_length=24, blank=True)

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return f"{self.created:%Y-%m-%d %H:%M:%S} {self.method} {self.path} {self.status}"


class DailySalt(models.Model):
    """The random salt of a day's visitor hashes. Deleted once the day is over."""

    date = models.DateField(unique=True)
    salt = models.CharField(max_length=64)

    def __str__(self):
        return str(self.date)


class DailySummary(models.Model):
    """The totals of one day (UTC). A row means the day's events were rolled up.

    Staff requests and bots are left out of every count but their own.
    """

    date = models.DateField(unique=True)
    requests = models.PositiveIntegerField(default=0)
    page_views = models.PositiveIntegerField(default=0)
    # Distinct visitor hashes of the day; a visitor counts once a day
    visitors = models.PositiveIntegerField(default=0)
    downloads = models.PositiveIntegerField(default=0)
    searches = models.PositiveIntegerField(default=0)
    empty_searches = models.PositiveIntegerField(default=0)
    api_requests = models.PositiveIntegerField(default=0)
    api_clients = models.PositiveIntegerField(default=0)
    not_found = models.PositiveIntegerField(default=0)
    server_errors = models.PositiveIntegerField(default=0)
    bot_requests = models.PositiveIntegerField(default=0)
    staff_requests = models.PositiveIntegerField(default=0)
    # Sum of the durations of the counted requests, for their mean
    total_ms = models.BigIntegerField(default=0)
    rolled_up = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["date"]
        verbose_name_plural = "daily summaries"

    def __str__(self):
        return str(self.date)


class DailyCount(models.Model):
    """One line of a day's top list: a page, a download, a search, an API endpoint and so on.

    Each metric keeps its ANALYTICS_ROLLUP_TOP keys with the most requests; the rest are summed
    under the key "(other)".
    """

    date = models.DateField()
    metric = models.CharField(max_length=16)
    key = models.CharField(max_length=255)
    count = models.PositiveIntegerField(default=0)
    # Distinct visitors of the key that day
    visitors = models.PositiveIntegerField(default=0)
    total_ms = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["date", "metric", "key"], name="analytics_dailycount_unique"
            )
        ]
        indexes = [models.Index(fields=["metric", "date"], name="analytics_dc_metric_date")]

    def __str__(self):
        return f"{self.date} {self.metric} {self.key}: {self.count}"
