"""Numeric value fields hold SI units; the linked ValueWithUnit keeps the file's value and unit."""

import io
import shutil
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from chemked_database.management.commands.sync_chemked import parse_value_unit
from chemked_database.models import (
    CommonProperties,
    ExperimentDataset,
    IgnitionDelayDatapoint,
    ValueWithUnit,
)
from chemked_database.units import UnitConversionError, quantity_to_si, to_si

ATM = 101325.0
TORR = ATM / 760.0


class ToSITests(SimpleTestCase):
    def test_pressure(self):
        self.assertAlmostEqual(to_si(15.6, "atm", "pressure"), 15.6 * ATM)
        self.assertAlmostEqual(to_si(20, "bar", "pressure"), 2.0e6)
        self.assertAlmostEqual(to_si(30, "Torr", "pressure"), 30 * TORR)
        self.assertAlmostEqual(to_si(30, "torr", "pressure"), 30 * TORR)
        self.assertAlmostEqual(to_si(1, "standard_atmosphere", "pressure"), ATM)

    def test_time(self):
        self.assertAlmostEqual(to_si(13797, "us", "time"), 0.013797)
        self.assertAlmostEqual(to_si(1.2, "ms", "time"), 1.2e-3)
        self.assertAlmostEqual(to_si(31, "microsecond", "time"), 31e-6)

    def test_other_kinds(self):
        self.assertAlmostEqual(to_si(25, "degC", "temperature"), 298.15)
        self.assertAlmostEqual(to_si(40, "cm/s", "velocity"), 0.4)
        self.assertAlmostEqual(to_si(0.05, "1/ms", "rate"), 50.0)
        self.assertAlmostEqual(to_si(2, "mm", "length"), 2e-3)
        self.assertAlmostEqual(to_si(30, "cm3", "volume"), 3e-5)
        self.assertAlmostEqual(to_si(0.1, "kg * m**-2 * s**-1", "mass_flux"), 0.1)
        self.assertAlmostEqual(to_si(0.01, "g/cm2/s", "mass_flux"), 0.1)

    def test_unit_split_from_number_ending_in_a_point(self):
        # "660. K" was stored as 660 with units ". K"
        self.assertEqual(to_si(660, ". K", "temperature"), 660.0)
        self.assertAlmostEqual(to_si(2, ". ms", "time"), 2e-3)

    def test_missing_or_wrong_units_raise(self):
        for units, kind in (("", "pressure"), (None, "time"), ("K", "pressure"), ("C", "temperature"),
                            ("furlong", "time"), ("not a unit", "pressure")):
            with self.subTest(units=units, kind=kind):
                with self.assertRaises(UnitConversionError):
                    to_si(1.0, units, kind)

    def test_quantity_without_number(self):
        self.assertIsNone(to_si(None, "atm", "pressure"))
        self.assertIsNone(quantity_to_si(None, "pressure"))
        self.assertIsNone(quantity_to_si(ValueWithUnit(value=None, units="atm", value_text="high"), "pressure"))
        self.assertAlmostEqual(quantity_to_si(ValueWithUnit(value=2.0, units="atm"), "pressure"), 2 * ATM)


class ParseValueUnitTests(SimpleTestCase):
    def test_number_ending_in_a_point(self):
        self.assertEqual(parse_value_unit("660. K")[:2], (660.0, "K"))

    def test_list_and_exponent_forms(self):
        self.assertEqual(parse_value_unit(["13797 us", {"uncertainty-type": "relative"}])[:2], (13797.0, "us"))
        self.assertEqual(parse_value_unit("1.5e-3 s")[:2], (1.5e-3, "s"))
        self.assertEqual(parse_value_unit(".5 atm")[:2], (0.5, "atm"))


CHEMKED_FILE = """\
file-version: 0
chemked-version: 0.4.1
file-authors:
  - name: Test Author
reference:
  authors:
    - name: Test Author
  year: 2020
  journal: Test Journal
experiment-type: ignition delay
apparatus:
  kind: shock tube
  institution: Test University
  facility: Test shock tube
common-properties:
  pressure: [20 bar]
  composition:
    kind: mole fraction
    species:
      - species-name: H2
        InChI: 1S/H2/h1H
        amount: [0.1]
      - species-name: O2
        InChI: 1S/O2/c1-2
        amount: [0.05]
      - species-name: Ar
        InChI: 1S/Ar
        amount: [0.85]
  ignition-type:
    target: pressure
    type: d/dt max
datapoints:
  - temperature: [1100. K]
    pressure: [15.6 atm]
    ignition-delay: [250 us]
    pressure-rise: [0.05 1/ms]
    ignition-type: {target: pressure, type: d/dt max}
  - temperature: [1000 K]
    pressure: [30 Torr]
    ignition-delay: [1.2 ms]
    ignition-type: {target: pressure, type: d/dt max}
  - temperature: [900 K]
    pressure: [2 furlong]
    ignition-delay: [3 ms]
    ignition-type: {target: pressure, type: d/dt max}
"""


class SyncChemkedSITests(TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.rel = "hydrogen/Test_2020/Test_2020_ST.yaml"
        (self.root / self.rel).parent.mkdir(parents=True)
        (self.root / self.rel).write_text(CHEMKED_FILE)
        self.err = io.StringIO()
        call_command("sync_chemked", path=str(self.root), files=[self.rel],
                     stdout=io.StringIO(), stderr=self.err)
        self.dataset = ExperimentDataset.objects.get(chemked_file_path=self.rel)

    def test_datapoint_values_are_in_si(self):
        points = list(self.dataset.datapoints.order_by("-temperature"))
        self.assertEqual(len(points), 2)
        first, second = points

        self.assertEqual(first.temperature, 1100.0)
        self.assertAlmostEqual(first.pressure, 15.6 * ATM)
        self.assertAlmostEqual(second.pressure, 30 * TORR)

        delay = IgnitionDelayDatapoint.objects.get(datapoint=first)
        self.assertAlmostEqual(delay.ignition_delay, 250e-6)
        self.assertAlmostEqual(delay.pressure_rise, 50.0)
        self.assertAlmostEqual(IgnitionDelayDatapoint.objects.get(datapoint=second).ignition_delay, 1.2e-3)

    def test_quantities_keep_the_file_values(self):
        first = self.dataset.datapoints.get(temperature=1100.0)
        self.assertEqual((first.pressure_quantity.value, first.pressure_quantity.units), (15.6, "atm"))
        self.assertEqual((first.temperature_quantity.value, first.temperature_quantity.units), (1100.0, "K"))
        delay = IgnitionDelayDatapoint.objects.get(datapoint=first)
        self.assertEqual((delay.ignition_delay_quantity.value, delay.ignition_delay_quantity.units), (250.0, "us"))

    def test_common_properties_in_si(self):
        common = CommonProperties.objects.get(dataset=self.dataset)
        self.assertAlmostEqual(common.pressure, 2.0e6)
        self.assertEqual(common.pressure_quantity.units, "bar")

    def test_unconvertible_unit_skips_the_datapoint(self):
        self.assertFalse(self.dataset.datapoints.filter(temperature=900.0).exists())
        self.assertIn("furlong", self.err.getvalue())

    def test_range_filter_finds_the_si_values(self):
        delays = IgnitionDelayDatapoint.objects.filter(datapoint__dataset=self.dataset)
        self.assertEqual(delays.filter(ignition_delay__lte=1e-3).count(), 1)
        self.assertEqual(delays.filter(ignition_delay__gte=1.0).count(), 0)
