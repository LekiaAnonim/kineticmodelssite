from django.test import TestCase

from chemked_database.utils.chemistry import rdkit_available

from .chemked_adapter import ChemKEDDictAdapter, _parse_chemked_value
from .import_dispatcher import create_experiment_extension
from .models import (
	CHEMKED_VERSION,
	Apparatus,
	ApparatusKind,
	CommonProperties,
	Composition,
	CompositionKind,
	CompositionSpecies,
	ExperimentDataset,
	ExperimentDatapoint,
	ExperimentType,
	FileAuthor,
	LaminarBurningVelocityMeasurementDatapoint,
	IgnitionDelayDatapoint,
	IgnitionTarget,
	IgnitionType,
	ReferenceAuthor,
	SpeciesThermo,
	SpeciationMeasurementDatapoint,
	ConcentrationProfile,
	TimeHistory,
	TimeHistoryType,
	UncertaintyType,
	ValueWithUnit,
	VolumeHistory,
)


class ChemKEDModelTests(TestCase):
	def setUp(self):
		self.apparatus = Apparatus.objects.create(
			kind=ApparatusKind.RCM,
			institution="Test Institute",
			facility="RCM-1",
		)
		self.dataset = ExperimentDataset.objects.create(
			chemked_file_path="rcm_test_001.yaml",
			file_version=0,
			chemked_version=CHEMKED_VERSION,
			experiment_type=ExperimentType.IGNITION_DELAY,
			reference_year=2020,
			apparatus=self.apparatus,
		)
		self.common_properties = CommonProperties.objects.create(
			dataset=self.dataset,
			composition=None,
			ignition_target=IgnitionTarget.PRESSURE,
			ignition_type=IgnitionType.DDT_MAX,
			pressure=101325.0,
		)
		composition = Composition.objects.create(kind=CompositionKind.MOLE_FRACTION)
		CompositionSpecies.objects.create(
			composition=composition,
			species_name="CH4",
			inchi="InChI=1S/CH4/h1H4",
			amount=0.05,
		)
		CompositionSpecies.objects.create(
			composition=composition,
			species_name="O2",
			inchi="InChI=1S/O2/c1-2",
			amount=0.21,
		)
		CompositionSpecies.objects.create(
			composition=composition,
			species_name="N2",
			inchi="InChI=1S/N2/c1-2",
			amount=0.74,
		)
		self.common_properties.composition = composition
		self.common_properties.save()

	def test_common_properties_fallback(self):
		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset,
			temperature=950.0,
			pressure=101325.0,
		)
		IgnitionDelayDatapoint.objects.create(
			datapoint=datapoint,
			ignition_delay=0.003,
		)

		self.assertEqual(datapoint.get_ignition_target(), IgnitionTarget.PRESSURE)
		self.assertEqual(datapoint.get_ignition_type(), IgnitionType.DDT_MAX)
		self.assertEqual(datapoint.get_composition_kind(), CompositionKind.MOLE_FRACTION)
		self.assertEqual(datapoint.get_composition(), self.common_properties.composition)

	def test_datapoint_overrides(self):
		composition = Composition.objects.create(kind=CompositionKind.MASS_FRACTION)
		CompositionSpecies.objects.create(
			composition=composition,
			species_name="H2",
			inchi="InChI=1S/H2/h1H",
			amount=0.1,
		)
		CompositionSpecies.objects.create(
			composition=composition,
			species_name="O2",
			inchi="InChI=1S/O2/c1-2",
			amount=0.3,
		)
		CompositionSpecies.objects.create(
			composition=composition,
			species_name="N2",
			inchi="InChI=1S/N2/c1-2",
			amount=0.6,
		)

		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset,
			temperature=900.0,
			pressure=150000.0,
			composition=composition,
		)
		IgnitionDelayDatapoint.objects.create(
			datapoint=datapoint,
			ignition_delay=0.002,
			ignition_target=IgnitionTarget.OH,
			ignition_type=IgnitionType.MAX,
		)

		self.assertEqual(datapoint.get_ignition_target(), IgnitionTarget.OH)
		self.assertEqual(datapoint.get_ignition_type(), IgnitionType.MAX)
		self.assertEqual(datapoint.get_composition_kind(), CompositionKind.MASS_FRACTION)
		self.assertEqual(datapoint.get_composition(), datapoint.composition)

	def test_time_and_volume_history(self):
		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset,
			temperature=1000.0,
			pressure=202650.0,
		)
		IgnitionDelayDatapoint.objects.create(
			datapoint=datapoint,
			ignition_delay=0.004,
		)

		time_history = TimeHistory.objects.create(
			datapoint=datapoint,
			history_type=TimeHistoryType.VOLUME,
			time_units="s",
			quantity_units="cm^3",
			values=[[0.0, 100.0], [0.01, 50.0], [0.02, 30.0]],
		)
		volume_history = VolumeHistory.objects.create(
			datapoint=datapoint,
			time_units="s",
			volume_units="cm^3",
			values=[[0.0, 100.0], [0.01, 60.0], [0.02, 35.0]],
		)

		self.assertEqual(time_history.num_points, 3)
		self.assertEqual(len(volume_history.values), 3)

	def test_composition_species_optional_fields(self):
		composition = Composition.objects.create(kind=CompositionKind.MOLE_FRACTION)
		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset,
			temperature=1100.0,
			pressure=150000.0,
			composition=composition,
		)
		IgnitionDelayDatapoint.objects.create(
			datapoint=datapoint,
			ignition_delay=0.001,
		)

		species = CompositionSpecies.objects.create(
			composition=composition,
			species_name="CH4",
			inchi="InChI=1S/CH4/h1H4",
			amount=0.05,
			amount_uncertainty=0.002,
			amount_uncertainty_type="relative",
			atomic_composition=[{"element": "C", "amount": 1}, {"element": "H", "amount": 4}],
		)

		self.assertEqual(species.species_name, "CH4")
		self.assertIsNotNone(species.atomic_composition)

		thermo = SpeciesThermo.objects.create(
			species=species,
			t_range_1="300",
			t_range_2="1000",
			t_range_3="3000",
			coeff_1=1.0,
			coeff_2=1.0,
			coeff_3=1.0,
			coeff_4=1.0,
			coeff_5=1.0,
			coeff_6=1.0,
			coeff_7=1.0,
			coeff_8=1.0,
			coeff_9=1.0,
			coeff_10=1.0,
			coeff_11=1.0,
			coeff_12=1.0,
			coeff_13=1.0,
			coeff_14=1.0,
		)

		self.assertEqual(thermo.t_range_1, "300")

	def test_laminar_burning_velocity_extension(self):
		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset,
			temperature=700.0,
			pressure=101325.0,
		)
		lbv = LaminarBurningVelocityMeasurementDatapoint.objects.create(
			datapoint=datapoint,
			laminar_burning_velocity=0.35,
			laminar_burning_velocity_quantity=ValueWithUnit.objects.create(
				value=0.35, units='m/s',
				uncertainty=0.02, uncertainty_type='relative',
			),
		)

		self.assertEqual(lbv.laminar_burning_velocity, 0.35)

	def test_speciation_measurement_extension(self):
		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset,
			temperature=1200.0,
			pressure=101325.0,
		)
		measurement = SpeciationMeasurementDatapoint.objects.create(datapoint=datapoint)
		tracked = CompositionSpecies.objects.create(species_name="CO", amount=None)
		profile = ConcentrationProfile.objects.create(
			measurement=measurement,
			species=tracked,
			quantity_units="mole fraction",
			values=[[0.0, 0.01], [0.001, 0.009]],
		)

		self.assertEqual(profile.species.species_name, "CO")

	def test_dispatcher_creates_extensions(self):
		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset,
			temperature=800.0,
			pressure=101325.0,
		)

		ignition = create_experiment_extension(
			datapoint,
			ExperimentType.IGNITION_DELAY,
			{"ignition_delay": 0.005},
		)
		self.assertIsInstance(ignition, IgnitionDelayDatapoint)

		flame = create_experiment_extension(
			datapoint,
			ExperimentType.LAMINAR_BURNING_VELOCITY,
			{"laminar_burning_velocity": 0.4},
		)
		self.assertIsInstance(flame, LaminarBurningVelocityMeasurementDatapoint)

		measurement = create_experiment_extension(
			datapoint,
			ExperimentType.SPECIATION_MEASUREMENT,
			{"residence_time": 0.07},
		)
		self.assertIsInstance(measurement, SpeciationMeasurementDatapoint)

	def test_inchi_inference_helpers(self):
		if not rdkit_available():
			self.skipTest("RDKit not available")
		composition = Composition.objects.create(kind=CompositionKind.MOLE_FRACTION)
		species = CompositionSpecies.objects.create(
			composition=composition,
			species_name="C2H6O",
			inchi="InChI=1S/C2H6O/c1-2-3/h3H,2H2,1H3",
			amount=0.1,
		)
		self.assertTrue(species.smiles)
		self.assertTrue(any(item["element"] == "C" for item in species.atomic_composition or []))

	def test_value_with_unit_links(self):
		temperature_quantity = ValueWithUnit.objects.create(value=1200.0, units="kelvin")
		pressure_quantity = ValueWithUnit.objects.create(value=1.5, units="bar")

		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset,
			temperature=temperature_quantity.value,
			pressure=pressure_quantity.value,
			temperature_quantity=temperature_quantity,
			pressure_quantity=pressure_quantity,
		)

		self.assertEqual(datapoint.temperature_quantity.units, "kelvin")
		self.assertEqual(datapoint.pressure_quantity.units, "bar")


