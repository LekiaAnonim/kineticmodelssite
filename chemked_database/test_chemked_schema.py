"""The app holds the ChemKED schema of PyKED and nothing outside it.

The choice lists equal the values the PyKED schema allows; the importer refuses what the schema
does not allow; a file's ChemKED keys survive the import and the export; and the migrations that
removed the non-ChemKED data map it as they should.
"""

import importlib
import io
import shutil
import tempfile
from pathlib import Path

import yaml
from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from pyked.validation import schema as pyked_schema

from .models import (
    Apparatus,
    ApparatusKind,
    AuxiliaryIndependentName,
    AuxiliaryProfileType,
    CommonProperties,
    CompositionKind,
    CompositionSpecies,
    DatasetFileAuthor,
    ExperimentDataset,
    ExperimentType,
    FileAuthor,
    IgnitionDelayDatapoint,
    IgnitionTarget,
    IgnitionType,
    IndependentVariableName,
    TimeHistory,
    TimeHistoryType,
    TimeShiftType,
    UncertaintyType,
)
from .test_export import load_in_pyked

remove_data = importlib.import_module("chemked_database.migrations.0035_remove_non_chemked_data")
fill_fields = importlib.import_module("chemked_database.migrations.0037_fill_author_positions_and_identifiers")


def allowed_values(key):
    """Every list of values the PyKED schema allows for *key*, as sets."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            for name, value in node.items():
                if name == key and isinstance(value, dict) and "allowed" in value:
                    found.append(set(value["allowed"]))
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(pyked_schema)
    return found


class SchemaChoicesTests(SimpleTestCase):
    """Each choice list holds the values of one PyKED list, no more and no fewer."""

    CHOICES = (
        (ExperimentType, "experiment-type"),
        (ApparatusKind, "kind"),
        (CompositionKind, "kind"),
        (IgnitionTarget, "target"),
        (IgnitionType, "type"),
        (TimeHistoryType, "type"),
        (TimeShiftType, "type"),
        (AuxiliaryProfileType, "type"),
        (UncertaintyType, "uncertainty-type"),
        (IndependentVariableName, "name"),
        (AuxiliaryIndependentName, "name"),
    )

    def test_choices_equal_the_schema(self):
        for choices, key in self.CHOICES:
            with self.subTest(choices=choices.__name__):
                self.assertIn(set(choices.values), allowed_values(key))


# A file with each ChemKED key the app lost before: the ignition-type amount, the method, the
# order of the authors, a species given by SMILES or by atomic-composition only, species thermo
# and the two forms of a time-history uncertainty.
ROUND_TRIP_FILE = """\
file-authors:
  - name: Zed File
  - name: Amy File
file-version: 1
chemked-version: 0.5.0
reference:
  authors:
    - name: Y. Second
    - name: A. First
  journal: Combustion and Flame
  year: 2015
  volume: 162
  pages: 1-10
experiment-type: ignition delay
method: OH* emission at the end wall
apparatus:
  kind: shock tube
  institution: Test University
common-properties:
  composition: &comp
    kind: mole fraction
    species:
      - species-name: H2
        SMILES: '[H][H]'
        amount: [0.02]
      - species-name: O2
        atomic-composition:
          - {element: O, amount: 2.0}
        amount: [0.01]
        thermo:
          T_ranges: [200, 1000, 3500]
          data: [3.78, -0.003, 9.8e-06, -9.7e-09, 3.2e-12, -1063.9, 3.66,
                 3.28, 0.00148, -7.6e-07, 2.1e-10, -2.2e-14, -1088.5, 5.45]
      - species-name: Ar
        InChI: 1S/Ar
        amount: [0.97]
  ignition-type: &ign
    target: OH*
    type: relative concentration
    amount: 0.5
datapoints:
  - temperature: [1200 K]
    pressure: [2 atm]
    ignition-delay: [150 us]
    composition: *comp
    ignition-type: *ign
    time-histories:
      - type: pressure
        time: {units: us, column: 0}
        quantity: {units: atm, column: 1}
        uncertainty: {type: relative, value: '0.05'}
        values: [[0.0, 2.0], [100.0, 2.1]]
  - temperature: [1100 K]
    pressure: [2 atm]
    ignition-delay: [300 us]
    composition: *comp
    ignition-type:
      target: OH*
      type: relative concentration
      amount: 0.2
    time-histories:
      - type: pressure
        time: {units: us, column: 0}
        quantity: {units: atm, column: 1}
        uncertainty: {type: absolute, column: 2, units: atm}
        values: [[0.0, 2.0, 0.1], [100.0, 2.1, 0.1]]
