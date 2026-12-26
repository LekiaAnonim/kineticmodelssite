"""Finding kinetic models by author, DOI and publication, and the model preview.

The search was a model-name and PrIMe ID match only; a model could not be found by its source.
Authors are written "S. M. Burke", "Burke, S. M." or "Burke, Sin{\\'{e}}ad M" by different sources,
and DOIs bare, as doi.org links or URL-encoded.
"""
import os
import shutil
import tempfile

from django.core.files.base import ContentFile
from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from database.models import Author, Authorship, KineticModel, KineticsComment, Source, SpeciesName
from database.services import previews
from database.services.literature_search import AuthorQuery, Name, doi_q, normalize_doi

XHR = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}


class DoiTests(SimpleTestCase):
    def test_bare_link_and_prefix_give_the_same_doi(self):
        bare = "10.1016/j.combustflame.2013.06.012"
        for text in (bare, bare.upper(), f"https://doi.org/{bare}", f"http://dx.doi.org/{bare}",
                     f"doi:{bare}", f"DOI: {bare}", f"  {bare}. "):
            with self.subTest(text=text):
                self.assertEqual(normalize_doi(text), bare)

    def test_url_encoded_doi(self):
        self.assertEqual(normalize_doi("https://doi.org/10.1002/(SICI)1097-4601(1996)28:10%3C773::AID-KIN8%3E3.0.CO;2-K"),
                         "10.1002/(sici)1097-4601(1996)28:10<773::aid-kin8>3.0.co;2-k")

    def test_text_that_is_no_doi(self):
        for text in ("", "flame", "10.1016", "Burke 2015"):
            self.assertEqual(normalize_doi(text), "")
        # Part of a DOI is searched for as text
        self.assertEqual(str(doi_q("doi", "combustflame.2013")), "(AND: ('doi__icontains', 'combustflame.2013'))")


class AuthorNameTests(SimpleTestCase):
    NAMES = {
        "sinead_latex": "Burke, Sin{\\'{e}}ad M",
        "sinead": "Sinéad M. Burke",
        "s_burke": "S. Burke",
        "burke_s_m": "Burke S M",
        "ultan": "Burke, Ultan",
        "michael": "Michael P. Burke",
        "curran": "Henry J. Curran",
        "li": "Yang Li",
        "lin": "Lin, M C",
        "turanyi": "Tamás Turányi",
        "jazbec": "M. Jazbec et al.",
        "shen": "Hsi-Ping S. Shen",
    }

    def found(self, query):
        author = AuthorQuery(query)
        return {key for key, name in self.NAMES.items() if author.matches(Name.parse(name))}

    def test_names_are_read_in_every_order(self):
        expected = Name(("burke",), ("sinead", "m"))
        for text in ("Burke, Sin{\\'{e}}ad M", "Sinéad M. Burke", "SINEAD M BURKE"):
            self.assertEqual(Name.parse(text), expected)
        self.assertEqual(Name.parse("Burke S M"), Name(("burke",), ("s", "m")))
        self.assertEqual(Name.of("H.J.", "Curran"), Name(("curran",), ("h", "j")))

    def test_a_surname_finds_every_burke(self):
        burkes = {"sinead_latex", "sinead", "s_burke", "burke_s_m", "ultan", "michael"}
        self.assertEqual(self.found("Burke"), burkes)
        self.assertEqual(self.found("burke"), burkes)
        self.assertEqual(self.found("Burk"), burkes)  # the start of a surname of four letters or more

    def test_initials_and_first_names_narrow_it(self):
        sinead = {"sinead_latex", "sinead", "s_burke", "burke_s_m"}
        for query in ("S. M. Burke", "S.M. Burke", "Burke, S.", "Burke, S. M.", "Burke S", "Sinead Burke",
                      "Sinéad Burke", "Burke Sinead"):
            with self.subTest(query=query):
                self.assertEqual(self.found(query), sinead)
        self.assertEqual(self.found("U. Burke"), {"ultan"})
        self.assertEqual(self.found("Burke, M. P."), {"michael"})

    def test_short_surnames_match_whole_words_only(self):
        self.assertEqual(self.found("Li"), {"li"})
        self.assertEqual(self.found("Lin"), {"lin"})

    def test_accents_hyphens_and_et_al(self):
        self.assertEqual(self.found("Turanyi"), {"turanyi"})
        self.assertEqual(self.found("H. P. Shen"), {"shen"})
        self.assertEqual(self.found("Jazbec"), {"jazbec"})

    def test_initials_alone_find_no_one(self):
        self.assertEqual(self.found("S. M."), set())
        self.assertEqual(self.found(""), set())