class ValueWithUnitESDFieldsTests(TestCase):
	"""Tests for ValueWithUnit inline evaluated standard deviation fields."""

	def test_value_with_unit_esd_fields(self):
		vu = ValueWithUnit.objects.create(
			value=1200.0,
			units='K',
			evaluated_standard_deviation=15.0,
			evaluated_standard_deviation_type=UncertaintyType.ABSOLUTE,
			evaluated_standard_deviation_sourcetype='estimated',
			evaluated_standard_deviation_method='generic uncertainty',
		)

		vu.refresh_from_db()
		self.assertAlmostEqual(vu.evaluated_standard_deviation, 15.0)
		self.assertEqual(vu.evaluated_standard_deviation_type, UncertaintyType.ABSOLUTE)
		self.assertEqual(vu.evaluated_standard_deviation_method,
		                 'generic uncertainty')

	def test_value_with_unit_uncertainty_bound(self):
		"""Test that symmetric uncertainty is stored in the uncertainty field (no bound)."""
		vu = ValueWithUnit.objects.create(
			value=5.0,
			units='atm',
			uncertainty=0.5,
			uncertainty_type=UncertaintyType.ABSOLUTE,
		)

		vu.refresh_from_db()
		self.assertAlmostEqual(vu.uncertainty, 0.5)
		self.assertIsNone(vu.upper_uncertainty)
		self.assertIsNone(vu.lower_uncertainty)

	def test_value_with_unit_upper_lower_uncertainty(self):
		"""Test upper/lower uncertainty fields on ValueWithUnit (PyKED convention)."""
		vu = ValueWithUnit.objects.create(
			value=10.0,
			units='K',
			upper_uncertainty=2.0,
			lower_uncertainty=3.0,
			uncertainty_type=UncertaintyType.ABSOLUTE,
		)

		vu.refresh_from_db()
		self.assertIsNone(vu.uncertainty)
		self.assertAlmostEqual(vu.upper_uncertainty, 2.0)
		self.assertAlmostEqual(vu.lower_uncertainty, 3.0)


