"""Remove the data that has no place in ChemKED, before 0036 changes the schema.

Deletes the datasets of experiment types ChemKED does not have, gives each apparatus a ChemKED
kind and each ignition target its ChemKED name, and stops if a dataset has no reference year,
which ChemKED requires. Postgres cannot change a table in the transaction that changed its rows,
so the data and the schema changes are separate migrations.
"""

from django.db import migrations

CHEMKED_TYPES = {'ignition delay', 'laminar burning velocity measurement', 'speciation measurement'}
CHEMKED_KINDS = {
    'shock tube', 'rapid compression machine', 'jet stirred reactor', 'flow reactor',
    'burner stabilized flame', 'counterflow twin flame', 'heat flux burner', 'bunsen burner',
    'outwardly propagating spherical flame',
}
# Kinds of the old choices that are a ChemKED kind with a detail added
KIND_MAP = {
    'stirred reactor': 'jet stirred reactor',
    'stirred reactor (quartz)': 'jet stirred reactor',
    'stirred reactor (fused silica)': 'jet stirred reactor',
    'stirred reaction': 'jet stirred reactor',
    'flow reactor (quartz)': 'flow reactor',
    'flow reactor (alumina)': 'flow reactor',
    'flow reactor (recrystallized alumina)': 'flow reactor',
}
# ReSpecTh names of the excited-state emission targets
TARGET_MAP = {'CHEX': 'CH*', 'OHEX': 'OH*'}


def remove_non_chemked_data(apps, schema_editor):
    """Delete the datasets of other experiment types and give each apparatus a ChemKED kind."""
    Dataset = apps.get_model('chemked_database', 'ExperimentDataset')
    Dataset.objects.exclude(experiment_type__in=CHEMKED_TYPES).delete()

    for name in ('CommonProperties', 'IgnitionDelayDatapoint'):
        model = apps.get_model('chemked_database', name)
        for old, new in TARGET_MAP.items():
            model.objects.filter(ignition_target=old).update(ignition_target=new)

    Apparatus = apps.get_model('chemked_database', 'Apparatus')
    unknown = []
    for apparatus in Apparatus.objects.exclude(kind__in=CHEMKED_KINDS):
        datasets = Dataset.objects.filter(apparatus=apparatus)
        if not datasets.exists():
            apparatus.delete()
            continue
        kind = KIND_MAP.get(apparatus.kind)
        if kind is None:
            unknown.append(f"{apparatus.pk} '{apparatus.kind}'")
            continue
        same = Apparatus.objects.filter(
            kind=kind, institution=apparatus.institution, facility=apparatus.facility
        ).first()
        if same:
            datasets.update(apparatus=same)
            apparatus.delete()
        else:
            apparatus.kind = kind
            apparatus.save(update_fields=['kind'])
    if unknown:
        raise RuntimeError(
            'Apparatus with a kind that is not a ChemKED kind, used by datasets: '
            + ', '.join(unknown) + '. Give them a ChemKED kind, then migrate again.'
        )


def check_reference_years(apps, schema_editor):
    """ChemKED requires reference: year; stop with the datasets that have none."""
    Dataset = apps.get_model('chemked_database', 'ExperimentDataset')
    missing = list(
        Dataset.objects.filter(reference_year__isnull=True).values_list('chemked_file_path', flat=True)[:20]
    )
    if missing:
        raise RuntimeError(
            'Datasets without a reference year (ChemKED requires one): ' + ', '.join(missing)
            + '. Ingest their files again or delete them, then migrate again.'
        )


class Migration(migrations.Migration):

    dependencies = [
        ('chemked_database', '0034_experimentdataset_source_commit'),
    ]

    operations = [
        migrations.RunPython(remove_non_chemked_data, migrations.RunPython.noop),
        migrations.RunPython(check_reference_years, migrations.RunPython.noop),
    ]
