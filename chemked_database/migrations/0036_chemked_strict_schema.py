"""Make the ChemKED models hold PyKED's ChemKED schema and nothing else.

Removes the ReSpecTh fields and models, and limits the choices to the values the schema allows.
Adds the ChemKED keys the models had no place for (ignition-type amount, the uncertainty of a
time history), a position for each author, and the identifier keys each species file gives;
0037 fills the last two.
"""

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


IGNITION_TARGETS = [
    ('temperature', 'Temperature'), ('pressure', 'Pressure'), ('OH', 'OH'), ('OH*', 'OH*'),
    ('CH', 'CH'), ('CH*', 'CH*'), ('NH3', 'NH3'), ('CO2', 'CO2'), ('N2O', 'N2O'), ('CH4', 'CH4'),
    ('CO', 'CO'), ('H2O', 'H2O'), ('C2', 'C2'), ('O', 'O'), ('CH3OH', 'CH3OH'), ('CH3', 'CH3'),
    ('O2', 'O2'), ('soot', 'Soot'),
]
IGNITION_TYPES = [
    ('d/dt max', 'd/dt max'), ('max', 'max'), ('1/2 max', '1/2 max'), ('min', 'min'),
    ('d/dt max extrapolated', 'd/dt max extrapolated'),
    ('d/dt min extrapolated', 'd/dt min extrapolated'),
    ('relative concentration', 'Relative Concentration'), ('d/dt second max', 'd/dt second max'),
    ('concentration', 'Concentration'), ('relative increase', 'Relative Increase'),
]


