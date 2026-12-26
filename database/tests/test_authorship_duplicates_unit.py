"""A source names each author once.

Old imports left 12 sources with every author twice (migration 0025 removes the copies). The
unique constraint on (source, author) stops new copies; the importer and the source form add
an author to a source only once.
"""

import importlib
from unittest import mock

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from database import models as db
from database.forms import AuthorshipFormSet
from database.scripts import import_rmg_models as importer

remove_duplicates = importlib.import_module("database.migrations.0025_remove_duplicate_authorships")
CONSTRAINT = "unique_authorship_source_author"
CROSSREF_AUTHORS = [{"given": "E.M.", "family": "Fisher"}, {"given": "W.J.", "family": "Pitz"}]


def authors_of(source):
    return [(a.author.lastname, a.order) for a in source.authorship_set.select_related("author").order_by("order", "id")]


class RemoveDuplicateAuthorshipsTests(TestCase):
    """Migration 0025 on the rows the old importer left."""

    def setUp(self):
        # The rows were stored before the constraint; drop it for this test (rolled back after)
        constraint = next(c for c in db.Authorship._meta.constraints if c.name == CONSTRAINT)
        with connection.schema_editor() as editor:
            editor.remove_constraint(db.Authorship, constraint)
        self.source = db.Source.objects.create(doi="10.1016/S0082-0784(00)80555-X", source_title="n-heptane")
        self.other = db.Source.objects.create(doi="10.1002/kin.20603", source_title="other")
        names = ["Fisher", "Pitz", "Curran", "Westbrook"]
        self.authors = [db.Author.objects.create(firstname="A.", lastname=name) for name in names]
        # The whole list twice, with the same orders, as on the site
        for _ in range(2):
            for order, author in enumerate(self.authors):
                db.Authorship.objects.create(source=self.source, author=author, order=order)
        for order, author in enumerate(self.authors[:2]):
            db.Authorship.objects.create(source=self.other, author=author, order=order)

    def test_each_author_is_kept_once_in_order(self):
        remove_duplicates.remove_duplicate_authorships(apps, None)

        self.assertEqual(authors_of(self.source), [("Fisher", 0), ("Pitz", 1), ("Curran", 2), ("Westbrook", 3)])
        self.assertEqual(authors_of(self.other), [("Fisher", 0), ("Pitz", 1)])
        self.assertEqual(db.Authorship.objects.count(), 6)

    def test_the_first_row_is_kept(self):
        first_ids = list(
            db.Authorship.objects.filter(source=self.source).order_by("id").values_list("id", flat=True)[:4]
        )

        remove_duplicates.remove_duplicate_authorships(apps, None)

        self.assertEqual(
            sorted(db.Authorship.objects.filter(source=self.source).values_list("id", flat=True)), first_ids
        )

    def test_an_author_keeps_the_first_place(self):
        # Fisher listed again at the end: he stays first
        db.Authorship.objects.create(source=self.other, author=self.authors[0], order=5)

        remove_duplicates.remove_duplicate_authorships(apps, None)

        self.assertEqual(authors_of(self.other), [("Fisher", 0), ("Pitz", 1)])


class AuthorshipConstraintTests(TestCase):
    def test_second_authorship_of_an_author_is_refused(self):
        source = db.Source.objects.create(doi="10.1/a")
        author = db.Author.objects.create(firstname="W.J.", lastname="Pitz")
        db.Authorship.objects.create(source=source, author=author, order=0)

        with self.assertRaises(IntegrityError), transaction.atomic():
            db.Authorship.objects.create(source=source, author=author, order=1)


