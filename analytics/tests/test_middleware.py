import datetime as dt
import hashlib
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from analytics import middleware
from analytics.agents import classify
from analytics.models import DailySalt, Event

CHROME = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
GOOGLEBOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"


@override_settings(
    ANALYTICS_ENABLED=True,
    ROOT_URLCONF="analytics.tests.urls",
    ANALYTICS_SEARCH_URL_NAMES=("kinetic-model-list",),
)
class RecordingTestBase(TestCase):
    def setUp(self):
        middleware.reset_caches()
        self.addCleanup(middleware.reset_caches)

    def get(self, path, ua=CHROME, ip="203.0.113.7", **extra):
        return self.client.get(path, HTTP_USER_AGENT=ua, REMOTE_ADDR=ip, **extra)

    def only_event(self):
        self.assertEqual(Event.objects.count(), 1)
        return Event.objects.get()


class RecordingTests(RecordingTestBase):
    def test_page_view(self):
        self.get("/species/12")
        event = self.only_event()
        self.assertEqual(event.kind, Event.PAGE)
        self.assertEqual(event.view, "species-detail")
        self.assertEqual(event.path, "/species/12")
        self.assertEqual(event.method, "GET")
        self.assertEqual(event.status, 200)
        self.assertEqual(event.content_type, "text/html")
        self.assertGreaterEqual(event.duration_ms, 0)
        self.assertEqual((event.agent, event.client), (Event.BROWSER, "Chrome"))
        self.assertFalse(event.signed_in)
        self.assertFalse(event.staff)
        self.assertIsNone(event.search)

    def test_not_found_has_no_view(self):
        self.get("/no/such/page")
        event = self.only_event()
        self.assertEqual((event.status, event.view, event.path), (404, "", "/no/such/page"))

    def test_server_error_is_recorded(self):
        self.client.raise_request_exception = False
        self.get("/broken/")
        self.assertEqual(self.only_event().status, 500)

    def test_signed_in_and_staff(self):
        user = User.objects.create_user("reader", password="pw-for-tests")
        self.client.force_login(user)
        self.get("/")
        event = self.only_event()
        self.assertTrue(event.signed_in)
        self.assertFalse(event.staff)

        Event.objects.all().delete()
        user.is_staff = True
        user.save()
        self.get("/")
        self.assertTrue(self.only_event().staff)

    def test_download_format_from_url(self):
        self.get("/kineticmodel/4/download/chemkin")
        event = self.only_event()
        self.assertEqual(
            (event.kind, event.view, event.download_format),
            (Event.DOWNLOAD, "kinetic-model-download", "chemkin"),
        )

    def test_download_format_from_query(self):
        self.get("/dataset/9/export/?format=csv")
        self.assertEqual(self.only_event().download_format, "csv")

    def test_download_format_from_file_name(self):
        self.get("/log/")
        event = self.only_event()
        self.assertEqual((event.kind, event.download_format), (Event.DOWNLOAD, "txt"))

    def test_api_request(self):
        self.get("/api/thing/7/", ua="python-requests/2.32.3")
        event = self.only_event()
        self.assertEqual(
            (event.kind, event.view, event.status), (Event.API, "api-thing-detail", 200)
        )
        self.assertEqual((event.agent, event.client), (Event.SCRIPT, "python-requests"))
        self.assertIsNone(event.search)

    def test_api_docs_page_is_a_page(self):
        self.get("/api/docs/")
        self.assertEqual(self.only_event().kind, Event.PAGE)

    def test_json_outside_the_api_is_other(self):
        self.get("/polled/")
        self.assertEqual(self.only_event().kind, Event.OTHER)

    def test_post_is_recorded(self):
        self.client.post("/", HTTP_USER_AGENT=CHROME)
        self.assertEqual(self.only_event().method, "POST")

    def test_external_referrer_keeps_only_the_host(self):
        self.get("/", HTTP_REFERER="https://www.google.com/search?q=private+words")
        self.assertEqual(self.only_event().referrer, "google.com")

    def test_own_site_referrer_is_blank(self):
        self.get("/", HTTP_REFERER="http://testserver/species/1", HTTP_HOST="testserver")
        self.assertEqual(self.only_event().referrer, "")

    def test_country_from_cloudflare(self):
        self.get("/", HTTP_CF_IPCOUNTRY="de")
        self.assertEqual(self.only_event().country, "DE")
        Event.objects.all().delete()
        self.get("/", HTTP_CF_IPCOUNTRY="XX")
        self.assertEqual(self.only_event().country, "")

    def test_disabled(self):
        with self.settings(ANALYTICS_ENABLED=False):
            self.get("/")
        self.assertEqual(Event.objects.count(), 0)

    def test_a_failed_insert_does_not_break_the_response(self):
        with mock.patch.object(Event.objects, "create", side_effect=RuntimeError("database down")):
            response = self.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Event.objects.count(), 0)


