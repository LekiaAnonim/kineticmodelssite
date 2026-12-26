"""Search kinetic models and experiments by their publication: author, DOI, title, journal, year.

Kinetic models have a source (database.Source) with authors in database.Author (first and last
name apart); experimental datasets give the reference of their ChemKED file, with each author
as one free-text name (chemked_database.ReferenceAuthor). The same person appears as
"S. M. Burke", "Burke, S. M.", "Burke, Sin{\\'{e}}ad M" or "Sinéad M. Burke", so names are matched
in Python after folding case, accents and LaTeX accents, not with SQL text lookups. The author
tables are small (hundreds to a few thousand rows): one query reads the names of a table.

A DOI is case-insensitive. A search accepts it bare ("10.1016/j.combustflame.2013.06.012"),
with "doi:" or as a doi.org link.
"""

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote, unquote

from django.db.models import Q

# The DOI syntax: "10." + a registrant code + "/" + a suffix with no white space
_DOI = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)
_DOI_LINK = re.compile(r"^\s*(?:https?://)?(?:dx\.)?(?:www\.)?doi\.org/|^\s*doi:\s*", re.IGNORECASE)
_YEAR = re.compile(r"^\s*(1[6-9]|2[0-9])\d\d\s*$")

# LaTeX accents of BibTeX-made names: {\'{e}}, \'e, {\"o}
_LATEX_ACCENT = re.compile(r"\\[`'^\"~=.uvHtcdbkr]\s*\{?\s*([A-Za-z])\s*\}?")
# Letters that Unicode does not split into a base letter and an accent
_LETTERS = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "þ": "th",
                          "ı": "i", "Ø": "o", "Ł": "l", "Đ": "d", "Æ": "ae", "Œ": "oe"})
_WORD_SPLIT = re.compile(r"[^\w']+")
_ET_AL = re.compile(r"\bet\.?\s+al\b\.?", re.IGNORECASE)
# A shorter word than this matches a name only when it is the whole name word ("Li" is not "Lin")
PREFIX_MIN = 4


def normalize_doi(text):
    """The bare DOI in *text*, in lower case, or "" when *text* has none."""
    match = _DOI.search(unquote(text or ""))
    return match.group(0).rstrip(".,;)]").lower() if match else ""


def _stored_forms(doi):
    """The ways a stored DOI can write *doi*: as it is, and URL-encoded ("<" as "%3C"), as some
    ChemKED files have the old SICI DOIs of Wiley."""
    return dict.fromkeys([doi, quote(doi, safe="/()[]:;-._+,")])


def doi_q(field, text):
    """Q for the rows whose DOI *field* is the DOI in *text*, or starts with it.

    The stored DOI can be bare or a link ("https://doi.org/10...", "doi:10..."). Text that is not
    a whole DOI ("10.1016/j.combustflame", "combustflame.2013") is matched as part of the DOI.
    """
    doi = normalize_doi(text)
    if doi:
        q = Q()
        for form in _stored_forms(doi):
            q |= (Q(**{f"{field}__istartswith": form}) | Q(**{f"{field}__icontains": f"doi.org/{form}"})
                  | Q(**{f"{field}__icontains": f"doi:{form}"}))
        return q
    part = _DOI_LINK.sub("", unquote(text or "")).strip()
    return Q(**{f"{field}__icontains": part}) if part else Q()


def doi_exact_q(field, doi):
    """Q for the rows whose DOI *field* is the bare DOI *doi* (from normalize_doi), in any form."""
    q = Q()
    for form in _stored_forms(doi):
        q |= (Q(**{f"{field}__iexact": form}) | Q(**{f"{field}__iendswith": f"doi.org/{form}"})
              | Q(**{f"{field}__iendswith": f"doi:{form}"}))
    return q


def is_doi(text):
    return bool(normalize_doi(text))


def as_year(text):
    """The year that *text* is (four digits, 1600 to 2999), or None."""
    return int(text) if text and _YEAR.match(str(text)) else None


def fold(text):
    """*text* without case, accents or LaTeX accent commands, for comparing names."""
    text = _LATEX_ACCENT.sub(r"\1", text or "").replace("{", "").replace("}", "").replace("\\", "")
    text = unicodedata.normalize("NFKD", text.translate(_LETTERS))
    return "".join(char for char in text if not unicodedata.combining(char)).casefold().translate(_LETTERS)


def _words(text):
    return [word.strip("'") for word in _WORD_SPLIT.split(fold(text)) if word.strip("'")]


@dataclass(frozen=True)
class Name:
    """A person's name as words: the surname and the given names (initials are one letter)."""
    surname: tuple
    given: tuple

    @property
    def words(self):
        return self.surname + self.given

    @classmethod
    def parse(cls, text):
        """Read "Last, First M.", "First M. Last", "F. M. Last" or "Last F M"."""
        text = _ET_AL.sub(" ", text or "")
        if "," in text:
            last, first = text.split(",", 1)
            surname, given = _words(last), _words(first)
            if surname:
                return cls(tuple(surname), tuple(given))
            text = first
        words = _words(text)
        if not words:
            return cls((), ())
        # "Burke S M": a surname followed by initials only
        if len(words) > 1 and len(words[0]) > 1 and all(len(word) == 1 for word in words[1:]):
            return cls((words[0],), tuple(words[1:]))
        return cls((words[-1],), tuple(words[:-1]))

    @classmethod
    def of(cls, first, last):
        """The name of an author recorded with the first and the last name apart."""
        if not last:
            return cls.parse(first)
        return cls(tuple(_words(last)), tuple(_words(first)))