class Migration(migrations.Migration):

    dependencies = [
        ('chemked_database', '0035_remove_non_chemked_data'),
    ]

    operations = [
        # --- Data that has no place in ChemKED ---
        migrations.DeleteModel(name='EvaluatedStandardDeviation'),
        migrations.DeleteModel(name='RateCoefficientDatapoint'),
        migrations.RemoveField(model_name='apparatus', name='mode'),
        migrations.RemoveField(model_name='commonproperties', name='reactor_volume_units'),
        migrations.RemoveField(model_name='commonproperties', name='residence_time_units'),
        migrations.RemoveField(model_name='compositionspecies', name='cas'),
        migrations.RemoveField(model_name='compositionspecies', name='chem_name'),
        migrations.RemoveField(model_name='experimentdatapoint', name='position'),
        migrations.RemoveField(model_name='experimentdatapoint', name='position_units'),
        migrations.RemoveField(model_name='experimentdatapoint', name='residence_time'),
        migrations.RemoveField(model_name='experimentdatapoint', name='residence_time_units'),
        migrations.RemoveField(model_name='experimentdataset', name='file_doi'),
        migrations.RemoveField(model_name='experimentdataset', name='first_publication_date'),
        migrations.RemoveField(model_name='experimentdataset', name='last_modification_date'),
        migrations.RemoveField(model_name='experimentdataset', name='reference_figure'),
        migrations.RemoveField(model_name='experimentdataset', name='reference_location'),
        migrations.RemoveField(model_name='experimentdataset', name='reference_table'),
        migrations.RemoveField(model_name='experimentdataset', name='reference_title'),
        migrations.RemoveField(model_name='experimentdataset', name='respecth_version'),
        migrations.RemoveField(model_name='laminarburningvelocitymeasurementdatapoint', name='stretch'),
        migrations.RemoveField(
            model_name='laminarburningvelocitymeasurementdatapoint', name='stretch_quantity'
        ),
        migrations.RemoveField(model_name='valuewithunit', name='sourcetype'),

        # --- ChemKED keys that had no field ---
        migrations.AddField(
            model_name='commonproperties',
            name='ignition_amount',
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='ignitiondelaydatapoint',
            name='ignition_amount',
            field=models.FloatField(
                blank=True, null=True,
                help_text='ignition-type amount: the threshold of a relative or absolute ignition criterion',
            ),
        ),
        # The old number never held a value; ChemKED gives the uncertainty as text with its units
        migrations.RemoveField(model_name='timehistory', name='uncertainty_value'),
        migrations.AddField(
            model_name='timehistory',
            name='uncertainty_value',
            field=models.CharField(
                blank=True, default='', max_length=100,
                help_text="Uncertainty of every row, as the file gives it (e.g. '0.5 bar')",
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='timehistory',
            name='uncertainty_column',
            field=models.PositiveSmallIntegerField(
                blank=True, null=True, help_text='Column of the rows that holds the uncertainty'
            ),
        ),
        migrations.AddField(
            model_name='timehistory',
            name='uncertainty_units',
            field=models.CharField(blank=True, max_length=20),
        ),

        # --- Choices: the values the ChemKED schema allows ---
        migrations.AlterField(
            model_name='apparatus',
            name='kind',
            field=models.CharField(
                choices=[
                    ('shock tube', 'Shock Tube'),
                    ('rapid compression machine', 'Rapid Compression Machine'),
                    ('jet stirred reactor', 'Jet Stirred Reactor'),
                    ('flow reactor', 'Flow Reactor'),
                    ('burner stabilized flame', 'Burner Stabilized Flame'),
                    ('counterflow twin flame', 'Counterflow Twin Flame'),
                    ('heat flux burner', 'Heat Flux Burner'),
                    ('bunsen burner', 'Bunsen Burner'),
                    ('outwardly propagating spherical flame', 'Outwardly Propagating Spherical Flame'),
                ],
                help_text='Type of apparatus', max_length=50,
            ),
        ),
        migrations.AlterField(
            model_name='experimentdataset',
            name='experiment_type',
            field=models.CharField(
                choices=[
                    ('ignition delay', 'Ignition Delay'),
                    ('laminar burning velocity measurement', 'Laminar Burning Velocity Measurement'),
                    ('speciation measurement', 'Speciation Measurement'),
                ],
                max_length=100,
            ),
        ),
        migrations.AlterField(
            model_name='auxiliaryprofile',
            name='independent_name',
            field=models.CharField(
                choices=[('distance', 'Distance'), ('time', 'Time')],
                help_text='Independent variable: distance or time', max_length=30,
            ),
        ),
        migrations.AlterField(
            model_name='commonproperties',
            name='ignition_target',
            field=models.CharField(blank=True, choices=IGNITION_TARGETS, max_length=20),
        ),
        migrations.AlterField(
            model_name='commonproperties',
            name='ignition_type',
            field=models.CharField(blank=True, choices=IGNITION_TYPES, max_length=50),
        ),
        migrations.AlterField(
            model_name='ignitiondelaydatapoint',
            name='ignition_target',
            field=models.CharField(
                blank=True, choices=IGNITION_TARGETS, max_length=20,
                help_text='Overrides dataset common ignition target if set',
            ),
        ),
        migrations.AlterField(
            model_name='ignitiondelaydatapoint',
            name='ignition_type',
            field=models.CharField(
                blank=True, choices=IGNITION_TYPES, max_length=50,
                help_text='Overrides dataset common ignition type if set',
            ),
        ),
        # Free text in ChemKED
        migrations.AlterField(
            model_name='compositionspecies',
            name='amount_evaluated_standard_deviation_method',
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AlterField(
            model_name='concentrationprofile',
            name='evaluated_standard_deviation_sourcetype',
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AlterField(
            model_name='concentrationprofile',
            name='uncertainty_sourcetype',
            field=models.CharField(blank=True, help_text='How the uncertainty was obtained', max_length=100),
        ),
        migrations.AlterField(
            model_name='valuewithunit',
            name='evaluated_standard_deviation_method',
            field=models.CharField(
                blank=True, max_length=100,
                help_text='How the standard deviation was evaluated (e.g. statistical scatter)',
            ),
        ),
        migrations.AlterField(
            model_name='valuewithunit',
            name='evaluated_standard_deviation_sourcetype',
            field=models.CharField(
                blank=True, max_length=100,
                help_text='How the evaluated standard deviation was obtained (e.g. estimated)',
            ),
        ),
        migrations.AlterField(
            model_name='valuewithunit',
            name='uncertainty_sourcetype',
            field=models.CharField(
                blank=True, max_length=100,
                help_text='How the uncertainty was obtained (e.g. reported, estimated)',
            ),
        ),

        # --- The reference block ---
        migrations.AlterField(
            model_name='experimentdataset',
            name='chemked_version',
            field=models.CharField(default='0.5.0', max_length=20),
        ),
        migrations.AlterField(
            model_name='experimentdataset',
            name='reference_volume',
            field=models.IntegerField(
                blank=True, null=True, validators=[django.core.validators.MinValueValidator(0)]
            ),
        ),
        migrations.AlterField(
            model_name='experimentdataset',
            name='reference_year',
            field=models.IntegerField(validators=[django.core.validators.MinValueValidator(1600)]),
        ),

        # --- Authors: a ChemKED author is a name and an optional ORCID; keep the file's order ---
        migrations.RemoveConstraint(model_name='fileauthor', name='unique_file_author_name'),
        migrations.AddConstraint(
            model_name='fileauthor',
            constraint=models.UniqueConstraint(fields=('name', 'orcid'), name='unique_file_author_name_orcid'),
        ),
        # The many-to-many tables stay; they become the tables of these models
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name='DatasetFileAuthor',
                    fields=[
                        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                        ('dataset', models.ForeignKey(
                            db_column='experimentdataset_id', on_delete=django.db.models.deletion.CASCADE,
                            to='chemked_database.experimentdataset',
                        )),
                        ('author', models.ForeignKey(
                            db_column='fileauthor_id', on_delete=django.db.models.deletion.CASCADE,
                            related_name='dataset_links', to='chemked_database.fileauthor',
                        )),
                    ],
                    options={
                        'db_table': 'chemked_datasets_file_authors',
                        'ordering': ['position', 'id'],
                        'unique_together': {('dataset', 'author')},
                    },
                ),
                migrations.CreateModel(
                    name='DatasetReferenceAuthor',
                    fields=[
                        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                        ('dataset', models.ForeignKey(
                            db_column='experimentdataset_id', on_delete=django.db.models.deletion.CASCADE,
                            to='chemked_database.experimentdataset',
                        )),
                        ('author', models.ForeignKey(
                            db_column='referenceauthor_id', on_delete=django.db.models.deletion.CASCADE,
                            related_name='dataset_links', to='chemked_database.referenceauthor',
                        )),
                    ],
                    options={
                        'db_table': 'chemked_datasets_reference_authors',
                        'ordering': ['position', 'id'],
                        'unique_together': {('dataset', 'author')},
                    },
                ),
                migrations.AlterField(
                    model_name='experimentdataset',
                    name='file_authors',
                    field=models.ManyToManyField(
                        blank=True, related_name='datasets', through='chemked_database.DatasetFileAuthor',
                        to='chemked_database.fileauthor',
                    ),
                ),
                migrations.AlterField(
                    model_name='experimentdataset',
                    name='reference_authors',
                    field=models.ManyToManyField(
                        blank=True, related_name='datasets', through='chemked_database.DatasetReferenceAuthor',
                        to='chemked_database.referenceauthor',
                    ),
                ),
            ],
        ),
        migrations.AddField(
            model_name='datasetfileauthor',
            name='position',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='datasetreferenceauthor',
            name='position',
            field=models.PositiveIntegerField(default=0),
        ),

        # --- Species identifiers: the one the file gives ---
        migrations.AddField(
            model_name='compositionspecies',
            name='chemked_identifiers',
            field=models.JSONField(
                blank=True, default=list,
                help_text='Identifier keys the ChemKED file gives (InChI, SMILES, atomic-composition)',
            ),
        ),
    ]
