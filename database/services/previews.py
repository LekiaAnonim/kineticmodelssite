"""What the preview of a kinetic model shows without its page or a download: the counts of its
records, its source, and the first lines of its own CHEMKIN file.

The file is read line by line and only as far as the preview needs, so a 20 MB mechanism costs
no more than a small one. Converting it to Cantera YAML (ck2yaml) takes seconds, so the preview
shows the CHEMKIN text and links to the Cantera download.
"""

import os
import re
from dataclasses import dataclass, field

from django.conf import settings
from django.db.models import Count, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce

from database.services import exports

HEAD_LINES = 24          # lines from the top of the file
REACTION_LINES = 12      # lines from the REACTIONS keyword on
MAX_SCAN_LINES = 200_000  # a SPECIES block longer than this ends the search for REACTIONS
MAX_LINE_LENGTH = 160
_REACTIONS = re.compile(r"^\s*REAC(TIONS)?\b", re.IGNORECASE)


def count_of(model, fk="kinetic_model"):
    """An annotation: the number of *model* rows whose *fk* is the outer row (0 for none).

    A subquery for each count, so two counts over to-many relations do not multiply."""
    rows = (model.objects.filter(**{fk: OuterRef("pk")}).order_by().values(fk)
            .annotate(n=Count("pk")).values("n"))
    return Coalesce(Subquery(rows, output_field=IntegerField()), 0)


def with_counts(queryset):
    """Kinetic models with species_count and reaction_count, in the query that lists them."""
    from database.models import KineticsComment, SpeciesName

    return queryset.annotate(species_count=count_of(SpeciesName), reaction_count=count_of(KineticsComment))


@dataclass
class FileExcerpt:
    """The first lines of a file and the start of its REACTIONS block, with their line numbers."""
    name: str
    origin: str                          # "uploaded" or "RMG-models"
    head: list = field(default_factory=list)       # [(number, text)]
    reactions: list = field(default_factory=list)  # [(number, text)], after a gap
    truncated: bool = False              # the file goes on after the last line shown

    @property
    def gap(self):
        """The number of lines left out between the head and the REACTIONS block."""
        if not self.head or not self.reactions:
            return 0
        return self.reactions[0][0] - self.head[-1][0] - 1


def _reactions_file(kinetic_model):
    """(file name, open function, origin) of the model's own reactions file, or None. Reads nothing."""
    upload = kinetic_model.chemkin_reactions_file
    if upload:
        def open_upload():
            upload.open("rb")
            return upload
        return os.path.basename(upload.name), open_upload, "uploaded"
    root = getattr(settings, "RMG_MODELS_PATH", None)
    if not root or not kinetic_model.model_name:
        return None
    path = exports._import_sh_path(os.path.join(root, kinetic_model.model_name), "reactions")
    if not path:
        return None
    return os.path.basename(path), lambda: open(path, "rb"), "RMG-models"


def _text(line):
    text = line.decode("utf-8", errors="replace").rstrip("\r\n").expandtabs(4)
    return text if len(text) <= MAX_LINE_LENGTH else text[:MAX_LINE_LENGTH - 1] + "…"


def mechanism_excerpt(kinetic_model, head=HEAD_LINES, reactions=REACTION_LINES):
    """The first *head* lines of the model's own CHEMKIN reactions file and *reactions* lines from
    its REACTIONS keyword on, or None when Prometheus has no such file for the model."""
    found = _reactions_file(kinetic_model)
    if found is None:
        return None
    name, open_file, origin = found
    excerpt = FileExcerpt(name=name, origin=origin)
    reactions_at = None
    number = 0
    try:
        handle = open_file()
    except OSError:
        return None
    try:
        for number, line in enumerate(handle, start=1):
            if reactions_at is None and _REACTIONS.match(line.decode("latin-1")):
                reactions_at = number
            if number <= head:
                excerpt.head.append((number, _text(line)))
            elif reactions_at is not None and number < reactions_at + reactions:
                excerpt.reactions.append((number, _text(line)))
            elif reactions_at is not None or number > MAX_SCAN_LINES:
                break
    finally:
        handle.close()
    shown = (excerpt.reactions or excerpt.head or [(0, "")])[-1][0]
    excerpt.truncated = shown < number
    # The REACTIONS keyword in the head: the lines after it follow on without a gap
    if excerpt.reactions and excerpt.reactions[0][0] == excerpt.head[-1][0] + 1:
        excerpt.head.extend(excerpt.reactions)
        excerpt.reactions = []
    return excerpt