class CompositionSpeciesUncertaintyESDTests(TestCase):
	"""Tests for CompositionSpecies amount_uncertainty and amount_evaluated_standard_deviation fields."""

	def test_separate_uncertainty_and_esd(self):
		composition = Composition.objects.create(kind=CompositionKind.MOLE_FRACTION)
		species = CompositionSpecies.objects.create(
			composition=composition,
			species_name='CH3OH',
			inchi='InChI=1S/CH4O/c1-2/h2H,1H3',
			amount=0.009,
			amount_uncertainty=0.10,
			amount_uncertainty_type=UncertaintyType.RELATIVE,
			amount_uncertainty_sourcetype='estimated',
			amount_evaluated_standard_deviation=0.000261,
			amount_evaluated_standard_deviation_type=UncertaintyType.ABSOLUTE,
			amount_evaluated_standard_deviation_sourcetype='estimated',
			amount_evaluated_standard_deviation_method='combined from scatter and reported uncertainty',
		)

		species.refresh_from_db()
		# Uncertainty fields
		self.assertAlmostEqual(species.amount_uncertainty, 0.10)
		self.assertEqual(species.amount_uncertainty_type, UncertaintyType.RELATIVE)
		self.assertEqual(species.amount_uncertainty_sourcetype, 'estimated')
		# ESD fields (separate)
		self.assertAlmostEqual(species.amount_evaluated_standard_deviation, 0.000261)
		self.assertEqual(species.amount_evaluated_standard_deviation_type, UncertaintyType.ABSOLUTE)
		self.assertEqual(species.amount_evaluated_standard_deviation_method,
		                 'combined from scatter and reported uncertainty')


