"""Remove the second Authorship of an author on a source, then make the pair unique.

The RMG-models importer once made a new Author for every authorship, so a model imported twice
gave its source two copies of each author. 0001_merge_duplicate_authors then pointed both copies
at one Author, which left the same author on the same source twice. The importer now adds a
source's authors only when it creates the source (import_rmg_models.import_source).
"""

from django.db import migrations, models


def remove_duplicate_authorships(apps, schema_editor):
    """Keep each author's first place on a source (lowest order, then lowest id) and delete the rest."""
    Authorship = apps.get_model('database', 'Authorship')
    seen, duplicates = set(), []
    rows = Authorship.objects.order_by('source_id', 'author_id', 'order', 'id').values_list(
        'id', 'source_id', 'author_id')
    for pk, source_id, author_id in rows.iterator():
        if (source_id, author_id) in seen:
            duplicates.append(pk)
        else:
            seen.add((source_id, author_id))
    Authorship.objects.filter(pk__in=duplicates).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('database', '0024_kineticmodel_source_commit'),
    ]

    operations = [
        migrations.RunPython(remove_duplicate_authorships, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='authorship',
            constraint=models.UniqueConstraint(fields=('source', 'author'), name='unique_authorship_source_author'),
        ),
    ]
