import datetime as dt

from django.core.management.base import BaseCommand, CommandError

from analytics import rollup


class Command(BaseCommand):
    help = (
        "Roll up the analytics events of every finished day that is not rolled up yet, then delete "
        "raw events past ANALYTICS_RETENTION_DAYS. Celery Beat runs this every night."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            action="append",
            default=[],
            metavar="YYYY-MM-DD",
            help="Roll up this day again (repeatable). Its raw events must still exist.",
        )
        parser.add_argument("--no-prune", action="store_true", help="Do not delete old events.")

    def handle(self, *args, **options):
        days = []
        for value in options["date"]:
            try:
                days.append(dt.date.fromisoformat(value))
            except ValueError as exc:
                raise CommandError(f"Not a date: {value}") from exc
        for day in days:
            totals = rollup.rollup_day(day)
            self.stdout.write(f"{day}: {totals.summary_values()['requests']} requests")
        rolled = rollup.rollup_pending()
        self.stdout.write(
            f"Rolled up {len(rolled)} day(s)" + (f": {rolled[0]} to {rolled[-1]}" if rolled else "")
        )
        if not options["no_prune"]:
            deleted = rollup.prune()
            self.stdout.write(
                "Deleted " + ", ".join(f"{count} {name}" for name, count in deleted.items())
            )
