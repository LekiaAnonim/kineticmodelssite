"""The kinetic model page reads the source's authors in one query, however many there are.

The page shows source.author_line twice. Without the prefetch in KineticModelDetail.get_queryset
each use read the authorships and then each author (a model with 17 authors made 34 author
queries), and the view read the model a second time.
"""

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from database import models

LASTNAMES = ["Fisher", "Pitz", "Curran", "Westbrook", "Burke", "Klippenstein", "Glarborg", "Miller",
             "Bowman", "Hanson", "Davidson", "Wang", "Law", "Ju", "Egolfopoulos", "Sung", "Yang"]
# The queries of the page for a model with a source and no chemistry
PAGE_QUERIES = 13


def model_with_authors(name, count):
    source = models.Source.objects.create(doi=f"10.1/{name}", source_title=name)
    for order, lastname in enumerate(LASTNAMES[:count]):
        author, _ = models.Author.objects.get_or_create(firstname="A.", lastname=lastname)
        models.Authorship.objects.create(source=source, author=author, order=order)
    return models.KineticModel.objects.create(model_name=name, source=source)


@override_settings(SITE_REQUIRE_LOGIN=False)
class KineticModelDetailQueryTests(TestCase):
    def queries_of_page(self, kinetic_model):
        url = reverse("kinetic-model-detail", args=[kinetic_model.pk])
        # A first request fills the caches the page keeps between requests
        self.client.get(url)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return queries

    def test_authors_add_no_queries(self):
        one = self.queries_of_page(model_with_authors("one", 1))
        many = self.queries_of_page(model_with_authors("many", 17))

        self.assertEqual(len(many), len(one))
        author_queries = [q["sql"] for q in many if '"database_author"' in q["sql"]]
        # One query: the authorships joined with their authors
        self.assertEqual(len(author_queries), 1, author_queries)

    def test_query_count_is_pinned(self):
        kinetic_model = model_with_authors("pinned", 3)
        url = reverse("kinetic-model-detail", args=[kinetic_model.pk])
        self.client.get(url)

        with self.assertNumQueries(PAGE_QUERIES):
            self.client.get(url)

    def test_model_is_read_once(self):
        queries = self.queries_of_page(model_with_authors("once", 2))

        model_reads = [q["sql"] for q in queries if q["sql"].startswith('SELECT "database_kineticmodel"."id"')]
        self.assertEqual(len(model_reads), 1, model_reads)

    def test_authors_are_shown_in_order(self):
        kinetic_model = model_with_authors("ordered", 3)

        response = self.client.get(reverse("kinetic-model-detail", args=[kinetic_model.pk]))

        self.assertContains(response, "Fisher, A.; Pitz, A.; Curran, A.")
