"""Fill the fields 0036 added: the order of the authors and the identifier of each species."""

from django.db import migrations


def set_author_positions(apps, schema_editor):
    """The importer added each file's authors in file order, so the link ids give the order."""
    for name in ('DatasetFileAuthor', 'DatasetReferenceAuthor'):
        model = apps.get_model('chemked_database', name)
        links, dataset, position = [], None, 0
        for link in model.objects.order_by('dataset_id', 'id').only('id', 'dataset_id'):
            if link.dataset_id != dataset:
                dataset, position = link.dataset_id, 0
            link.position = position
            position += 1
            links.append(link)
        model.objects.bulk_update(links, ['position'], batch_size=2000)


def set_chemked_identifiers(apps, schema_editor):
    """The identifier each stored species took from its file.

    The importer derives SMILES and atomic-composition from an InChI, never an InChI from
    anything, so an InChI is the file's; without one, a SMILES is the file's, and so on.
    """
    Species = apps.get_model('chemked_database', 'CompositionSpecies')
    Species.objects.exclude(inchi='').update(chemked_identifiers=['InChI'])
    Species.objects.filter(inchi='').exclude(smiles='').update(chemked_identifiers=['SMILES'])
    Species.objects.filter(inchi='', smiles='', atomic_composition__isnull=False).update(
        chemked_identifiers=['atomic-composition']
    )


class Migration(migrations.Migration):

    dependencies = [
        ('chemked_database', '0036_chemked_strict_schema'),
    ]

    operations = [
        migrations.RunPython(set_author_positions, migrations.RunPython.noop),
        migrations.RunPython(set_chemked_identifiers, migrations.RunPython.noop),
    ]
