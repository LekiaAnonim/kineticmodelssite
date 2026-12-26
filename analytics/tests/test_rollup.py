import datetime as dt
import io
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from analytics import rollup, tasks
from analytics.models import DailyCount, DailySalt, DailySummary, Event

DAY = dt.date(2026, 11, 3)


def at(day, hour=12):
    return dt.datetime.combine(day, dt.time(hour), tzinfo=dt.timezone.utc)


def event(day=DAY, hour=12, **fields):
    values = {
        "created": at(day, hour),
        "kind": Event.PAGE,
        "method": "GET",
        "view": "species-detail",
        "path": "/species/1",
        "status": 200,
        "duration_ms": 10,
        "content_type": "text/html",
        "visitor": "v1",
        "agent": Event.BROWSER,
        "client": "Firefox",
    }
    values.update(fields)
    return Event.objects.create(**values)


class RollupDayTests(TestCase):
    def setUp(self):
        event(visitor="a", duration_ms=10, referrer="google.com", country="DE")
        event(visitor="a", duration_ms=30, path="/species/2")
        event(visitor="b", duration_ms=20, view="kinetic-model-detail", path="/kineticmodel/4")
        # Not page views: a redirect, a form post, a 404
        event(visitor="b", status=302)
        event(visitor="b", method="POST", view="source-create", path="/source/create/", status=302)
        event(visitor="c", view="", path="/wp-login.php", status=404)
        event(visitor="c", view="reaction-search", path="/reaction_search/", status=500)
        # Downloads
        event(
            visitor="a",
            kind=Event.DOWNLOAD,
            view="kinetic-model-download",
            path="/kineticmodel/4/download/chemkin",
            download_format="chemkin",
            content_type="application/zip",
        )
        event(
            visitor="d",
            kind=Event.DOWNLOAD,
            view="chemked_database:dataset-export",
            path="/chemked/dataset/9/export/",
            download_format="yaml",
        )
        # Searches, one with no results
        event(
            visitor="a",
            view="kinetic-model-list",
            path="/kineticmodel_search/",
            search={"q": "Methane  Flame"},
            result_count=12,
        )
        event(
            visitor="b",
            view="kinetic-model-list",
            path="/kineticmodel_search/",
            search={"q": "methane flame"},
            result_count=12,
        )
        event(
            visitor="b",
            view="kinetic-model-list",
            path="/kineticmodel_search/",
            search={"author": "Nobody"},
            result_count=0,
        )
        # API
        event(
            visitor="e",
            kind=Event.API,
            view="api-species-list",
            path="/api/species/",
            agent=Event.SCRIPT,
            client="python-requests",
            search={"search": "CH4"},
            result_count=0,
            content_type="application/json",
        )
        event(
            visitor="e",
            kind=Event.API,
            view="api-species-detail",
            path="/api/species/3/",
            agent=Event.SCRIPT,
            client="python-requests",
            status=404,
            content_type="application/json",
        )
        # Left out: bots and staff
        event(visitor="bot1", agent=Event.BOT, client="Googlebot")
        event(
            visitor="bot2",
            agent=Event.BOT,
            client="GPTBot",
            kind=Event.DOWNLOAD,
            download_format="zip",
        )
        event(visitor="staff", staff=True, signed_in=True)
        # Another day
        event(day=DAY + dt.timedelta(days=1), visitor="z")

    def test_summary(self):
        rollup.rollup_day(DAY)
        summary = DailySummary.objects.get(date=DAY)
        self.assertEqual(summary.requests, 14)
        self.assertEqual(summary.page_views, 6)  # 3 pages + 3 searches
        self.assertEqual(summary.visitors, 5)  # a, b, c, d, e
        self.assertEqual(summary.downloads, 2)
        self.assertEqual(summary.searches, 4)
        self.assertEqual(summary.empty_searches, 2)
        self.assertEqual(summary.api_requests, 2)
        self.assertEqual(summary.api_clients, 1)
        self.assertEqual(summary.not_found, 2)
        self.assertEqual(summary.server_errors, 1)
        self.assertEqual(summary.bot_requests, 2)
        self.assertEqual(summary.staff_requests, 1)

    def counts(self, metric):
        return {
            row.key: (row.count, row.visitors)
            for row in DailyCount.objects.filter(date=DAY, metric=metric)
        }

    def test_top_lists(self):
        rollup.rollup_day(DAY)
        self.assertEqual(self.counts("page")["species-detail"], (2, 1))
        self.assertEqual(self.counts("page_path")["/species/2"], (1, 1))
        self.assertEqual(
            self.counts("download"),
            {
                "/kineticmodel/4/download/chemkin\tchemkin\tkinetic-model-download": (1, 1),
                "/chemked/dataset/9/export/\tyaml\tchemked_database:dataset-export": (1, 1),
            },
        )
        self.assertEqual(self.counts("download_format"), {"chemkin": (1, 1), "yaml": (1, 1)})
        # Case and spaces are folded, so the two methane searches are one key
        self.assertEqual(self.counts("search")["kinetic-model-list\tq=methane flame"], (2, 2))
        self.assertEqual(
            set(self.counts("search_empty")),
            {"kinetic-model-list\tauthor=nobody", "api-species-list\tsearch=ch4"},
        )
        self.assertEqual(
            self.counts("api"), {"api-species-list": (1, 1), "api-species-detail": (1, 1)}
        )
        self.assertEqual(self.counts("api_status"), {"200": (1, 1), "404": (1, 1)})
        self.assertEqual(self.counts("api_client"), {"python-requests": (2, 1)})
        self.assertEqual(
            self.counts("not_found"), {"/wp-login.php": (1, 1), "/api/species/3/": (1, 1)}
        )
        self.assertEqual(self.counts("error"), {"reaction-search": (1, 1)})
        self.assertEqual(self.counts("action"), {"POST source-create": (1, 1)})
        self.assertEqual(self.counts("referrer"), {"google.com": (1, 1)})
        self.assertEqual(self.counts("country"), {"DE": (1, 1)})
        self.assertEqual(self.counts("bot"), {"Googlebot": (1, 1), "GPTBot": (1, 1)})
        # Staff and bots are in no other list
        self.assertEqual(self.counts("client"), {"Firefox": (12, 4), "python-requests": (2, 1)})

    def test_rollup_again_replaces_the_day(self):
        rollup.rollup_day(DAY)
        first = DailyCount.objects.filter(date=DAY).count()
        rollup.rollup_day(DAY)
        self.assertEqual(DailyCount.objects.filter(date=DAY).count(), first)
        self.assertEqual(DailySummary.objects.filter(date=DAY).count(), 1)

    @override_settings(ANALYTICS_ROLLUP_TOP=1)
    def test_long_lists_keep_their_top_keys(self):
        rollup.rollup_day(DAY)
        # kinetic-model-list (3 views) is kept; species-detail and kinetic-model-detail are summed
        self.assertEqual(self.counts("page"), {"kinetic-model-list": (3, 2), "(other)": (3, 2)})

    def test_pending_days(self):
        self.assertEqual(
            rollup.pending_days(today=DAY + dt.timedelta(days=5)), [DAY, DAY + dt.timedelta(days=1)]
        )
        # Today is never pending
        self.assertEqual(rollup.pending_days(today=DAY + dt.timedelta(days=1)), [DAY])
        rollup.rollup_day(DAY)
        self.assertEqual(
            rollup.pending_days(today=DAY + dt.timedelta(days=5)), [DAY + dt.timedelta(days=1)]
        )

    def test_rollup_pending(self):
        rolled = rollup.rollup_pending(today=DAY + dt.timedelta(days=2))
        self.assertEqual(rolled, [DAY, DAY + dt.timedelta(days=1)])
        self.assertEqual(DailySummary.objects.get(date=DAY + dt.timedelta(days=1)).page_views, 1)
        self.assertEqual(rollup.rollup_pending(today=DAY + dt.timedelta(days=2)), [])


