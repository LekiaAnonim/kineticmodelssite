"""The publications that experimental datasets come from, and the search of datasets by them.

A ChemKED 0.5 reference gives a DOI, authors, journal, year, volume, pages and a free-text
detail, but no title. A publication is therefore keyed on its DOI, or, without one, on its year
and its citation (first author, journal, volume, pages): /chemked/publications/1999/mueller-
int-j-chem-kinet-31-705-724/. A kinetic-model source (database.Source) with the same DOI is the
same publication, and the two pages link to each other.
"""

import html
from collections import OrderedDict
from dataclasses import dataclass, field

from django.db.models import Max, Min, Q
from django.urls import reverse
from django.utils.text import slugify

from database.services.literature_search import (
    as_year, doi_exact_q, doi_q, is_doi, matching_reference_author_ids, normalize_doi, surname,
)

from .models import CommonProperties, DatasetReferenceAuthor, ExperimentDatapoint, ExperimentDataset


# Search ----------------------------------------------------------------------------------------

def species_datasets(text):
    """The datasets whose common or per-datapoint mixture has a species whose name contains *text*.

    Two subqueries rather than one join over both relations, so no dataset repeats."""
    return (Q(pk__in=CommonProperties.objects.filter(
                composition__species__species_name__icontains=text).values("dataset_id"))
            | Q(pk__in=ExperimentDatapoint.objects.filter(
                composition__species__species_name__icontains=text).values("dataset_id")))


def author_datasets(text):
    """The datasets with a reference author whose name matches *text* (see AuthorQuery)."""
    ids = matching_reference_author_ids(text)
    return Q(pk__in=DatasetReferenceAuthor.objects.filter(author_id__in=ids).values("dataset_id"))


def publication_datasets(text):
    """The datasets whose reference has *text* in its journal or detail, or whose publication has
    it in its title: the source the dataset links to, or a source with the same DOI."""
    from database.models import Source

    titled = Source.objects.filter(Q(source_title__icontains=text) | Q(journal_name__icontains=text))
    q = (Q(reference_journal__icontains=text) | Q(reference_detail__icontains=text)
         | Q(reference__in=titled))
    if html.escape(text, quote=False) != text:
        # Some imported journal names keep HTML entities: "Energy &amp; Fuels"
        q |= Q(reference_journal__icontains=html.escape(text, quote=False))
    for doi in {normalize_doi(doi) for doi in titled.exclude(doi="").values_list("doi", flat=True)}:
        if doi:
            q |= doi_exact_q("reference_doi", doi)
    return q


def dataset_query(text):
    """Q for the datasets that a free-text search finds: by a species of the mixture, a reference
    author, the DOI, the journal or detail of the reference, its year, the file path or the
    institution of the apparatus."""
    text = (text or "").strip()
    if not text:
        return Q()
    if is_doi(text):
        return doi_q("reference_doi", text)
    q = (species_datasets(text) | author_datasets(text) | publication_datasets(text)
         | Q(chemked_file_path__icontains=text) | Q(apparatus__institution__icontains=text))
    if as_year(text):
        q |= Q(reference_year=as_year(text))
    return q


def filter_datasets(queryset, q="", author="", doi="", publication=""):
    """The datasets of *queryset* that meet every search given, each once."""
    if q and q.strip():
        queryset = queryset.filter(dataset_query(q))
    if author and author.strip():
        queryset = queryset.filter(author_datasets(author.strip()))
    if doi and doi.strip():
        queryset = queryset.filter(doi_q("reference_doi", doi))
    if publication and publication.strip():
        queryset = queryset.filter(publication_datasets(publication.strip()))
    return queryset


# Publications ----------------------------------------------------------------------------------

def citation_slug(first_author, journal, volume, pages):
    """The key of a publication with no DOI, without its year."""
    parts = [surname(first_author), html.unescape(journal or ""), volume, pages]
    return slugify(" ".join(str(part) for part in parts if part))[:80].strip("-") or "reference"


@dataclass
class Publication:
    """A publication of experiments: the datasets whose references are the same paper."""
    doi: str = ""                      # bare and in lower case, or "" for a reference with no DOI
    year: int = None
    slug: str = ""                     # for a reference with no DOI
    journal: str = ""
    volume: int = None
    pages: str = ""
    dataset_ids: list = field(default_factory=list)
    authors: list = field(default_factory=list)       # names, in the order of the file
    experiment_types: list = field(default_factory=list)

    @property
    def url(self):
        if self.doi:
            return reverse("chemked_database:publication-doi", kwargs={"doi": self.doi})
        return reverse("chemked_database:publication", kwargs={"year": self.year, "slug": self.slug})

    @property
    def citation(self):
        """Journal, volume, pages and year, as one line."""
        parts = [self.journal, str(self.volume) if self.volume else "", self.pages]
        text = ", ".join(part for part in parts if part)
        return f"{text} ({self.year})" if text else str(self.year or "")

    @property
    def first_authors(self):
        """The authors as the kinetic-model lists cite them: "Burke", "Burke and Curran" or "Burke et al."."""
        if len(self.authors) > 2:
            return f"{surname(self.authors[0])} et al."
        return " and ".join(surname(name) for name in self.authors)


