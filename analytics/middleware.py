"""Record one analytics Event per request, from the URL name, the query and the response.

The views are not changed. A response with ``Content-Disposition: attachment`` is a download; a
GET of a list page (conf SEARCH_URL_NAMES) or of an API list endpoint with query parameters is a
search, and the paginator of the page or the ``count`` of the API response gives its number of
results. The event is written with one INSERT when the response is closed, after the server has
sent it, and a failure to write it never reaches the visitor.
"""

import hashlib
import logging
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from django.conf import settings
from django.db import DatabaseError
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.functional import empty

from . import conf
from .agents import classify
from .models import DailySalt, Event

logger = logging.getLogger(__name__)

STATIC_EXTENSIONS = re.compile(
    r"\.(?:css|js|mjs|map|png|jpe?g|gif|svg|ico|webp|avif|bmp|woff2?|ttf|otf|eot)$", re.I
)
SKIPPED_METHODS = {"HEAD", "OPTIONS", "TRACE", "CONNECT"}
API_PREFIX = "/api/"
# Pages for people under /api/: the interactive API documentation
API_DOC_VIEWS = {"swagger-ui", "redoc"}
FILENAME = re.compile(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", re.I)
COUNTRY = re.compile(r"^[A-Z]{2}$")

_salt_lock = threading.Lock()
_salt = (None, "")
_ignored_prefixes = None


def reset_caches():
    """Forget the cached salt and path prefixes (for tests)."""
    global _salt, _ignored_prefixes
    _salt = (None, "")
    _ignored_prefixes = None


def daily_salt(day):
    """The random salt of `day`, shared by every worker through DailySalt."""
    global _salt
    if _salt[0] != day:
        with _salt_lock:
            if _salt[0] != day:
                row, _ = DailySalt.objects.get_or_create(
                    date=day, defaults={"salt": secrets.token_hex(32)}
                )
                _salt = (day, row.salt)
    return _salt[1]


def visitor_hash(ip, user_agent, salt):
    return hashlib.sha256(f"{salt}|{ip}|{user_agent}".encode("utf-8", "replace")).hexdigest()[:16]


def client_ip(meta):
    for header in conf.get("IP_HEADERS"):
        value = meta.get(header, "")
        if value:
            # X-Forwarded-For: client, proxy1, proxy2
            return value.split(",")[0].strip()
    return ""


def ignored_prefixes():
    global _ignored_prefixes
    if _ignored_prefixes is None:
        prefixes = list(conf.get("IGNORE_PATHS"))
        for url in (settings.STATIC_URL, settings.MEDIA_URL):
            if url and url.startswith("/") and url != "/":
                prefixes.append(url)
        try:
            prefixes.append(reverse("admin:index"))
        except NoReverseMatch:
            pass
        _ignored_prefixes = tuple(prefixes)
    return _ignored_prefixes


def name_ignored(view_name):
    if not view_name:
        return False
    names = conf.get("IGNORE_URL_NAMES")
    if view_name in names:
        return True
    namespace = view_name.rpartition(":")[0]
    return bool(namespace) and f"{namespace}:*" in names


def search_terms(request, view_name, kind):
    """The non-empty query parameters of a list request, or None when it is not a search."""
    if request.method != "GET" or not request.GET:
        return None
    if view_name not in conf.get("SEARCH_URL_NAMES") and not (
        kind == Event.API and view_name.endswith("-list")
    ):
        return None
    ignored = conf.get("IGNORE_PARAMS")
    terms = {}
    for key in request.GET:
        if key in ignored or key.startswith("utm_"):
            continue
        values = [value.strip() for value in request.GET.getlist(key) if value.strip()]
        if values:
            terms[key[:40]] = ", ".join(values)[:100]
            if len(terms) == 12:
                break
    return terms or None


def result_count(response):
    """The number of results a list response holds, when it says so without another query."""
    data = getattr(response, "data", None)  # Django REST framework
    if isinstance(data, dict) and isinstance(data.get("count"), int):
        return data["count"]
    if isinstance(data, list):
        return len(data)
    context = getattr(response, "context_data", None) or {}
    paginator = context.get("paginator")
    if paginator is not None and "count" in getattr(paginator, "__dict__", {}):
        return paginator.count
    objects = context.get("object_list")
    if isinstance(objects, (list, tuple)):
        return len(objects)
    if getattr(objects, "_result_cache", None) is not None:
        return len(objects._result_cache)
    return None


def download_format(request, match, disposition):
    kwargs = match.kwargs if match else {}
    value = kwargs.get("format") or request.GET.get("format") or request.GET.get("export_format")
    if not value:
        found = FILENAME.search(disposition)
        if found and "." in found.group(1):
            value = found.group(1).rsplit(".", 1)[1]
    return str(value or "").strip().lower()[:24]


def external_referrer(meta):
    referrer = meta.get("HTTP_REFERER", "")
    if not referrer:
        return ""
    try:
        host = (urlsplit(referrer).hostname or "").lower()
    except ValueError:
        return ""
    own = meta.get("HTTP_HOST", "").split(":")[0].lower()
    if not host or host == own:
        return ""
    return host.removeprefix("www.")[:100]


def signed_in_and_staff(request):
    user = getattr(request, "user", None)
    if user is None:
        return False, False
    # Do not load a session only to find the visitor anonymous
    if (
        getattr(user, "_wrapped", None) is empty
        and settings.SESSION_COOKIE_NAME not in request.COOKIES
    ):
        return False, False
    try:
        signed_in = bool(user.is_authenticated)
        return signed_in, signed_in and bool(user.is_staff)
    except DatabaseError:
        return False, False


def _save(fields):
    try:
        Event.objects.create(**fields)
    except Exception:  # noqa: BLE001 - analytics never breaks a response
        logger.warning("Could not record an analytics event", exc_info=True)


class AnalyticsMiddleware:
    """Put it first in MIDDLEWARE, so the duration covers the whole request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not conf.get("ENABLED") or request.method in SKIPPED_METHODS:
            return self.get_response(request)
        path = request.path
        if path.startswith(ignored_prefixes()) or STATIC_EXTENSIONS.search(path):
            return self.get_response(request)

        started = time.perf_counter()
        response = self.get_response(request)
        duration_ms = int((time.perf_counter() - started) * 1000)

        try:
            fields = self.event_fields(request, response, path, duration_ms)
        except Exception:  # noqa: BLE001
            logger.warning("Could not build an analytics event", exc_info=True)
            fields = None
        if fields is not None:
            closers = getattr(response, "_resource_closers", None)
            if closers is not None:
                # Written once the server has sent the response (HttpResponse.close)
                closers.append(lambda: _save(fields))
            else:
                _save(fields)
        return response

    def event_fields(self, request, response, path, duration_ms):
        match = getattr(request, "resolver_match", None)
        view_name = (match.view_name if match else "")[:100]
        if name_ignored(view_name):
            return None

        meta = request.META
        user_agent = meta.get("HTTP_USER_AGENT", "")
        agent, client = classify(user_agent[:512])
        if agent == Event.BOT and conf.get("BOTS") == "drop":
            return None

        content_type = response.get("Content-Type", "").split(";")[0].strip().lower()
        disposition = response.get("Content-Disposition", "")
        if disposition.lower().startswith("attachment"):
            kind = Event.DOWNLOAD
        elif path.startswith(API_PREFIX) and view_name not in API_DOC_VIEWS:
            kind = Event.API
        elif content_type.startswith("image/"):
            # Drawings and pictures that pages load are not visits
            return None
        elif content_type == "text/html":
            kind = Event.PAGE
        else:
            kind = Event.OTHER

        now = timezone.now()
        signed_in, staff = signed_in_and_staff(request)
        search = search_terms(request, view_name, kind)
        country = meta.get("HTTP_CF_IPCOUNTRY", "").upper()
        return {
            "created": now,
            "kind": kind,
            "method": request.method[:7],
            "view": view_name,
            "path": path[:200],
            "status": response.status_code,
            "duration_ms": duration_ms,
            "content_type": content_type[:60],
            "visitor": visitor_hash(client_ip(meta), user_agent, daily_salt(now.date())),
            "agent": agent,
            "client": client[:40],
            "signed_in": signed_in,
            "staff": staff,
            "referrer": external_referrer(meta) if kind == Event.PAGE else "",
            "country": country if COUNTRY.match(country) and country not in {"XX", "T1"} else "",
            "search": search,
            "result_count": result_count(response) if search is not None else None,
            "download_format": (
                download_format(request, match, disposition) if kind == Event.DOWNLOAD else ""
            ),
        }