class IgnitionAmountTests(TestCase):
	"""The ignition-type amount, given in common-properties or on a datapoint."""

	def setUp(self):
		self.dataset = ExperimentDataset.objects.create(
			chemked_file_path="amount_test.yaml",
			experiment_type=ExperimentType.IGNITION_DELAY,
			reference_year=2020,
		)
		CommonProperties.objects.create(
			dataset=self.dataset,
			ignition_target=IgnitionTarget.OH,
			ignition_type=IgnitionType.RELATIVE_CONCENTRATION,
			ignition_amount=0.5,
		)

	def _ignition(self, **fields):
		datapoint = ExperimentDatapoint.objects.create(
			dataset=self.dataset, temperature=1000.0, pressure=101325.0
		)
		return IgnitionDelayDatapoint.objects.create(datapoint=datapoint, ignition_delay=1e-3, **fields)

	def test_common_amount_applies(self):
		self.assertEqual(self._ignition().get_ignition_amount(), 0.5)

	def test_datapoint_amount_wins(self):
		self.assertEqual(self._ignition(ignition_amount=0.2).get_ignition_amount(), 0.2)


class AuthorOrderTests(TestCase):
	"""File and reference authors keep the order of the ChemKED file."""

	def test_order_is_kept(self):
		dataset = ExperimentDataset.objects.create(
			chemked_file_path="authors_test.yaml",
			experiment_type=ExperimentType.IGNITION_DELAY,
			reference_year=2020,
		)
		# Created in another order than the file gives them
		zed, amy = (FileAuthor.objects.create(name=name) for name in ("Zed", "Amy"))
		second, first = (ReferenceAuthor.objects.create(name=name) for name in ("B Second", "A First"))

		dataset.set_file_authors([zed, amy])
		dataset.set_reference_authors([second, first])

		self.assertEqual([a.name for a in dataset.ordered_file_authors()], ["Zed", "Amy"])
		self.assertEqual([a.name for a in dataset.ordered_reference_authors()], ["B Second", "A First"])

		dataset.set_file_authors([amy, zed])
		self.assertEqual([a.name for a in dataset.ordered_file_authors()], ["Amy", "Zed"])

	def test_same_author_in_other_datasets_is_listed_once(self):
		author = FileAuthor.objects.create(name="Shared")
		datasets = [
			ExperimentDataset.objects.create(
				chemked_file_path=f"shared_{i}.yaml",
				experiment_type=ExperimentType.IGNITION_DELAY,
				reference_year=2020,
			)
			for i in range(3)
		]
		for dataset in datasets:
			dataset.set_file_authors([author])

		self.assertEqual(list(datasets[0].ordered_file_authors()), [author])


class ChemKEDDictAdapterTests(TestCase):
	"""The adapter gives the ChemKED keys the upload preview and file naming read."""

	DOCUMENT = {
		"file-authors": [{"name": "Lab Author"}],
		"experiment-type": "ignition delay",
		"method": "laser absorption",
		"apparatus": {"kind": "shock tube", "institution": "Test U", "facility": "ST1"},
		"reference": {
			"doi": "10.1016/test", "journal": "Combust Flame", "year": 1998, "volume": 112,
			"authors": [{"name": "A Author", "ORCID": "0000-0000-0000-0000"}, {"name": "B Author"}],
		},
		"common-properties": {
			"pressure": ["1.5 atm"],
			"composition": {
				"kind": "mole fraction",
				"species": [
					{"species-name": "H2", "InChI": "1S/H2/h1H", "amount": [0.02]},
					{"species-name": "O2", "SMILES": "O=O", "amount": [0.01]},
				],
			},
			"ignition-type": {"target": "OH*", "type": "d/dt max"},
		},
		"datapoints": [{"temperature": ["1200 K"], "ignition-delay": ["100 us"]}],
	}

	def test_metadata(self):
		data = ChemKEDDictAdapter(self.DOCUMENT)
		self.assertEqual(data.file_type, "experiment")
		self.assertEqual(data.file_author, "Lab Author")
		self.assertEqual(data.method, "laser absorption")
		self.assertEqual(data.apparatus.kind, "shock tube")
		self.assertEqual(data.reference.year, 1998)
		self.assertEqual([a.name for a in data.reference.authors], ["A Author", "B Author"])

	def test_composition_and_datapoints(self):
		data = ChemKEDDictAdapter(self.DOCUMENT)
		self.assertEqual([c.species_name for c in data.initial_composition], ["H2", "O2"])
		self.assertEqual(data.initial_composition[1].smiles, "O=O")
		self.assertEqual([p.name for p in data.common_properties], ["pressure"])
		self.assertEqual(data.datapoints[0].values["temperature"], 1200.0)

	def test_parse_value(self):
		self.assertEqual(_parse_chemked_value(["1.5 atm"]), (1.5, "atm", None))
		self.assertEqual(_parse_chemked_value(["2 K", {"uncertainty": "1 K"}])[2], {"uncertainty": "1 K"})
		self.assertEqual(_parse_chemked_value(None), (None, "", None))