class SearchTests(RecordingTestBase):
    def setUp(self):
        super().setUp()
        for name in ("alice", "albert", "bob"):
            User.objects.create_user(name)

    def test_list_search_with_results(self):
        self.get("/people/?q=al&page=1&ordering=name&author=&utm_source=x")
        event = self.only_event()
        self.assertEqual(event.search, {"q": "al"})
        self.assertEqual(event.result_count, 2)

    def test_list_search_with_no_results(self):
        self.get("/people/?q=zzz")
        event = self.only_event()
        self.assertEqual(event.search, {"q": "zzz"})
        self.assertEqual(event.result_count, 0)

    def test_list_without_terms_is_not_a_search(self):
        self.get("/people/?page=2&q=")
        event = self.only_event()
        self.assertIsNone(event.search)
        self.assertIsNone(event.result_count)

    def test_page_not_in_search_names_is_not_a_search(self):
        self.get("/species/3?q=methane")
        self.assertIsNone(self.only_event().search)

    def test_api_list_search(self):
        self.get("/api/thing/?search=methane&page_size=10&doi=10.1000/X", ua="curl/8.7.1")
        event = self.only_event()
        self.assertEqual(event.search, {"search": "methane", "doi": "10.1000/X"})
        self.assertEqual(event.result_count, 3)
        self.assertEqual(event.client, "curl")

    def test_api_list_search_with_no_results(self):
        self.get("/api/thing/?search=nothing")
        self.assertEqual(self.only_event().result_count, 0)

    def test_search_values_are_cut(self):
        self.get("/people/?q=" + "x" * 500)
        self.assertEqual(len(self.only_event().search["q"]), 100)


class ExclusionTests(RecordingTestBase):
    def assertNothingRecorded(self):
        self.assertEqual(Event.objects.count(), 0)

    def test_static_files(self):
        self.get("/static/database/css/scientific.css")
        self.get("/media/models/file.txt")
        self.get("/anything/app.js")
        self.get("/fonts/inter.woff2")
        self.assertNothingRecorded()

    def test_admin(self):
        self.get("/admin/")
        self.get("/admin/login/")
        self.assertNothingRecorded()

    def test_health_checks_and_crawler_files(self):
        for path in (
            "/favicon.ico",
            "/robots.txt",
            "/health",
            "/healthz",
            "/.well-known/security.txt",
        ):
            self.get(path)
        self.assertNothingRecorded()

    def test_head_and_options(self):
        self.client.head("/", HTTP_USER_AGENT=CHROME)
        self.client.options("/", HTTP_USER_AGENT=CHROME)
        self.assertNothingRecorded()

    def test_ignored_url_names(self):
        self.get("/drawstructure/5")
        self.get("/importer/stats/")
        self.assertNothingRecorded()

    def test_dashboard_is_not_recorded(self):
        self.get("/analytics/")
        self.assertNothingRecorded()

    def test_images_are_not_page_views(self):
        self.get("/picture/5")
        self.assertNothingRecorded()

    def test_bots_are_labelled(self):
        self.get("/", ua=GOOGLEBOT)
        event = self.only_event()
        self.assertEqual((event.agent, event.client), (Event.BOT, "Googlebot"))

    def test_bots_can_be_dropped(self):
        with self.settings(ANALYTICS_BOTS="drop"):
            self.get("/", ua=GOOGLEBOT)
            self.get("/", ua="Mozilla/5.0 (compatible; GPTBot/1.2; +https://openai.com/gptbot)")
        self.assertNothingRecorded()