@override_settings(ANALYTICS_RETENTION_DAYS=30, ANALYTICS_BOT_RETENTION_DAYS=7)
class PruneTests(TestCase):
    today = dt.date(2026, 12, 20)

    def test_old_events_are_deleted_after_the_rollup(self):
        old = event(day=self.today - dt.timedelta(days=31))
        kept = event(day=self.today - dt.timedelta(days=30))
        old_bot = event(day=self.today - dt.timedelta(days=8), agent=Event.BOT, client="Googlebot")
        new_bot = event(day=self.today - dt.timedelta(days=7), agent=Event.BOT, client="Googlebot")
        result = rollup.run(today=self.today)
        remaining = set(Event.objects.values_list("id", flat=True))
        self.assertNotIn(old.id, remaining)
        self.assertNotIn(old_bot.id, remaining)
        self.assertEqual(remaining, {kept.id, new_bot.id})
        self.assertEqual(result["deleted"]["events"] + result["deleted"]["bot_events"], 2)
        # The counts of the deleted days stay
        self.assertEqual(
            DailySummary.objects.get(date=self.today - dt.timedelta(days=31)).page_views, 1
        )
        self.assertEqual(
            DailySummary.objects.get(date=self.today - dt.timedelta(days=8)).bot_requests, 1
        )

    def test_events_of_days_not_rolled_up_are_kept(self):
        old = event(day=self.today - dt.timedelta(days=40))
        with mock.patch.object(rollup, "rollup_day", side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                rollup.run(today=self.today)
        rollup.prune(today=self.today)
        self.assertTrue(Event.objects.filter(id=old.id).exists())

    def test_past_salts_are_deleted(self):
        DailySalt.objects.create(date=self.today - dt.timedelta(days=1), salt="old")
        DailySalt.objects.create(date=self.today, salt="new")
        rollup.prune(today=self.today)
        self.assertEqual(list(DailySalt.objects.values_list("salt", flat=True)), ["new"])

    @override_settings(ANALYTICS_ROLLUP_RETENTION_DAYS=365)
    def test_rollups_can_have_a_limit(self):
        DailySummary.objects.create(date=self.today - dt.timedelta(days=366))
        DailySummary.objects.create(date=self.today - dt.timedelta(days=365))
        rollup.prune(today=self.today)
        self.assertEqual(DailySummary.objects.count(), 1)

    def test_rollups_are_kept_by_default(self):
        DailySummary.objects.create(date=self.today - dt.timedelta(days=3000))
        rollup.prune(today=self.today)
        self.assertEqual(DailySummary.objects.count(), 1)


class EntryPointTests(TestCase):
    def setUp(self):
        self.day = timezone.now().date() - dt.timedelta(days=2)
        event(day=self.day)

    def test_celery_task(self):
        result = tasks.rollup_and_prune.apply().get()
        self.assertIn(self.day.isoformat(), result["rolled_up"])
        self.assertTrue(DailySummary.objects.filter(date=self.day).exists())

    def test_beat_schedule(self):
        from django.conf import settings

        self.assertEqual(
            settings.CELERY_BEAT_SCHEDULE["analytics-rollup"]["task"], "analytics.rollup"
        )

    def test_command(self):
        out = io.StringIO()
        call_command("analytics_rollup", "--no-prune", stdout=out)
        self.assertIn("Rolled up 1 day(s)", out.getvalue())
        call_command("analytics_rollup", "--date", self.day.isoformat(), stdout=out)
        self.assertIn(f"{self.day}: 1 requests", out.getvalue())