class ImporterAuthorshipTests(TestCase):
    def setUp(self):
        self.source = db.Source.objects.create(doi="10.1016/S0082-0784(00)80555-X")

    def test_authors_added_twice_are_stored_once(self):
        importer.create_and_save_authorships(self.source, CROSSREF_AUTHORS, db)
        importer.create_and_save_authorships(self.source, CROSSREF_AUTHORS, db)

        self.assertEqual(authors_of(self.source), [("Fisher", 0), ("Pitz", 1)])
        self.assertEqual(db.Author.objects.count(), 2)

    def test_author_listed_twice_by_crossref_keeps_the_first_place(self):
        importer.create_and_save_authorships(self.source, CROSSREF_AUTHORS + CROSSREF_AUTHORS[:1], db)

        self.assertEqual(authors_of(self.source), [("Fisher", 0), ("Pitz", 1)])

    def test_second_model_of_a_source_adds_no_authors(self):
        doi = "10.1016/j.proci.2010.05.027"
        crossref = mock.Mock()
        crossref.works.return_value = {"message": {"author": CROSSREF_AUTHORS, "title": ["n-heptane"]}}
        with mock.patch.object(importer.habanero, "Crossref", return_value=crossref), \
                mock.patch.object(importer, "get_doi", return_value=doi):
            first = db.KineticModel.objects.create(model_name="first")
            # The same model imported twice, then a second model of the same paper
            for kinetic_model in (first, first, db.KineticModel.objects.create(model_name="second")):
                importer.import_source("source.txt", kinetic_model, db)

        source = db.Source.objects.get(doi=doi)
        self.assertEqual(source.kineticmodel_set.count(), 2)
        self.assertEqual(authors_of(source), [("Fisher", 0), ("Pitz", 1)])


@override_settings(SITE_REQUIRE_LOGIN=False)
class AuthorshipFormSetTests(TestCase):
    def setUp(self):
        self.source = db.Source.objects.create(doi="10.1/b", source_title="b")
        self.pitz = db.Author.objects.create(firstname="W.J.", lastname="Pitz")
        self.curran = db.Author.objects.create(firstname="H.J.", lastname="Curran")

    def formset(self, *rows):
        data = {
            "authorship_set-TOTAL_FORMS": str(len(rows)),
            "authorship_set-INITIAL_FORMS": "0",
            "authorship_set-MIN_NUM_FORMS": "0",
            "authorship_set-MAX_NUM_FORMS": "1000",
        }
        for index, row in enumerate(rows):
            for key, value in row.items():
                data[f"authorship_set-{index}-{key}"] = value
        return AuthorshipFormSet(data, instance=self.source)

    def test_distinct_authors_are_valid(self):
        formset = self.formset({"author": self.pitz.pk, "order": 1}, {"author": self.curran.pk, "order": 2})

        self.assertTrue(formset.is_valid(), formset.errors)

    def test_same_author_chosen_twice_is_an_error(self):
        formset = self.formset({"author": self.pitz.pk, "order": 1}, {"author": self.pitz.pk, "order": 2})

        self.assertFalse(formset.is_valid())

    def test_typed_name_of_a_chosen_author_is_an_error(self):
        formset = self.formset(
            {"author": self.pitz.pk, "order": 1},
            {"author_firstname": "W.J.", "author_lastname": "Pitz", "order": 2},
        )

        self.assertFalse(formset.is_valid())
        self.assertIn("listed twice", str(formset.non_form_errors()))

    def test_same_new_name_typed_twice_is_an_error(self):
        formset = self.formset(
            {"author_firstname": "C.K.", "author_lastname": "Westbrook", "order": 1},
            {"author_firstname": "C.K.", "author_lastname": "Westbrook", "order": 2},
        )

        self.assertFalse(formset.is_valid())

    def test_source_page_shows_the_error_instead_of_failing(self):
        user = get_user_model().objects.create_user("editor", password="x")
        self.client.force_login(user)
        data = {
            "doi": self.source.doi, "source_title": "b",
            "authorship_set-TOTAL_FORMS": "2", "authorship_set-INITIAL_FORMS": "0",
            "authorship_set-MIN_NUM_FORMS": "0", "authorship_set-MAX_NUM_FORMS": "1000",
            "authorship_set-0-author": self.pitz.pk, "authorship_set-0-order": "1",
            "authorship_set-1-author_firstname": "W.J.", "authorship_set-1-author_lastname": "Pitz",
            "authorship_set-1-order": "2",
        }

        response = self.client.post(reverse("source-update", args=[self.source.pk]), data)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "listed twice")
        self.assertEqual(self.source.authorship_set.count(), 0)