def _first_authors(dataset_ids):
    """{dataset id: its reference author names in the order of the file} for *dataset_ids*."""
    names = {}
    for dataset_id, name in (DatasetReferenceAuthor.objects.filter(dataset_id__in=dataset_ids)
                             .order_by("dataset_id", "position", "id").values_list("dataset_id", "author__name")):
        names.setdefault(dataset_id, []).append(name)
    return names


def group_publications(queryset):
    """The publications of the datasets in *queryset*, newest first, in two queries."""
    rows = list(queryset.order_by().values_list(
        "pk", "reference_doi", "reference_year", "reference_journal", "reference_volume", "reference_pages",
        "experiment_type"))
    no_doi = [row[0] for row in rows if not normalize_doi(row[1])]
    authors = _first_authors(no_doi)
    publications = OrderedDict()
    for pk, stored_doi, year, journal, volume, pages, experiment_type in rows:
        doi = normalize_doi(stored_doi)
        if doi:
            key = ("doi", doi)
        else:
            first = (authors.get(pk) or [""])[0]
            key = ("ref", year, citation_slug(first, journal, volume, pages))
        publication = publications.get(key)
        if publication is None:
            publication = publications[key] = Publication(
                doi=doi, year=year, slug="" if doi else key[2], journal=html.unescape(journal), volume=volume,
                pages=pages)
        publication.dataset_ids.append(pk)
        if experiment_type not in publication.experiment_types:
            publication.experiment_types.append(experiment_type)
        # A DOI's datasets can disagree on the journal or year; keep what the first one gives
        publication.journal = publication.journal or html.unescape(journal)
    return sorted(publications.values(), key=lambda p: (-(p.year or 0), p.journal.casefold(), p.doi or p.slug))


def fill_authors(publications):
    """Give each publication the authors of its first dataset, in one query."""
    firsts = {publication.dataset_ids[0]: publication for publication in publications if publication.dataset_ids}
    for dataset_id, names in _first_authors(list(firsts)).items():
        firsts[dataset_id].authors = names
    return publications


def publication_of(dataset, authors=None):
    """The Publication of one dataset (its first-author names fill the key of a reference with no
    DOI); *authors*, the dataset's reference author names in order, saves the query for them."""
    doi = normalize_doi(dataset.reference_doi)
    if authors is None:
        authors = [author.name for author in dataset.ordered_reference_authors()]
    slug = "" if doi else citation_slug(authors[0] if authors else "", dataset.reference_journal,
                                        dataset.reference_volume, dataset.reference_pages)
    return Publication(doi=doi, year=dataset.reference_year, slug=slug, journal=html.unescape(dataset.reference_journal),
                       volume=dataset.reference_volume, pages=dataset.reference_pages,
                       dataset_ids=[dataset.pk], authors=authors)


def datasets_of_doi(doi):
    """The datasets whose reference DOI is *doi* (bare, lower case)."""
    return ExperimentDataset.objects.filter(doi_exact_q("reference_doi", doi))


def datasets_of_citation(year, slug):
    """The datasets with no DOI whose reference has this year and citation key."""
    candidates = ExperimentDataset.objects.filter(reference_year=year)
    publications = [p for p in group_publications(candidates) if not p.doi and p.slug == slug]
    return ExperimentDataset.objects.filter(pk__in=publications[0].dataset_ids) if publications else None


def sources_of(doi, datasets=None):
    """The kinetic-model sources (database.Source) of the same publication: those with the DOI,
    and those the datasets link to."""
    from database.models import Source

    q = Q(pk__in=[])
    if doi:
        q |= doi_exact_q("doi", doi)
    if datasets is not None:
        q |= Q(pk__in=datasets.exclude(reference=None).values("reference_id"))
    return Source.objects.filter(q)


def datasets_of_source(source):
    """The datasets from the publication of a kinetic-model source: the same DOI, or linked to it."""
    q = Q(reference=source)
    doi = normalize_doi(source.doi)
    if doi:
        q |= doi_exact_q("reference_doi", doi)
    return ExperimentDataset.objects.filter(q)


def condition_ranges(datasets):
    """Temperature, pressure and equivalence-ratio ranges over the datapoints of *datasets*."""
    return ExperimentDatapoint.objects.filter(dataset__in=datasets).aggregate(
        min_temp=Min("temperature"), max_temp=Max("temperature"),
        min_pressure=Min("pressure"), max_pressure=Max("pressure"),
        min_phi=Min("equivalence_ratio"), max_phi=Max("equivalence_ratio"),
    )
