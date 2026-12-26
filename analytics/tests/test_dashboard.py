import datetime as dt

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from analytics import charts, report
from analytics.models import DailySummary, Event
from analytics.views import _parse_range
from livequery.grants import readable

from .test_rollup import event


class AccessTests(TestCase):
    def setUp(self):
        self.url = reverse("analytics:dashboard")

    def test_anonymous_visitor_is_sent_to_sign_in(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/login/?next=/analytics/"))

    def test_signed_in_user_who_is_not_staff_is_refused(self):
        self.client.force_login(User.objects.create_user("reader"))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_staff_sees_the_dashboard(self):
        self.client.force_login(User.objects.create_user("curator", is_staff=True))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Site analytics")

    def test_nav_link_only_for_staff(self):
        self.client.force_login(User.objects.create_user("reader"))
        self.assertNotContains(self.client.get("/"), self.url)
        self.client.force_login(User.objects.create_user("curator", is_staff=True))
        self.assertContains(self.client.get(self.url), f'href="{self.url}"')

    def test_sql_console_cannot_read_the_analytics_tables(self):
        for table in (
            "analytics_event",
            "analytics_dailysalt",
            "analytics_dailysummary",
            "analytics_dailycount",
        ):
            self.assertFalse(readable(table), table)


class DashboardTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_user("curator", is_staff=True))
        self.today = timezone.now().date()

    def test_finished_days_are_rolled_up_and_today_is_live(self):
        yesterday = self.today - dt.timedelta(days=1)
        event(day=yesterday, visitor="a")
        event(
            day=yesterday,
            visitor="b",
            kind=Event.DOWNLOAD,
            view="kinetic-model-download",
            path="/kineticmodel/4/download/chemkin",
            download_format="chemkin",
        )
        now = timezone.now()
        Event.objects.create(
            created=now,
            kind=Event.PAGE,
            method="GET",
            view="kinetic-model-list",
            path="/kineticmodel_search/",
            status=200,
            duration_ms=5,
            visitor="c",
            agent=Event.BROWSER,
            client="Firefox",
            search={"q": "dimethyl ether"},
            result_count=0,
        )
        response = self.client.get(reverse("analytics:dashboard"), {"days": 7})
        self.assertEqual(response.status_code, 200)
        # Yesterday was rolled up by opening the page; today was not
        self.assertTrue(DailySummary.objects.filter(date=yesterday).exists())
        self.assertFalse(DailySummary.objects.filter(date=self.today).exists())
        totals = response.context["totals"]
        self.assertEqual((totals["page_views"], totals["downloads"], totals["searches"]), (2, 1, 1))
        self.assertEqual(totals["visitors"], 3)
        self.assertEqual(response.context["tops"]["search_empty"][0]["terms"], "q=dimethyl ether")
        self.assertContains(response, "dimethyl ether")
        self.assertContains(response, "/kineticmodel/4/download/chemkin")
        self.assertEqual(len(response.context["series"]), 7)

    def test_bots_and_staff_are_left_out(self):
        event(day=self.today, agent=Event.BOT, client="Googlebot")
        event(day=self.today, staff=True)
        totals = self.client.get(reverse("analytics:dashboard")).context["totals"]
        self.assertEqual(
            (totals["requests"], totals["bot_requests"], totals["staff_requests"]), (0, 1, 1)
        )

    def test_date_range(self):
        response = self.client.get(
            reverse("analytics:dashboard"), {"start": "2026-01-01", "end": "2026-01-10"}
        )
        self.assertEqual(response.context["start"], dt.date(2026, 1, 1))
        self.assertEqual(response.context["end"], dt.date(2026, 1, 10))
        self.assertEqual(len(response.context["series"]), 10)

    def test_bad_dates_fall_back_with_a_message(self):
        response = self.client.get(reverse("analytics:dashboard"), {"start": "yesterday"})
        self.assertContains(response, "Dates are YYYY-MM-DD.")
        self.assertEqual(response.context["end"], self.today)


class RangeTests(TestCase):
    today = dt.date(2026, 12, 26)

    def test_default_is_thirty_days(self):
        self.assertEqual(_parse_range({}, self.today), (dt.date(2026, 11, 27), self.today, 30, ""))

    def test_reversed_dates_are_swapped_and_future_is_cut(self):
        start, end, _, _ = _parse_range({"start": "2027-01-05", "end": "2026-12-01"}, self.today)
        self.assertEqual((start, end), (dt.date(2026, 12, 1), self.today))

    def test_long_ranges_are_cut(self):
        start, end, _, error = _parse_range(
            {"start": "2000-01-01", "end": "2026-12-26"}, self.today
        )
        self.assertEqual((end - start).days + 1, 3 * 366)
        self.assertTrue(error)


class ReportTests(TestCase):
    def test_download_rows_name_the_record(self):
        from database.models import KineticModel

        model = KineticModel.objects.create(model_name="Aramco 3.0")
        today = timezone.now().date()
        event(
            day=today,
            kind=Event.DOWNLOAD,
            view="kinetic-model-download",
            path=f"/kineticmodel/{model.pk}/download/chemkin",
            download_format="chemkin",
        )
        row = report.build(today, today, today=today)["tops"]["download"][0]
        self.assertEqual(row["label"], str(model))
        self.assertEqual((row["format"], row["count"]), ("chemkin", 1))

    def test_chart_draws_one_bar_per_day_and_weeks_for_long_ranges(self):
        start = dt.date(2026, 1, 1)
        series = [{"date": start + dt.timedelta(days=i), "page_views": i % 3} for i in range(30)]
        svg = str(charts.bar_chart(series, "page_views", "#000000", "Page views"))
        self.assertEqual(svg.count("<title>"), sum(1 for row in series if row["page_views"]))
        long = [{"date": start + dt.timedelta(days=i), "page_views": 1} for i in range(200)]
        # 1 Jan 2026 is a Thursday: a first week of 4 days, then 28 whole weeks
        self.assertEqual(len(charts.buckets(long, "page_views")), 29)
        self.assertEqual(sum(value for _, _, value in charts.buckets(long, "page_views")), 200)

    def test_nice_axis_maximum(self):
        self.assertEqual(
            [charts.nice_max(v) for v in (0, 1, 3, 7, 12, 260, 999)], [1, 1, 5, 10, 20, 500, 1000]
        )
