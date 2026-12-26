"""
References are stored as plain text: sync_chemked replaces HTML character references
("Energy &amp; Fuels") with their characters, and migration 0038 does the same to stored rows.
"""

import importlib

import yaml
from django.apps import apps
from django.test import SimpleTestCase, TestCase

from .management.commands.sync_chemked import plain_text, store_chemked_data
from .models import DatasetReferenceAuthor, ExperimentDataset, FileAuthor, ReferenceAuthor
from .test_ingest import SPECIATION_FILE

unescape_migration = importlib.import_module("chemked_database.migrations.0038_unescape_reference_text")


def store(path, **reference):
    """Store the speciation test file at *path*, with *reference* keys replaced."""
    document = yaml.safe_load(SPECIATION_FILE)
    document["reference"].update(reference)
    return store_chemked_data(document, path, lambda message: None)


class PlainTextTests(SimpleTestCase):
    def test_character_references_become_characters(self):
        for text, expected in [
            ("Energy &amp; Fuels", "Energy & Fuels"),
            ("Industrial &amp; Engineering Chemistry Research", "Industrial & Engineering Chemistry Research"),
            ("J. M&uuml;ller", "J. M\u00fcller"),
            ("A. O&#39;Brien", "A. O'Brien"),
            ("A. O&#x27;Brien", "A. O'Brien"),
            ("&lt;table 2&gt;", "<table 2>"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(plain_text(text), expected)

    def test_other_ampersands_stay(self):
        for text in ("Energy & Fuels", "AT&T", "R&D &copy2010", "a &amp b", "Smith &", ""):
            with self.subTest(text=text):
                self.assertEqual(plain_text(text), text)

    def test_none_and_numbers(self):
        self.assertEqual(plain_text(None), "")
        self.assertEqual(plain_text(1234), "1234")


class StoredReferenceTests(TestCase):
    def test_reference_is_stored_as_plain_text(self):
        dataset = store(
            "Entities_2009_jsr.yaml",
            journal="Energy &amp; Fuels",
            detail="Fig. 3 &lt;as published&gt;",
            pages="1&#8211;9",
            authors=[{"name": "J. M&uuml;ller"}, {"name": "T. Le Cong"}],
        )

        dataset.refresh_from_db()
        self.assertEqual(dataset.reference_journal, "Energy & Fuels")
        self.assertEqual(dataset.reference_detail, "Fig. 3 <as published>")
        self.assertEqual(dataset.reference_pages, "1\u20139")
        self.assertEqual(
            [author.name for author in dataset.ordered_reference_authors()], ["J. M\u00fcller", "T. Le Cong"]
        )

    def test_escaped_and_plain_author_are_one_row(self):
        store("Plain_2009_jsr.yaml", authors=[{"name": "J. M\u00fcller"}])
        store("Escaped_2009_jsr.yaml", authors=[{"name": "J. M&uuml;ller"}])

        self.assertEqual(ReferenceAuthor.objects.filter(name="J. M\u00fcller").count(), 1)
        self.assertFalse(ReferenceAuthor.objects.filter(name__contains="&").exists())

    def test_file_authors_are_plain_text(self):
        document = yaml.safe_load(SPECIATION_FILE)
        document["file-authors"] = [{"name": "A. O&#39;Brien"}]
        dataset = store_chemked_data(document, "File_author_2009_jsr.yaml", lambda message: None)

        self.assertEqual([author.name for author in dataset.ordered_file_authors()], ["A. O'Brien"])


class UnescapeMigrationTests(TestCase):
    """Migration 0038 on rows stored before the importer wrote plain text."""

    def setUp(self):
        self.escaped = store("Ding_2021_jsr.yaml", authors=[{"name": "T. Le Cong"}])
        self.plain = store("Cong_2009_jsr.yaml", authors=[{"name": "T. Le Cong"}])
        ExperimentDataset.objects.filter(pk=self.escaped.pk).update(
            reference_journal="Energy &amp; Fuels",
            reference_detail="Table 2 &amp; Fig. 3",
            reference_doi="10.1002/(SICI)1097-4601(1999)31:3&lt;215::AID-KIN6&gt;3.0.CO;2-M",
        )

    def migrate(self):
        unescape_migration.unescape_reference_text(apps, None)

    def test_dataset_references_become_plain_text(self):
        self.migrate()

        self.escaped.refresh_from_db()
        self.assertEqual(self.escaped.reference_journal, "Energy & Fuels")
        self.assertEqual(self.escaped.reference_detail, "Table 2 & Fig. 3")
        self.assertEqual(self.escaped.reference_doi, "10.1002/(SICI)1097-4601(1999)31:3<215::AID-KIN6>3.0.CO;2-M")
        self.assertFalse(ExperimentDataset.objects.filter(reference_journal__contains="&amp;").exists())

    def test_author_name_is_rewritten(self):
        author = ReferenceAuthor.objects.create(name="J. M&uuml;ller")
        DatasetReferenceAuthor.objects.create(dataset=self.escaped, author=author, position=1)

        self.migrate()

        author.refresh_from_db()
        self.assertEqual(author.name, "J. M\u00fcller")

    def test_escaped_author_merges_into_plain_row(self):
        plain = ReferenceAuthor.objects.create(name="J. M\u00fcller")
        escaped = ReferenceAuthor.objects.create(name="J. M&uuml;ller")
        # The escaped dataset names the escaped row; the plain dataset names both
        DatasetReferenceAuthor.objects.create(dataset=self.escaped, author=escaped, position=1)
        DatasetReferenceAuthor.objects.create(dataset=self.plain, author=plain, position=1)
        DatasetReferenceAuthor.objects.create(dataset=self.plain, author=escaped, position=2)

        self.migrate()

        self.assertFalse(ReferenceAuthor.objects.filter(pk=escaped.pk).exists())
        self.assertEqual(
            [a.name for a in self.escaped.ordered_reference_authors()], ["T. Le Cong", "J. M\u00fcller"]
        )
        self.assertEqual(
            [a.name for a in self.plain.ordered_reference_authors()], ["T. Le Cong", "J. M\u00fcller"]
        )

    def test_file_author_names_are_rewritten(self):
        FileAuthor.objects.create(name="A. O&#39;Brien")

        self.migrate()

        self.assertTrue(FileAuthor.objects.filter(name="A. O'Brien").exists())
        self.assertFalse(FileAuthor.objects.filter(name__contains="&#").exists())

    def test_plain_rows_are_unchanged(self):
        before = ExperimentDataset.objects.filter(pk=self.plain.pk).values(*unescape_migration.REFERENCE_FIELDS).get()

        self.migrate()

        after = ExperimentDataset.objects.filter(pk=self.plain.pk).values(*unescape_migration.REFERENCE_FIELDS).get()
        self.assertEqual(before, after)
        self.assertEqual(after["reference_journal"], "Energy & Fuels")
