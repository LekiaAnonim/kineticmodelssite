"""The kinetic model page makes the same number of queries however many authors, species and
reactions it shows.

The page shows source.author_line twice. Without the prefetch in KineticModelDetail.get_queryset
each use read the authorships and then each author (a model with 17 authors made 34 author
queries), and the view read the model a second time.

The species table shows each species' formula, and the reaction table shows each reaction's
equation with the formulas of its species. Species.formula made three queries for each formula,
and each reaction row read its kinetics, reaction and stoichiometry, so a page of 25 rows made
about 500 queries. The view now prefetches the rows of the page it shows.
"""

from django.db import connection
from django.db.models import Prefetch
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from database import models

LASTNAMES = ["Fisher", "Pitz", "Curran", "Westbrook", "Burke", "Klippenstein", "Glarborg", "Miller",
             "Bowman", "Hanson", "Davidson", "Wang", "Law", "Ju", "Egolfopoulos", "Sung", "Yang"]
# The queries of the page for a model with a source and no chemistry
PAGE_QUERIES = 13
# The queries of the page for a model with species and reactions, however many the page shows
CHEMISTRY_PAGE_QUERIES = 17
RATE = {"type": "arrhenius", "a": 7e12, "a_si": 7e6, "a_units": "cm^3/(mol*s)", "a_delta": None,
        "n": 0.0, "e": -1000.0, "e_si": -4184.0, "e_units": "cal/mol", "e_delta": None}
THERMO = {"coeffs_poly1": [1.0] * 7, "coeffs_poly2": [1.0] * 7,
          "temp_min_1": 300.0, "temp_max_1": 1000.0, "temp_min_2": 1000.0, "temp_max_2": 3000.0}


def model_with_authors(name, count):
    source = models.Source.objects.create(doi=f"10.1/{name}", source_title=name)
    for order, lastname in enumerate(LASTNAMES[:count]):
        author, _ = models.Author.objects.get_or_create(firstname="A.", lastname=lastname)
        models.Authorship.objects.create(source=source, author=author, order=order)
    return models.KineticModel.objects.create(model_name=name, source=source)


def species_with_formula(formula):
    species = models.Species.objects.create(hash=formula)
    formula_row = models.Formula.objects.create(formula=formula)
    isomer = models.Isomer.objects.create(inchi=f"InChI=1S/{formula}", formula=formula_row)
    species.isomers.add(isomer)
    return species


def model_with_chemistry(name, count):
    """A model with count species, each with thermo and transport, and count reactions
    A + B <=> C."""
    kinetic_model = model_with_authors(name, 2)
    for index in range(count):
        species = species_with_formula(f"{name}S{index}")
        models.SpeciesName.objects.create(
            species=species, kinetic_model=kinetic_model, name=f"s{index}")
        thermo = models.Thermo.objects.create(species=species, **THERMO)
        models.ThermoComment.objects.create(
            thermo=thermo, kinetic_model=kinetic_model, comment=f"thermo {index}")
        transport = models.Transport.objects.create(species=species)
        models.TransportComment.objects.create(
            transport=transport, kinetic_model=kinetic_model)

        reaction = models.Reaction.objects.create(hash=f"{name}R{index}", reversible=True)
        for coeff, part in ((-1, "A"), (-1, "B"), (1, "C")):
            member = species_with_formula(f"{name}{part}{index}")
            models.Stoichiometry.objects.create(species=member, reaction=reaction, coeff=coeff)
        kinetics = models.Kinetics.objects.create(reaction=reaction, raw_data=RATE)
        models.KineticsComment.objects.create(kinetics=kinetics, kinetic_model=kinetic_model)
    return kinetic_model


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

    def test_species_and_reactions_add_no_queries(self):
        one = self.queries_of_page(model_with_chemistry("one", 1))
        many = self.queries_of_page(model_with_chemistry("many", 20))

        self.assertEqual(len(many), len(one), [q["sql"] for q in many])
        self.assertEqual(len(many), CHEMISTRY_PAGE_QUERIES, [q["sql"] for q in many])

    def test_page_shows_formulas_and_equations(self):
        kinetic_model = model_with_chemistry("shown", 3)

        response = self.client.get(reverse("kinetic-model-detail", args=[kinetic_model.pk]))

        for index in range(3):
            self.assertContains(response, f">shownS{index}</a>")
        # The equations as the reactions write them without the page's prefetch
        reactions = models.Reaction.objects.filter(
            kinetics__kineticscomment__kinetic_model=kinetic_model)
        self.assertEqual(len(reactions), 3)
        for reaction in reactions:
            self.assertContains(response, escape(str(reaction)))


class SpeciesFormulaTests(TestCase):
    """Species.formula is the formula of the lowest-id isomer, read from a prefetch when there
    is one."""

    def setUp(self):
        self.species = models.Species.objects.create(hash="two-isomers")
        for formula in ("FIRST", "SECOND"):
            formula_row = models.Formula.objects.create(formula=formula)
            isomer = models.Isomer.objects.create(inchi=formula, formula=formula_row)
            self.species.isomers.add(isomer)

    def test_one_query_without_a_prefetch(self):
        species = models.Species.objects.get(pk=self.species.pk)

        with self.assertNumQueries(1):
            self.assertEqual(species.formula, "FIRST")

    def test_no_query_with_a_prefetch(self):
        # The prefetch gives the newest isomer first, and the formula is still the first isomer's
        isomers = models.Isomer.objects.select_related("formula").order_by("-pk")
        species = models.Species.objects.prefetch_related(
            Prefetch("isomers", queryset=isomers)).get(pk=self.species.pk)

        with self.assertNumQueries(0):
            self.assertEqual(species.formula, "FIRST")

    def test_no_isomers(self):
        species = models.Species.objects.create(hash="no-isomers")

        self.assertIsNone(species.formula)
        prefetched = models.Species.objects.prefetch_related("isomers").get(pk=species.pk)
        self.assertIsNone(prefetched.formula)
