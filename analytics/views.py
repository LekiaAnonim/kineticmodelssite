import datetime as dt

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils import timezone

from . import charts, conf, report

PRESETS = (7, 30, 90, 365)
DEFAULT_DAYS = 30
# The longest range the page sums: three years
MAX_DAYS = 3 * 366

# The top lists, in page order: (metric, title, what a row counts)
PANELS = [
    ("page", "Pages", "Page views by page type (URL name)"),
    ("page_path", "Most viewed pages", "Page views by address"),
    ("download", "Downloads", "Files downloaded, by address and format"),
    ("download_format", "Download formats", "Files downloaded, by format"),
    ("search", "Searches", "List pages and API lists with search terms"),
    (
        "search_empty",
        "Searches with no results",
        "Searches whose page or API response had no records",
    ),
    ("api", "API endpoints", "API requests by endpoint (URL name)"),
    ("api_status", "API status codes", "API requests by HTTP status"),
    ("api_client", "API clients", "API requests by library or browser"),
    ("client", "Browsers and clients", "All requests by browser, library or tool"),
    ("referrer", "Referring sites", "Page views that came from a link on another site"),
    ("country", "Countries", "Requests by country (from Cloudflare)"),
    ("not_found", "Not found (404)", "Addresses that do not exist"),
    ("error", "Server errors (5xx)", "Requests that failed on the server"),
    ("action", "Form posts and other changes", "Requests other than GET, by method and page"),
    ("other", "Other responses", "JSON, RDF and other non-HTML answers outside the API"),
    ("bot", "Bots and crawlers", "Requests by crawler; left out of every other count"),
]
# Lists with one name per row: shown as ranked panels in the right column, like the Figma
# "Top Models" panel (69:3468). The others keep their tables in the main column.
RANKED = {
    "page",
    "download_format",
    "api_status",
    "api_client",
    "client",
    "referrer",
    "country",
    "bot",
}


def _parse_range(params, today):
    """(start, end, preset days or None, error or "")."""
    if params.get("start") or params.get("end"):
        try:
            start = dt.date.fromisoformat(params.get("start", ""))
            end = dt.date.fromisoformat(params.get("end") or today.isoformat())
        except ValueError:
            return (
                today - dt.timedelta(days=DEFAULT_DAYS - 1),
                today,
                DEFAULT_DAYS,
                "Dates are YYYY-MM-DD.",
            )
        if start > end:
            start, end = end, start
        end = min(end, today)
        start = min(start, end)
        if (end - start).days + 1 > MAX_DAYS:
            start = end - dt.timedelta(days=MAX_DAYS - 1)
            return start, end, None, "The range is cut to three years."
        return start, end, None, ""
    try:
        days = int(params.get("days", DEFAULT_DAYS))
    except ValueError:
        days = DEFAULT_DAYS
    days = min(max(days, 1), MAX_DAYS)
    return today - dt.timedelta(days=days - 1), today, days, ""


def dashboard(request):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if not request.user.is_staff:
        raise PermissionDenied("Only staff can see the site analytics.")

    today = timezone.now().date()
    start, end, preset, error = _parse_range(request.GET, today)
    data = report.build(start, end, today=today)
    totals = data["totals"]
    panels = [
        {"metric": metric, "title": title, "note": note, "rows": data["tops"].get(metric, [])}
        for metric, title, note in PANELS
    ]
    return render(
        request,
        "analytics/dashboard.html",
        {
            **data,
            "title": "Site analytics",
            "preset": preset,
            "presets": PRESETS,
            "preset_ranges": [
                {"days": days, "start": today - dt.timedelta(days=days - 1)} for days in PRESETS
            ],
            "range_error": error,
            "charts": charts.charts(data["series"], report.SERIES, totals),
            "panels": panels,
            "wide_panels": [panel for panel in panels if panel["metric"] not in RANKED],
            "rank_panels": [panel for panel in panels if panel["metric"] in RANKED],
            "retention_days": conf.get("RETENTION_DAYS"),
            "bot_retention_days": conf.get("BOT_RETENTION_DAYS"),
            "rollup_retention_days": conf.get("ROLLUP_RETENTION_DAYS"),
            "today": today,
        },
    )
