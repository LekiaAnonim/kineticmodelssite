"""Finding experimental datasets by author, DOI and publication, the publication pages of
experiments, their links to kinetic-model sources, and the dataset preview.

A ChemKED reference has no title, so a publication is its DOI, or, without one, its year and
citation (first author, journal, volume, pages).
"""
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from database.models import Author, Authorship, KineticModel, Source

from . import references
from .models import (
    Apparatus, ApparatusKind, CommonProperties, Composition, CompositionSpecies, ExperimentDatapoint,
    ExperimentDataset, ExperimentType, IgnitionDelayDatapoint, ReferenceAuthor,
)

XHR = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
SICI = "10.1002/(SICI)1097-4601(1996)28:10%3C773::AID-KIN8%3E3.0.CO;2-K"


def dataset(path, authors=(), year=2015, doi="", journal="", volume=None, pages="",
            experiment_type=ExperimentType.IGNITION_DELAY, apparatus=None, points=(), species=()):
    """A dataset with its reference authors (names as the file gives them) and datapoints (T, P, phi)."""
    record = ExperimentDataset.objects.create(
        chemked_file_path=path, experiment_type=experiment_type, reference_year=year, reference_doi=doi,
        reference_journal=journal, reference_volume=volume, reference_pages=pages, apparatus=apparatus)
    record.set_reference_authors([ReferenceAuthor.objects.get_or_create(name=name, orcid="")[0] for name in authors])
    for temperature, pressure, phi in points:
        point = ExperimentDatapoint.objects.create(dataset=record, temperature=temperature, pressure=pressure,
                                                  equivalence_ratio=phi)
        if experiment_type == ExperimentType.IGNITION_DELAY:
            IgnitionDelayDatapoint.objects.create(datapoint=point, ignition_delay=1e-3 * temperature / 1000)
    if species:
        composition = Composition.objects.create(kind="mole fraction")
        for name, amount in species:
            CompositionSpecies.objects.create(composition=composition, species_name=name, amount=amount)
        CommonProperties.objects.create(dataset=record, composition=composition)
    return record


class DatasetSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        tube = Apparatus.objects.create(kind=ApparatusKind.SHOCK_TUBE, institution="NUI Galway")
        cls.heptane = dataset(
            "n-heptane/Burke_2015/st_1.yaml", ["Burke, Sin{\\'{e}}ad M", "Burke, Ultan", "Curran, Henry J"],
            doi="10.1016/J.COMBUSTFLAME.2015.03.001", journal="Combustion and Flame", apparatus=tube,
            points=[(800, 2e6, 1.0)], species=[("nC7H16", 0.01), ("O2", 0.11), ("N2", 0.88)])
        cls.heptane2 = dataset(
            "n-heptane/Burke_2015/st_2.yaml", ["S. M. Burke", "U. Burke", "H. J. Curran"],
            doi="https://doi.org/10.1016/j.combustflame.2015.03.001", journal="Combustion and Flame",
            points=[(900, 4e6, 0.5)])
        cls.hydrogen = dataset("hydrogen/Burke_2012/st.yaml", ["Michael P. Burke", "F. L. Dryer"], year=2012,
                               doi="10.1002/kin.20603", journal="Int J Chem Kinet", species=[("H2", 0.02)])
        cls.sici = dataset("methane/Old_1996/st.yaml", ["G. Old"], year=1996, doi=SICI, journal="Energy &amp; Fuels")
        cls.report = dataset("hydrogen/Snyder_1965/st.yaml", ["A D Snyder", "J Robertson"], year=1965,
                             journal="Technical report AFAPL-TR-65-93")

    def files(self, **params):
        response = self.client.get(reverse("chemked_database:dataset-list"), params)
        self.assertEqual(response.status_code, 200)
        return sorted(record.chemked_file_path for record in response.context["datasets"])

    def test_author_in_any_form(self):
        both = ["n-heptane/Burke_2015/st_1.yaml", "n-heptane/Burke_2015/st_2.yaml"]
        for query in ("S. M. Burke", "Burke, S.", "Sinead Burke", "Burke, Sinéad M."):
            with self.subTest(query=query):
                self.assertEqual(self.files(q=query), both)
                self.assertEqual(self.files(author=query), both)
        self.assertEqual(self.files(author="Burke"), sorted(both + ["hydrogen/Burke_2012/st.yaml"]))
        self.assertEqual(self.files(author="Snyder, A. D."), ["hydrogen/Snyder_1965/st.yaml"])

    def test_each_dataset_once_when_two_of_its_authors_match(self):
        response = self.client.get(reverse("chemked_database:dataset-list"), {"author": "Burke"})
        self.assertEqual(response.context["page_obj"].paginator.count, 3)

    def test_doi_bare_as_a_link_and_in_any_case(self):
        both = ["n-heptane/Burke_2015/st_1.yaml", "n-heptane/Burke_2015/st_2.yaml"]
        for query in ("10.1016/j.combustflame.2015.03.001", "HTTPS://DOI.ORG/10.1016/J.COMBUSTFLAME.2015.03.001",
                      "doi:10.1016/j.combustflame.2015.03.001"):
            with self.subTest(query=query):
                self.assertEqual(self.files(q=query), both)
                self.assertEqual(self.files(reference_doi=query), both)
        # A stored URL-encoded DOI is found by the DOI as written and as encoded
        for query in ("https://doi.org/10.1002/(SICI)1097-4601(1996)28:10<773::AID-KIN8>3.0.CO;2-K", SICI):
            self.assertEqual(self.files(q=query), ["methane/Old_1996/st.yaml"])
        self.assertEqual(self.files(reference_doi="combustflame"), both)

    def test_publication_journal_and_year(self):
        self.assertEqual(self.files(q="Chem Kinet"), ["hydrogen/Burke_2012/st.yaml"])
        self.assertEqual(self.files(q="1965"), ["hydrogen/Snyder_1965/st.yaml"])
        self.assertEqual(self.files(publication="AFAPL"), ["hydrogen/Snyder_1965/st.yaml"])
        self.assertEqual(self.files(publication="Energy & Fuels"), ["methane/Old_1996/st.yaml"])

    def test_the_title_of_a_source_with_the_same_doi(self):
        Source.objects.create(source_title="An updated study of n-heptane oxidation",
                              doi="10.1016/j.combustflame.2015.03.001")
        self.assertEqual(self.files(publication="n-heptane oxidation"),
                         ["n-heptane/Burke_2015/st_1.yaml", "n-heptane/Burke_2015/st_2.yaml"])

    def test_species_institution_and_path(self):
        self.assertEqual(self.files(q="nC7H16"), ["n-heptane/Burke_2015/st_1.yaml"])
        self.assertEqual(self.files(species="H2"), ["hydrogen/Burke_2012/st.yaml"])
        self.assertEqual(self.files(q="Galway"), ["n-heptane/Burke_2015/st_1.yaml"])
        self.assertEqual(self.files(q="Snyder_1965"), ["hydrogen/Snyder_1965/st.yaml"])

    def test_the_rows_link_to_their_publication_and_preview(self):
        response = self.client.get(reverse("chemked_database:dataset-list"), {"q": "Burke"})
        self.assertContains(response, reverse("chemked_database:publication-doi",
                                              kwargs={"doi": "10.1016/j.combustflame.2015.03.001"}))
        self.assertContains(response, f'data-preview-url="{reverse("chemked_database:dataset-preview", args=[self.heptane.pk])}"')
        self.assertContains(response, "Burke et al. · Combustion and Flame (2015)")
        self.assertContains(response, "Burke and Dryer · Int J Chem Kinet (2012)")
        # The filter's AJAX request gets the rows alone, with the same links
        partial = self.client.get(reverse("chemked_database:dataset-list"), {"q": "Burke"}, **XHR)
        self.assertTemplateUsed(partial, "chemked_database/partials/dataset_table.html")
        self.assertContains(partial, "data-preview-url")

    def test_the_list_takes_the_same_queries_for_more_rows(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.client.get(reverse("chemked_database:dataset-list"), {"q": "Burke"})
            return len(queries)

        before = count()
        for index in range(5):
            dataset(f"extra/Burke_{index}.yaml", ["S. Burke", f"Other {index}"], doi=f"10.1000/extra.{index}")
        self.assertEqual(count(), before)

    def test_api_filters(self):
        client = APIClient()

        def files(**params):
            response = client.get("/api/experiment-dataset/", params)
            self.assertEqual(response.status_code, 200)
            return sorted(row["chemked_file_path"] for row in response.json()["results"])

        self.assertEqual(files(author="Burke, S. M."), ["n-heptane/Burke_2015/st_1.yaml", "n-heptane/Burke_2015/st_2.yaml"])
        self.assertEqual(files(author="Burke", doi="10.1002/KIN.20603"), ["hydrogen/Burke_2012/st.yaml"])
        self.assertEqual(files(doi="https://doi.org/10.1016/j.combustflame.2015.03.001"),
                         ["n-heptane/Burke_2015/st_1.yaml", "n-heptane/Burke_2015/st_2.yaml"])
        self.assertEqual(files(publication="AFAPL"), ["hydrogen/Snyder_1965/st.yaml"])


class PublicationPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = dataset("h2/Mueller_1999/fr_1.yaml", ["M A Mueller", "R A Yetter", "F L Dryer"], year=1999,
                        journal="Int J Chem Kinet", volume=31, pages="705-724", points=[(800, 1e6, 1.0)])
        cls.b = dataset("h2/Mueller_1999/fr_2.yaml", ["M A Mueller", "R A Yetter", "F L Dryer"], year=1999,
                        journal="Int J Chem Kinet", volume=31, pages="705-724", points=[(900, 3e6, 0.5)])
        # Same year, other paper with no DOI
        cls.other = dataset("h2/Held_1999/fr.yaml", ["T J Held"], year=1999)
        cls.doi_a = dataset("c7/Burke_2015/st_1.yaml", ["S. M. Burke", "H. J. Curran"],
                            doi="10.1016/J.COMBUSTFLAME.2015.03.001", journal="Combustion and Flame",
                            points=[(700, 1e6, 1.0), (1200, 5e6, 2.0)])
        cls.doi_b = dataset("c7/Burke_2015/st_2.yaml", ["S. M. Burke", "H. J. Curran"],
                            doi="https://doi.org/10.1016/j.combustflame.2015.03.001", journal="Combustion and Flame",
                            experiment_type=ExperimentType.LAMINAR_BURNING_VELOCITY)

    def doi_url(self, doi="10.1016/j.combustflame.2015.03.001"):
        return reverse("chemked_database:publication-doi", kwargs={"doi": doi})

    def test_a_doi_page_lists_the_datasets_of_the_doi_in_any_form(self):
        response = self.client.get(self.doi_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual([d.pk for d in response.context["datasets"]], [self.doi_a.pk, self.doi_b.pk])
        self.assertEqual(response.context["datapoint_total"], 2)
        self.assertEqual(response.context["ranges"]["min_temp"], 700)
        self.assertContains(response, "S. M. Burke; H. J. Curran")
        self.assertContains(response, "https://doi.org/10.1016/j.combustflame.2015.03.001")
        self.assertContains(response, f'data-preview-url="{reverse("chemked_database:dataset-preview", args=[self.doi_a.pk])}"')

    def test_one_address_per_doi(self):
        response = self.client.get(self.doi_url("10.1016/J.Combustflame.2015.03.001"))
        self.assertRedirects(response, self.doi_url(), status_code=301)
        self.assertEqual(self.client.get(self.doi_url("10.9999/nothing")).status_code, 404)
        self.assertEqual(self.client.get(self.doi_url("not-a-doi")).status_code, 404)

    def test_a_reference_with_no_doi_is_keyed_on_year_and_citation(self):
        publication = references.publication_of(self.a)
        self.assertEqual(publication.slug, "mueller-int-j-chem-kinet-31-705-724")
        self.assertEqual(publication.url, "/chemked/publications/1999/mueller-int-j-chem-kinet-31-705-724/")
        response = self.client.get(publication.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([d.pk for d in response.context["datasets"]], [self.a.pk, self.b.pk])
        self.assertContains(response, "Int J Chem Kinet, 31, 705-724 (1999)")
        self.assertContains(response, "This reference gives no DOI")
        self.assertEqual(self.client.get("/chemked/publications/1999/nothing-here/").status_code, 404)
        self.assertEqual(self.client.get("/chemked/publications/2000/mueller-int-j-chem-kinet-31-705-724/").status_code, 404)

    def test_the_dataset_page_links_to_its_publication(self):
        response = self.client.get(reverse("chemked_database:dataset-detail", args=[self.doi_b.pk]))
        self.assertContains(response, f'<a href="{self.doi_url()}">All 2 datasets from this publication →</a>', html=True)
        response = self.client.get(reverse("chemked_database:dataset-detail", args=[self.other.pk]))
        self.assertContains(response, '<a href="/chemked/publications/1999/held/">Publication page →</a>', html=True)

    def test_the_index_groups_datasets_by_publication(self):
        response = self.client.get(reverse("chemked_database:publication-list"))
        self.assertEqual(response.status_code, 200)
        publications = response.context["publications"]
        self.assertEqual([(p.year, len(p.dataset_ids)) for p in publications], [(2015, 2), (1999, 1), (1999, 2)])
        self.assertEqual(publications[0].first_authors, "Burke and Curran")
        self.assertEqual(sorted(publications[0].experiment_types),
                         [ExperimentType.IGNITION_DELAY, ExperimentType.LAMINAR_BURNING_VELOCITY])
        response = self.client.get(reverse("chemked_database:publication-list"), {"q": "Yetter"})
        self.assertEqual([p.url for p in response.context["publications"]],
                         ["/chemked/publications/1999/mueller-int-j-chem-kinet-31-705-724/"])

    def test_the_index_takes_the_same_queries_for_more_publications(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.client.get(reverse("chemked_database:publication-list"))
            return len(queries)

        before = count()
        for index in range(6):
            dataset(f"more/{index}.yaml", [f"Author {index}"], doi=f"10.1000/more.{index}")
        self.assertEqual(count(), before)


class SourceCrossLinkTests(TestCase):
    """A kinetic-model source and an experiment reference with the same DOI link to each other."""

    @classmethod
    def setUpTestData(cls):
        cls.source = Source.objects.create(source_title="An updated study of n-heptane oxidation",
                                           doi="https://doi.org/10.1016/J.COMBUSTFLAME.2015.03.001",
                                           journal_name="Combustion and Flame", publication_year="2015")
        author = Author.objects.create(firstname="Sinéad M.", lastname="Burke")
        Authorship.objects.create(source=cls.source, author=author, order=0)
        cls.model = KineticModel.objects.create(model_name="Heptane-2015", source=cls.source)
        cls.unrelated = Source.objects.create(source_title="Unrelated", doi="10.1016/j.other.2000.1")
        cls.datasets = [dataset(f"c7/Burke_2015/st_{index}.yaml", ["S. M. Burke"],
                                doi="10.1016/j.combustflame.2015.03.001") for index in range(3)]
        cls.publication_url = reverse("chemked_database:publication-doi",
                                      kwargs={"doi": "10.1016/j.combustflame.2015.03.001"})

    def test_the_publication_page_links_to_the_source_and_its_models(self):
        response = self.client.get(self.publication_url)
        self.assertEqual(response.context["sources"], [self.source])
        self.assertContains(response, "Kinetic models from this publication")
        self.assertContains(response, reverse("source-detail", args=[self.source.pk]))
        self.assertContains(response, reverse("kinetic-model-detail", args=[self.model.pk]))
        self.assertContains(response, "An Updated Study of N-Heptane Oxidation")

    def test_the_source_page_links_to_the_experiments(self):
        response = self.client.get(reverse("source-detail", args=[self.source.pk]))
        self.assertEqual(response.context["experiment_count"], 3)
        self.assertContains(response, f'href="{self.publication_url}"')
        response = self.client.get(reverse("source-detail", args=[self.unrelated.pk]))
        self.assertNotIn("experiments_url", response.context)
        self.assertContains(response, "No experimental dataset in ChemKED has this DOI")

    def test_a_dataset_linked_to_the_source_counts_without_the_doi(self):
        linked = dataset("other/linked.yaml", ["Someone"], doi="")
        linked.reference = self.unrelated
        linked.save()
        response = self.client.get(reverse("source-detail", args=[self.unrelated.pk]))
        self.assertEqual(response.context["experiment_count"], 1)
        response = self.client.get(references.publication_of(linked).url)
        self.assertEqual(response.context["sources"], [self.unrelated])

    def test_the_model_preview_links_to_the_experiments(self):
        response = self.client.get(reverse("kinetic-model-preview", args=[self.model.pk]), **XHR)
        self.assertContains(response, f'<a href="{self.publication_url}">3 experimental datasets from this publication</a>',
                            html=True)

    def test_a_source_without_a_doi_is_not_linked(self):
        bare = Source.objects.create(source_title="No DOI")
        dataset("x/no-doi.yaml", ["Someone"])
        self.assertFalse(references.datasets_of_source(bare).exists())


class DatasetPreviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        tube = Apparatus.objects.create(kind=ApparatusKind.SHOCK_TUBE, institution="Stanford", facility="HPST")
        cls.small = dataset("c7/small.yaml", ["S. M. Burke", "H. J. Curran"], doi="10.1016/j.cf.2015.1",
                            journal="Combustion and Flame", apparatus=tube,
                            points=[(700 + 10 * i, 101325 * (1 + i), 1.0) for i in range(3)],
                            species=[("nC7H16", 0.01), ("O2", 0.11), ("N2", 0.88)])
        cls.large = dataset("c7/large.yaml", ["S. M. Burke"], doi="10.1016/j.cf.2015.2", apparatus=tube,
                            points=[(700 + 10 * i, 101325 * 20, 0.5) for i in range(30)], species=[("nC7H16", 0.02)])

    def preview(self, record):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("chemked_database:dataset-preview", args=[record.pk]), **XHR)
        self.assertEqual(response.status_code, 200)
        return response, len(queries)

    def test_panel_shows_conditions_reference_and_yaml(self):
        response, _ = self.preview(self.small)
        self.assertTemplateUsed(response, "chemked_database/partials/dataset_preview.html")
        self.assertTemplateNotUsed(response, "base.html")
        self.assertEqual(response.context["conditions"]["count"], 3)
        self.assertContains(response, "700–720")         # temperature range, K
        self.assertContains(response, "1–3")             # pressure range, atm
        self.assertContains(response, "Shock Tube, Stanford (HPST)")
        self.assertContains(response, "nC7H16 0.01")
        self.assertContains(response, "S. M. Burke; H. J. Curran")
        self.assertContains(response, reverse("chemked_database:publication-doi", kwargs={"doi": "10.1016/j.cf.2015.1"}))
        self.assertContains(response, '<li data-line="1">---</li>', html=True)
        self.assertContains(response, "doi: 10.1016/j.cf.2015.1")
        self.assertContains(response, "its first 2 of 3 datapoints")

    def test_the_yaml_has_the_first_datapoints_only(self):
        response, _ = self.preview(self.large)
        text = "\n".join(line for _, line in response.context["yaml"]["lines"])
        self.assertEqual(text.count("- temperature:") + text.count("  temperature:"), 2)
        self.assertContains(response, "its first 2 of 30 datapoints")

    def test_a_preview_costs_the_same_queries_for_many_datapoints(self):
        _, small = self.preview(self.small)
        _, large = self.preview(self.large)
        self.assertEqual(small, large)
        self.assertLessEqual(large, 25)

    def test_a_link_opened_in_a_tab_gets_a_page(self):
        response = self.client.get(reverse("chemked_database:dataset-preview", args=[self.small.pk]))
        self.assertTemplateUsed(response, "chemked_database/dataset_preview_page.html")
        self.assertContains(response, reverse("chemked_database:dataset-detail", args=[self.small.pk]))
