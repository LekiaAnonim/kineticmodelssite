"""Replace the HTML character references in stored references with their characters.

Datasets read from ChemKED files that kept the XML escapes of ReSpecTh ("Energy &amp; Fuels")
stored them as they were. sync_chemked now stores plain text (sync_chemked.plain_text); this
migration does the same to the rows stored before.
"""

import html
import re

from django.db import migrations
from django.db.models import Q

# A complete HTML character reference, as sync_chemked.HTML_ENTITY (a copy, so that the
# migration does not change when the command does)
HTML_ENTITY = re.compile(r"&([A-Za-z][A-Za-z0-9]*|#[0-9]+|#[xX][0-9A-Fa-f]+);")
REFERENCE_FIELDS = ('reference_doi', 'reference_journal', 'reference_pages', 'reference_detail')


def plain_text(value):
    return HTML_ENTITY.sub(lambda match: html.unescape(match.group(0)), value)


def unescape_dataset_references(apps, schema_editor):
    Dataset = apps.get_model('chemked_database', 'ExperimentDataset')
    has_entity = Q()
    for field in REFERENCE_FIELDS:
        has_entity |= Q(**{f'{field}__regex': HTML_ENTITY.pattern})
    datasets = list(Dataset.objects.filter(has_entity).only('pk', *REFERENCE_FIELDS))
    for dataset in datasets:
        for field in REFERENCE_FIELDS:
            setattr(dataset, field, plain_text(getattr(dataset, field)))
    Dataset.objects.bulk_update(datasets, REFERENCE_FIELDS, batch_size=500)


def unescape_author_names(apps, author_model, link_model):
    """Write each name of *author_model* as plain text.

    A name and ORCID are unique, so an author whose plain name is stored already is merged into
    that row: its datasets link to the row instead, at the same position.
    """
    Author = apps.get_model('chemked_database', author_model)
    Link = apps.get_model('chemked_database', link_model)
    for author in Author.objects.filter(name__regex=HTML_ENTITY.pattern).order_by('pk'):
        name = plain_text(author.name)
        twin = Author.objects.filter(name=name, orcid=author.orcid).exclude(pk=author.pk).first()
        if twin is None:
            author.name = name
            author.save(update_fields=['name'])
            continue
        for link in Link.objects.filter(author=author):
            if Link.objects.filter(dataset_id=link.dataset_id, author=twin).exists():
                link.delete()
            else:
                link.author = twin
                link.save(update_fields=['author'])
        if twin.person_id is None and author.person_id is not None:
            twin.person_id = author.person_id
            twin.save(update_fields=['person'])
        author.delete()


def unescape_reference_text(apps, schema_editor):
    unescape_dataset_references(apps, schema_editor)
    unescape_author_names(apps, 'ReferenceAuthor', 'DatasetReferenceAuthor')
    unescape_author_names(apps, 'FileAuthor', 'DatasetFileAuthor')


class Migration(migrations.Migration):

    dependencies = [
        ('chemked_database', '0037_fill_author_positions_and_identifiers'),
    ]

    operations = [
        migrations.RunPython(unescape_reference_text, migrations.RunPython.noop),
    ]