def make_source(title, doi="", journal="", year="", authors=()):
    source = Source.objects.create(source_title=title, doi=doi, journal_name=journal, publication_year=year)
    for order, (first, last) in enumerate(authors):
        author, _ = Author.objects.get_or_create(firstname=first, lastname=last)
        Authorship.objects.create(source=source, author=author, order=order)
    return source


class ModelSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ignition = make_source(
            "An updated experimental and kinetic modelling study of n-heptane oxidation",
            doi="10.1016/j.combustflame.2015.03.001", journal="Combustion and Flame", year="2015",
            authors=[("Sinéad M.", "Burke"), ("Ultan", "Burke"), ("Henry J.", "Curran")])
        cls.hydrogen = make_source(
            "Comprehensive H2/O2 kinetic model for high-pressure combustion",
            doi="https://doi.org/10.1002/KIN.20603", journal="Int J of Chemical Kinetics", year="2012",
            authors=[("Michael P.", "Burke"), ("Frederick L.", "Dryer")])
        cls.other = make_source("Methane flames", doi="10.1016/j.proci.2010.01.001",
                                journal="Proceedings of the Combustion Institute", year="2011",
                                authors=[("Yang", "Li")])
        cls.heptane = KineticModel.objects.create(model_name="Heptane-2015", source=cls.ignition)
        cls.h2 = KineticModel.objects.create(model_name="H2-Burke", source=cls.hydrogen)
        cls.methane = KineticModel.objects.create(model_name="Methane", prime_id="m00000099", source=cls.other)
        cls.bare = KineticModel.objects.create(model_name="No source")

    def names(self, **params):
        response = self.client.get(reverse("kinetic-model-list"), params)
        self.assertEqual(response.status_code, 200)
        return [model.model_name for model in response.context["object_list"]]

    def test_author_in_any_form(self):
        self.assertEqual(self.names(q="Burke"), ["Heptane-2015", "H2-Burke"])
        for query in ("S. M. Burke", "Burke, S.", "sinead burke"):
            with self.subTest(query=query):
                self.assertEqual(self.names(q=query), ["Heptane-2015"])
        self.assertEqual(self.names(q="Burke, M. P."), ["H2-Burke"])
        self.assertEqual(self.names(author="Curran, H. J."), ["Heptane-2015"])

    def test_a_model_is_listed_once_when_two_of_its_authors_match(self):
        # Sinéad and Ultan Burke are both authors of the n-heptane source
        self.assertEqual(self.names(author="Burke").count("Heptane-2015"), 1)
        response = self.client.get(reverse("kinetic-model-list"), {"q": "Burke"})
        self.assertEqual(response.context["page_obj"].paginator.count, 2)

    def test_doi_bare_as_a_link_and_in_any_case(self):
        for query in ("10.1016/j.combustflame.2015.03.001", "https://doi.org/10.1016/J.COMBUSTFLAME.2015.03.001",
                      "doi:10.1016/j.combustflame.2015.03.001"):
            with self.subTest(query=query):
                self.assertEqual(self.names(q=query), ["Heptane-2015"])
                self.assertEqual(self.names(doi=query), ["Heptane-2015"])
        # The stored DOI is a link in upper case
        self.assertEqual(self.names(q="10.1002/kin.20603"), ["H2-Burke"])
        self.assertEqual(self.names(doi="10.1016/j.proci"), ["Methane"])

    def test_source_title_journal_and_year(self):
        self.assertEqual(self.names(q="n-heptane oxidation"), ["Heptane-2015"])
        self.assertEqual(self.names(q="Chemical Kinetics"), ["H2-Burke"])
        self.assertEqual(self.names(q="2011"), ["Methane"])
        self.assertEqual(self.names(publication="combustion and flame"), ["Heptane-2015"])
        self.assertEqual(self.names(year="2012"), ["H2-Burke"])
        self.assertEqual(self.names(author="Burke", year="2015"), ["Heptane-2015"])

    def test_name_and_prime_id_still_work(self):
        self.assertEqual(self.names(q="heptane"), ["Heptane-2015"])
        self.assertEqual(self.names(q="m00000099"), ["Methane"])
        self.assertEqual(self.names(q="unobtainium"), [])

    def test_the_pager_keeps_the_search(self):
        for index in range(30):
            KineticModel.objects.create(model_name=f"Burke-extra-{index}", source=self.ignition)
        response = self.client.get(reverse("kinetic-model-list"), {"q": "Burke"})
        self.assertContains(response, "?q=Burke&amp;page=2")

    def test_the_list_takes_the_same_queries_for_more_models(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.client.get(reverse("kinetic-model-list"), {"q": "Burke"})
            return len(queries)

        before = count()
        for index in range(5):
            model = KineticModel.objects.create(model_name=f"Burke {index}", source=self.hydrogen)
            SpeciesName.objects.create(kinetic_model=model, species=self._species(index), name=f"S{index}")
        self.assertEqual(count(), before)

    def _species(self, index):
        from database.models import Species

        return Species.objects.create(hash=f"species-{index}")

    def test_api_filters(self):
        client = APIClient()

        def names(**params):
            response = client.get("/api/kineticmodel/", params)
            self.assertEqual(response.status_code, 200)
            return sorted(row["model_name"] for row in response.json()["results"])

        self.assertEqual(names(author="S. M. Burke"), ["Heptane-2015"])
        self.assertEqual(names(author="Burke"), ["H2-Burke", "Heptane-2015"])
        self.assertEqual(names(doi="https://doi.org/10.1002/kin.20603"), ["H2-Burke"])
        self.assertEqual(names(publication="Combustion Institute"), ["Methane"])
        self.assertEqual(names(year="2015"), ["Heptane-2015"])

    def test_api_source_filters(self):
        client = APIClient()
        response = client.get("/api/source/", {"author": "Burke, S."})
        self.assertEqual([row["id"] for row in response.json()["results"]], [self.ignition.pk])
        response = client.get("/api/source/", {"doi": "HTTPS://DOI.ORG/10.1002/kin.20603"})
        self.assertEqual([row["id"] for row in response.json()["results"]], [self.hydrogen.pk])

    def test_source_search_page_by_author_and_doi(self):
        def ids(**params):
            response = self.client.get(reverse("source-search"), params)
            self.assertEqual(response.status_code, 200)
            return sorted(source.pk for source in response.context["object_list"])

        self.assertEqual(ids(author="Burke"), sorted([self.ignition.pk, self.hydrogen.pk]))
        self.assertEqual(ids(author="M. P. Burke"), [self.hydrogen.pk])
        self.assertEqual(ids(doi="https://doi.org/10.1016/J.PROCI.2010.01.001"), [self.other.pk])
        self.assertEqual(ids(journal_name="combustion and"), [self.ignition.pk])


CHEMKIN = "\n".join(
    ["! A test mechanism", "ELEMENTS H O N AR END", "SPECIES"]
    + [f"S{index}" for index in range(40)]
    + ["END", "REACTIONS  CAL/MOLE"]
    + [f"S{index}+H<=>S{index + 1}  1.0E13  0.0  0.0" for index in range(30)]
    + ["END"]
) + "\n"


class MechanismExcerptTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media)
        self.settings_override = override_settings(MEDIA_ROOT=self.media, RMG_MODELS_PATH=self.media)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

    def test_head_and_the_start_of_the_reactions(self):
        model = KineticModel.objects.create(model_name="Uploaded")
        model.chemkin_reactions_file.save("uploaded.inp", ContentFile(CHEMKIN))
        excerpt = previews.mechanism_excerpt(model)
        self.assertEqual(excerpt.name, os.path.basename(model.chemkin_reactions_file.name))
        self.assertEqual(excerpt.origin, "uploaded")
        self.assertEqual([number for number, _ in excerpt.head], list(range(1, previews.HEAD_LINES + 1)))
        self.assertEqual(excerpt.head[1][1], "ELEMENTS H O N AR END")
        # REACTIONS is line 45: the excerpt goes on from it after a gap
        self.assertEqual(excerpt.reactions[0], (45, "REACTIONS  CAL/MOLE"))
        self.assertEqual(len(excerpt.reactions), previews.REACTION_LINES)
        self.assertEqual(excerpt.gap, 45 - previews.HEAD_LINES - 1)
        self.assertTrue(excerpt.truncated)

    def test_a_short_file_has_no_gap(self):
        model = KineticModel.objects.create(model_name="Short")
        model.chemkin_reactions_file.save("short.inp", ContentFile("ELEMENTS H END\nSPECIES H END\nREACTIONS\nEND\n"))
        excerpt = previews.mechanism_excerpt(model)
        self.assertEqual(len(excerpt.head), 4)
        self.assertEqual(excerpt.reactions, [])
        self.assertFalse(excerpt.truncated)

    def test_rmg_models_file_named_by_import_sh(self):
        folder = os.path.join(self.media, "Journal2020", "Model")
        os.makedirs(folder)
        with open(os.path.join(folder, "import.sh"), "w") as handle:
            handle.write("python importChemkin.py --reactions mech.txt --thermo thermo.txt\n")
        with open(os.path.join(folder, "mech.txt"), "w") as handle:
            handle.write(CHEMKIN)
        model = KineticModel.objects.create(model_name="Journal2020/Model")
        excerpt = previews.mechanism_excerpt(model)
        self.assertEqual((excerpt.name, excerpt.origin), ("mech.txt", "RMG-models"))

    def test_no_file(self):
        self.assertIsNone(previews.mechanism_excerpt(KineticModel.objects.create(model_name="Nothing")))


class ModelPreviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from database.models import Kinetics, Reaction, Species

        cls.source = make_source("A kinetic model of n-heptane", doi="10.1016/j.cf.2015.1", journal="Combust Flame",
                                 year="2015", authors=[("Sinéad M.", "Burke"), ("Henry J.", "Curran")])
        cls.model = KineticModel.objects.create(model_name="Heptane", prime_id="m00000123", source=cls.source)
        for index in range(3):
            species = Species.objects.create(hash=f"preview-{index}")
            SpeciesName.objects.create(kinetic_model=cls.model, species=species, name=f"S{index}")
        for index in range(2):
            reaction = Reaction.objects.create(hash=f"preview-reaction-{index}", reversible=True)
            kinetics = Kinetics.objects.create(
                reaction=reaction, raw_data={"type": "kinetics_data", "temps": [300], "rate_coeffs": [1]})
            KineticsComment.objects.create(kinetic_model=cls.model, kinetics=kinetics)

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media)
        override = override_settings(MEDIA_ROOT=self.media, RMG_MODELS_PATH=self.media)
        override.enable()
        self.addCleanup(override.disable)

    def test_panel_shows_counts_source_and_file(self):
        self.model.chemkin_reactions_file.save("heptane.inp", ContentFile(CHEMKIN))
        url = reverse("kinetic-model-preview", args=[self.model.pk])
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, **XHR)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "database/kineticmodel_preview.html")
        self.assertTemplateNotUsed(response, "base.html")
        self.assertLessEqual(len(queries), 5)
        context = response.context
        self.assertEqual((context["kinetic_model"].species_count, context["kinetic_model"].reaction_count), (3, 2))
        self.assertContains(response, "A Kinetic Model of N-Heptane")
        self.assertContains(response, "Sinéad M. Burke, Henry J. Curran")
        self.assertContains(response, "https://doi.org/10.1016/j.cf.2015.1")
        self.assertContains(response, os.path.basename(self.model.chemkin_reactions_file.name))
        self.assertContains(response, '<li data-line="2">ELEMENTS H O N AR END</li>', html=True)
        self.assertContains(response, '<li data-line="45">REACTIONS  CAL/MOLE</li>', html=True)
        self.assertContains(response, "20 lines not shown")
        self.assertContains(response, reverse("kinetic-model-download", args=[self.model.pk, "cantera-original"]))

    def test_a_link_opened_in_a_tab_gets_a_page(self):
        response = self.client.get(reverse("kinetic-model-preview", args=[self.model.pk]))
        self.assertTemplateUsed(response, "database/kineticmodel_preview_page.html")
        self.assertContains(response, "Open full page")

    def test_without_a_file(self):
        response = self.client.get(reverse("kinetic-model-preview", args=[self.model.pk]), **XHR)
        self.assertContains(response, "Prometheus keeps no CHEMKIN file of this model")
        self.assertNotContains(response, "cantera-original")

    def test_an_author_is_named_once(self):
        # A second authorship of an author is refused (Authorship's unique constraint)
        burke = self.source.authorship_set.get(order=0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Authorship.objects.create(source=self.source, author=burke.author, order=0)
        response = self.client.get(reverse("kinetic-model-preview", args=[self.model.pk]), **XHR)
        self.assertEqual([str(author) for author in response.context["authors"]], ["Burke, Sinéad M.", "Curran, Henry J."])

    def test_list_rows_open_the_preview(self):
        response = self.client.get(reverse("kinetic-model-list"))
        url = reverse("kinetic-model-preview", args=[self.model.pk])
        self.assertContains(response, f'data-preview-url="{url}"')
        self.assertContains(response, 'id="preview-drawer"')
        self.assertContains(response, "Burke and Curran")  # two authors: both surnames

    def test_missing_model(self):
        self.assertEqual(self.client.get(reverse("kinetic-model-preview", args=[999999]), **XHR).status_code, 404)