class VisitorHashTests(RecordingTestBase):
    def test_no_ip_address_or_user_agent_is_stored(self):
        self.get("/", ip="198.51.100.23", HTTP_X_FORWARDED_FOR="192.0.2.44, 10.0.0.1")
        event = self.only_event()
        values = [str(getattr(event, field.attname)) for field in Event._meta.fields]
        for secret in ("192.0.2.44", "198.51.100.23", "10.0.0.1", "Chrome/131", "Macintosh"):
            self.assertFalse(any(secret in value for value in values), secret)
        self.assertRegex(event.visitor, r"^[0-9a-f]{16}$")

    def test_hash_is_salted_with_the_day(self):
        self.get("/", HTTP_X_FORWARDED_FOR="192.0.2.44, 10.0.0.1")
        event = self.only_event()
        salt = DailySalt.objects.get(date=event.created.date()).salt
        self.assertEqual(len(salt), 64)
        expected = hashlib.sha256(f"{salt}|192.0.2.44|{CHROME}".encode()).hexdigest()[:16]
        self.assertEqual(event.visitor, expected)
        # Without the salt the hash is not the plain hash of the address
        self.assertNotEqual(
            event.visitor, hashlib.sha256(f"|192.0.2.44|{CHROME}".encode()).hexdigest()[:16]
        )

    def test_same_visitor_same_day(self):
        self.get("/", ip="192.0.2.1")
        self.get("/species/1", ip="192.0.2.1")
        self.get("/", ip="192.0.2.2")
        self.get("/", ip="192.0.2.1", ua=FIREFOX)
        visitors = list(Event.objects.order_by("id").values_list("visitor", flat=True))
        self.assertEqual(visitors[0], visitors[1])
        self.assertEqual(len(set(visitors)), 3)

    def test_the_salt_changes_with_the_day(self):
        today = dt.date(2026, 12, 1)
        first = middleware.daily_salt(today)
        second = middleware.daily_salt(today + dt.timedelta(days=1))
        self.assertNotEqual(first, second)
        self.assertNotEqual(
            middleware.visitor_hash("192.0.2.1", CHROME, first),
            middleware.visitor_hash("192.0.2.1", CHROME, second),
        )

    def test_workers_share_the_salt_of_the_day(self):
        day = dt.date(2026, 12, 2)
        salt = middleware.daily_salt(day)
        middleware.reset_caches()  # another worker process
        self.assertEqual(middleware.daily_salt(day), salt)
        self.assertEqual(DailySalt.objects.filter(date=day).count(), 1)

    def test_client_address_header_order(self):
        meta = {"REMOTE_ADDR": "127.0.0.1", "HTTP_X_FORWARDED_FOR": "192.0.2.9, 127.0.0.1"}
        self.assertEqual(middleware.client_ip(meta), "192.0.2.9")
        meta["HTTP_CF_CONNECTING_IP"] = "2001:db8::5"
        self.assertEqual(middleware.client_ip(meta), "2001:db8::5")
        self.assertEqual(middleware.client_ip({"REMOTE_ADDR": "192.0.2.3"}), "192.0.2.3")


class ClassifyTests(TestCase):
    def test_browsers(self):
        cases = {
            CHROME: "Chrome",
            FIREFOX: "Firefox",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/17.5 Safari/605.1.15": "Safari",
            CHROME + " Edg/131.0.0.0": "Edge",
            # Cubot is a phone maker, not a bot
            "Mozilla/5.0 (Linux; Android 12; CUBOT P80) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0 Mobile Safari/537.36": "Chrome",
        }
        for user_agent, family in cases.items():
            self.assertEqual(classify(user_agent), (Event.BROWSER, family), user_agent)

    def test_scripts(self):
        cases = {
            "python-requests/2.32.3": "python-requests",
            "curl/8.7.1": "curl",
            "Wget/1.21.4": "wget",
            "python-httpx/0.27.0": "python-httpx",
            "OpenAPI-Generator/1.0.0/python": "OpenAPI client",
            "PostmanRuntime/7.39.0": "Postman",
            "Python-urllib/3.11": "python-urllib",
            "something-custom/1.0": "Other",
        }
        for user_agent, family in cases.items():
            self.assertEqual(classify(user_agent), (Event.SCRIPT, family), user_agent)

    def test_bots(self):
        cases = {
            GOOGLEBOT: "Googlebot",
            "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)": "Bingbot",
            "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)": "GPTBot",
            "Mozilla/5.0 (compatible; AhrefsBot/7.0; +http://ahrefs.com/robot/)": "AhrefsBot",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/120.0 Safari/537.36": "Headless browser",
            "Mozilla/5.0+(compatible; UptimeRobot/2.0; http://www.uptimerobot.com/)": "Uptime monitor",
            "facebookexternalhit/1.1": "Facebook",
            "Mozilla/5.0 zgrab/0.x": "Scanner",
            "Scrapy/2.11 (+https://scrapy.org)": "Other bot",
        }
        for user_agent, family in cases.items():
            self.assertEqual(classify(user_agent), (Event.BOT, family), user_agent)

    def test_no_user_agent(self):
        self.assertEqual(classify(""), (Event.UNKNOWN, ""))