def _word_matches(query_word, word):
    return word == query_word or (len(query_word) >= PREFIX_MIN and word.startswith(query_word))


def _given_matches(query_word, word):
    """A given name of the search against one of the name: initials match full names."""
    if query_word[0] != word[0]:
        return False
    return len(query_word) == 1 or len(word) == 1 or word.startswith(query_word) or query_word.startswith(word)


class AuthorQuery:
    """An author name as someone searches for it: "Burke", "S. M. Burke", "Burke, S.", "Sinéad Burke".

    A name matches when every surname word of the search is a word of the name (a word of at least
    PREFIX_MIN letters may be the start of one: "Burk" finds Burke), and the given names of the
    search agree with those of the name as far as both go, an initial matching any name with that
    letter: "S. M. Burke" finds "Burke, Sinéad M" and "S. Burke", not "Ultan Burke".
    """

    def __init__(self, text):
        self.text = (text or "").strip()
        name = Name.parse(self.text)
        self.readings = []
        if any(len(word) > 1 for word in name.surname):
            self.readings.append(name)
            # Two full words without a comma can be "Last First" too: "Burke Sinead"
            if "," not in self.text and len(name.given) == 1 and len(name.given[0]) > 1:
                self.readings.append(Name(name.given, name.surname))

    def __bool__(self):
        return bool(self.readings)

    def matches(self, name):
        words = name.words
        for reading in self.readings:
            if not all(any(_word_matches(query_word, word) for word in words) for query_word in reading.surname):
                continue
            if all(_given_matches(query_word, word) for query_word, word in zip(reading.given, name.given)):
                return True
        return False


def matching_author_ids(text):
    """IDs of the source authors (database.Author) whose name matches *text*."""
    from database.models import Author

    query = AuthorQuery(text)
    if not query:
        return []
    return [pk for pk, first, last in Author.objects.values_list("pk", "firstname", "lastname")
            if query.matches(Name.of(first, last))]


def matching_reference_author_ids(text):
    """IDs of the experiment reference authors (chemked_database.ReferenceAuthor) whose name matches."""
    from chemked_database.models import ReferenceAuthor

    query = AuthorQuery(text)
    if not query:
        return []
    return [pk for pk, name in ReferenceAuthor.objects.values_list("pk", "name") if query.matches(Name.parse(name))]


def surname(text):
    """The surname in a free-text author name, as written ("Burke, S. M." gives "Burke")."""
    text = _ET_AL.sub(" ", text or "").strip()
    if "," in text:
        return text.split(",", 1)[0].strip()
    parts = [part for part in re.split(r"[\s.]+", text) if part]
    if len(parts) > 1 and len(parts[0]) > 1 and all(len(part) == 1 for part in parts[1:]):
        return parts[0]
    return parts[-1] if parts else ""


# Kinetic models ------------------------------------------------------------------------------

def _sources_by_authors(author_ids):
    from database.models import Authorship

    return Authorship.objects.filter(author_id__in=author_ids).values("source_id")


def model_query(text):
    """Q for the kinetic models that a free-text search finds: by model name or PrIMe ID, the
    DOI, a source author, the title or journal of the source, or its year."""
    text = (text or "").strip()
    if not text:
        return Q()
    if is_doi(text):
        return doi_q("source__doi", text)
    q = (Q(model_name__icontains=text) | Q(prime_id__iexact=text)
         | Q(source__source_title__icontains=text) | Q(source__journal_name__icontains=text))
    if as_year(text):
        q |= Q(source__publication_year=str(as_year(text)))
    authors = matching_author_ids(text)
    if authors:
        q |= Q(source_id__in=_sources_by_authors(authors))
    return q


def filter_models(queryset, q="", author="", doi="", publication="", year=""):
    """The kinetic models of *queryset* that meet every search given. Each model appears once:
    the to-many author match is a subquery, and the other conditions are on the model's one source."""
    if q and q.strip():
        queryset = queryset.filter(model_query(q))
    if author and author.strip():
        queryset = queryset.filter(source_id__in=_sources_by_authors(matching_author_ids(author)))
    if doi and doi.strip():
        queryset = queryset.filter(doi_q("source__doi", doi))
    if publication and publication.strip():
        text = publication.strip()
        queryset = queryset.filter(Q(source__source_title__icontains=text) | Q(source__journal_name__icontains=text))
    if year and str(year).strip():
        queryset = queryset.filter(source__publication_year=str(year).strip())
    return queryset


def filter_sources(queryset, author="", doi=""):
    """The sources (publications) of *queryset* by author and by DOI."""
    if author and author.strip():
        queryset = queryset.filter(pk__in=_sources_by_authors(matching_author_ids(author)))
    if doi and doi.strip():
        queryset = queryset.filter(doi_q("doi", doi))
    return queryset
