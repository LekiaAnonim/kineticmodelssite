from celery import shared_task

from . import rollup


@shared_task(name="analytics.rollup")
def rollup_and_prune():
    """Nightly (CELERY_BEAT_SCHEDULE): roll up the finished days and delete old raw events."""
    return rollup.run()
