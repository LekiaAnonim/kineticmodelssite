"""The ANALYTICS_* settings and their defaults. Set any of them in kms/settings.py to change it."""

from django.conf import settings

DEFAULTS = {
    # Record requests at all (test settings turn it off; the analytics tests turn it on)
    "ENABLED": True,
    # Days to keep the raw events; the daily rollups are kept
    "RETENTION_DAYS": 90,
    # Days to keep the raw events of bots (their daily counts are kept)
    "BOT_RETENTION_DAYS": 7,
    # Days to keep the daily rollups; None keeps them
    "ROLLUP_RETENTION_DAYS": None,
    # "label" records bots and crawlers as agent "bot", which every count but their own leaves
    # out; "drop" does not record them
    "BOTS": "label",
    # The keys each metric of a day keeps (top pages, searches, ...); the rest are summed
    "ROLLUP_TOP": 200,
    # Where the client address comes from, in order. Behind nginx and Cloudflare the first
    # address of X-Forwarded-For is the client. The address is only hashed, never stored.
    "IP_HEADERS": (
        "HTTP_CF_CONNECTING_IP",
        "HTTP_X_REAL_IP",
        "HTTP_X_FORWARDED_FOR",
        "REMOTE_ADDR",
    ),
    # Paths that are never recorded, by prefix (STATIC_URL, MEDIA_URL and the admin are added)
    "IGNORE_PATHS": (
        "/favicon.ico",
        "/robots.txt",
        "/sitemap.xml",
        "/apple-touch-icon",
        "/.well-known/",
        "/health",
        "/ping",
    ),
    # URL names that are never recorded: polling, live logs, autocomplete, drawings in pages and
    # webhooks. "namespace:*" names a whole namespace.
    "IGNORE_URL_NAMES": (
        "analytics:*",
        "draw-structure",
        "isomer-autocomplete",
        "structure-autocomplete",
        "species-autocomplete",
        "importer_dashboard:jobs_stats_api",
        "importer_dashboard:get_logs",
        "importer_dashboard:stream_logs",
        "importer_dashboard:refresh_progress",
        "importer_dashboard:github_webhook",
        "analysis:api-run-status",
        "chemked_database:submission-check-runs",
    ),
    # The site's list and search pages: a GET with query parameters is a search. Every API list
    # endpoint (a URL name ending in -list under /api/) is one too.
    "SEARCH_URL_NAMES": (
        "species-search",
        "source-search",
        "reaction-search",
        "kinetic-model-list",
        "author-list",
        "sub-mechanism-list",
        "rmg-library-list",
        "rmg-family-list",
        "chemked_database:dataset-list",
        "chemked_database:species-search",
        "chemked_database:apparatus-list",
        "chemked_database:publication-list",
        "analysis:run-list",
        "analysis:fuel-map",
    ),
    # Query parameters that page, sort or shape a list and are not search terms
    "IGNORE_PARAMS": (
        "page",
        "page_size",
        "per_page",
        "ordering",
        "order",
        "sort",
        "format",
        "fields",
        "omit",
        "expand",
        "csrfmiddlewaretoken",
        "_",
        "fbclid",
        "gclid",
        "msclkid",
    ),
}


def get(name):
    return getattr(settings, f"ANALYTICS_{name}", DEFAULTS[name])