"""


class SyncMixin:
    def _sync(self, text, rel="hydrogen/Test_2015/Test_2015_st.yaml"):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text(text)
        self.err = io.StringIO()
        call_command("sync_chemked", path=str(root), files=[rel], stdout=io.StringIO(), stderr=self.err)
        return ExperimentDataset.objects.get(chemked_file_path=rel)


class RoundTripTests(SyncMixin, TestCase):
    """The keys of a ChemKED file are stored and written back unchanged."""

    def setUp(self):
        self.dataset = self._sync(ROUND_TRIP_FILE)
        self.source = yaml.safe_load(ROUND_TRIP_FILE)

    def _export(self):
        response = self.client.get(
            reverse("chemked_database:dataset-export", args=[self.dataset.pk]), {"format": "yaml"}
        )
        self.assertEqual(response.status_code, 200, response.content[:300])
        return yaml.safe_load(response.content)

    def test_stored(self):
        self.assertEqual(self.dataset.method, "OH* emission at the end wall")
        self.assertEqual(self.dataset.common_properties.ignition_amount, 0.5)
        amounts = sorted(
            point.get_ignition_amount() for point in IgnitionDelayDatapoint.objects.all()
        )
        self.assertEqual(amounts, [0.2, 0.5])
        self.assertEqual(
            [a.name for a in self.dataset.ordered_file_authors()], ["Zed File", "Amy File"]
        )
        identifiers = dict(
            CompositionSpecies.objects.filter(
                composition=self.dataset.common_properties.composition
            ).values_list("species_name", "chemked_identifiers")
        )
        self.assertEqual(
            identifiers, {"H2": ["SMILES"], "O2": ["atomic-composition"], "Ar": ["InChI"]}
        )
        by_type = {h.uncertainty_type: h for h in TimeHistory.objects.all()}
        self.assertEqual(by_type["relative"].uncertainty_value, "0.05")
        self.assertEqual(
            (by_type["absolute"].uncertainty_column, by_type["absolute"].uncertainty_units),
            (2, "atm"),
        )

    def test_exported_as_in_the_file(self):
        exported = self._export()

        self.assertEqual(exported["chemked-version"], "0.5.0")
        for key in ("file-authors", "method", "apparatus"):
            self.assertEqual(exported[key], self.source[key], key)
        self.assertEqual(exported["reference"], self.source["reference"])
        common = exported["common-properties"]
        self.assertEqual(common["ignition-type"], self.source["common-properties"]["ignition-type"])
        # The export writes the species largest amount first
        by_name = lambda composition: sorted(composition["species"], key=lambda sp: sp["species-name"])
        self.assertEqual(
            by_name(common["composition"]), by_name(self.source["common-properties"]["composition"])
        )

        kelvin = lambda point: float(point["temperature"][0].split()[0])
        points = {kelvin(dp): dp for dp in exported["datapoints"]}
        for expected in self.source["datapoints"]:
            point = points[kelvin(expected)]
            with self.subTest(temperature=kelvin(expected)):
                self.assertEqual(point["ignition-type"], expected["ignition-type"])
                self.assertEqual(point["time-histories"], expected["time-histories"])

    def test_pyked_validates_the_export(self):
        load_in_pyked(self._export())


class ImporterRefusesTests(SyncMixin, TestCase):
    """A file with a value the ChemKED schema does not allow is not stored."""

    def _refused(self, document, message):
        with self.assertRaises(CommandError):
            self._sync(yaml.safe_dump(document))
        self.assertFalse(ExperimentDataset.objects.exists())
        self.assertIn(message, self.err.getvalue())

    def test_apparatus_kind_outside_chemked(self):
        document = yaml.safe_load(ROUND_TRIP_FILE)
        document["apparatus"]["kind"] = "stirred reactor"
        self._refused(document, "stirred reactor")

    def test_reference_without_year(self):
        document = yaml.safe_load(ROUND_TRIP_FILE)
        del document["reference"]["year"]
        self._refused(document, "year")

    def test_respecth_ignition_target(self):
        document = yaml.safe_load(ROUND_TRIP_FILE)
        document["common-properties"]["ignition-type"]["target"] = "CHEX"
        for point in document["datapoints"]:
            point["ignition-type"] = dict(document["common-properties"]["ignition-type"])
        self._refused(document, "CHEX")


class MigrationDataTests(TestCase):
    """0035 and 0037, run on rows as the importer stored them before 0036."""

    def _dataset(self, path, **fields):
        return ExperimentDataset.objects.create(
            chemked_file_path=path, reference_year=2000, **fields
        )

    def test_non_chemked_types_are_deleted(self):
        self._dataset("k.yaml", experiment_type="rate coefficient")
        kept = self._dataset("x.yaml", experiment_type=ExperimentType.IGNITION_DELAY)

        remove_data.remove_non_chemked_data(apps, None)

        self.assertEqual(list(ExperimentDataset.objects.all()), [kept])

    def test_targets_get_their_chemked_names(self):
        dataset = self._dataset("x.yaml", experiment_type=ExperimentType.IGNITION_DELAY)
        common = CommonProperties.objects.create(dataset=dataset, ignition_target="CHEX")

        remove_data.remove_non_chemked_data(apps, None)

        common.refresh_from_db()
        self.assertEqual(common.ignition_target, "CH*")

    def test_apparatus_get_a_chemked_kind(self):
        Apparatus.objects.create(kind="stirred reaction")  # unused: deleted
        same = Apparatus.objects.create(kind="jet stirred reactor", institution="Orleans")
        merged = Apparatus.objects.create(kind="stirred reactor (quartz)", institution="Orleans")
        renamed = Apparatus.objects.create(kind="flow reactor (quartz)", institution="Princeton")
        a = self._dataset("a.yaml", experiment_type=ExperimentType.SPECIATION_MEASUREMENT, apparatus=merged)
        b = self._dataset("b.yaml", experiment_type=ExperimentType.SPECIATION_MEASUREMENT, apparatus=renamed)

        remove_data.remove_non_chemked_data(apps, None)

        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(a.apparatus, same)
        self.assertEqual((b.apparatus.pk, b.apparatus.kind), (renamed.pk, "flow reactor"))
        self.assertEqual(
            set(Apparatus.objects.values_list("kind", flat=True)), {"jet stirred reactor", "flow reactor"}
        )

    def test_used_apparatus_of_unknown_kind_stops_the_migration(self):
        flame = Apparatus.objects.create(kind="flame")
        self._dataset("a.yaml", experiment_type=ExperimentType.LAMINAR_BURNING_VELOCITY, apparatus=flame)

        with self.assertRaisesMessage(RuntimeError, "'flame'"):
            remove_data.remove_non_chemked_data(apps, None)

    def test_author_positions_follow_the_link_order(self):
        dataset = self._dataset("a.yaml", experiment_type=ExperimentType.IGNITION_DELAY)
        for name in ("First", "Second", "Third"):
            DatasetFileAuthor.objects.create(
                dataset=dataset, author=FileAuthor.objects.create(name=name), position=0
            )

        fill_fields.set_author_positions(apps, None)

        self.assertEqual(
            [a.name for a in dataset.ordered_file_authors()], ["First", "Second", "Third"]
        )

    def test_identifiers_of_stored_species(self):
        inchi = CompositionSpecies.objects.create(species_name="Ar", inchi="InChI=1S/Ar", amount=1.0)
        smiles = CompositionSpecies.objects.create(species_name="H2", smiles="[H][H]", amount=1.0)
        atoms = CompositionSpecies.objects.create(
            species_name="O2", atomic_composition=[{"element": "O", "amount": 2.0}], amount=1.0
        )
        CompositionSpecies.objects.filter(pk__in=[inchi.pk, smiles.pk, atoms.pk]).update(
            chemked_identifiers=[]
        )

        fill_fields.set_chemked_identifiers(apps, None)

        for species, expected in ((inchi, ["InChI"]), (smiles, ["SMILES"]), (atoms, ["atomic-composition"])):
            species.refresh_from_db()
            self.assertEqual(species.chemked_identifiers, expected)
