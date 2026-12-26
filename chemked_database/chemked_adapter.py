"""Attribute access to a ChemKED dict, for the upload preview and the suggested file name.

The upload views read the reference, apparatus, composition and datapoints of a ChemKED file
(written by a user or converted from ReSpecTh XML by PyKED) through this wrapper. It gives the
ChemKED 0.5 keys only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

VALUE_UNIT_RE = re.compile(r"^\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s*(.*)$")


def _parse_chemked_value(raw):
    """Parse a ChemKED value entry like ['700 K'] or ['1.5 atm', {unc dict}].

    Returns (numeric_value, units, unc_dict_or_None).
    """
    if raw is None:
        return None, '', None
    if isinstance(raw, list):
        if not raw:
            return None, '', None
        first = raw[0]
        if isinstance(first, (int, float)):
            val, units = float(first), ''
        elif isinstance(first, str):
            m = VALUE_UNIT_RE.match(first)
            if m:
                val, units = float(m.group(1)), m.group(2).strip()
            else:
                return None, '', None
        else:
            return None, '', None
        unc = raw[1] if len(raw) > 1 and isinstance(raw[1], dict) else None
        return val, units, unc
    if isinstance(raw, (int, float)):
        return float(raw), '', None
    if isinstance(raw, str):
        m = VALUE_UNIT_RE.match(raw)
        if m:
            return float(m.group(1)), m.group(2).strip(), None
    return None, '', None


@dataclass
class _Author:
    name: str = ''
    orcid: str = ''


@dataclass
class _Reference:
    doi: str = ''
    journal: str = ''
    volume: str = ''
    pages: str = ''
    year: Optional[int] = None
    detail: str = ''
    authors: List[_Author] = field(default_factory=list)


@dataclass
class _Apparatus:
    kind: str = ''
    institution: str = ''
    facility: str = ''


@dataclass
class _CompositionComponent:
    species_name: str = ''
    amount: float = 0.0
    amount_units: str = 'mole fraction'
    inchi: str = ''
    smiles: str = ''


@dataclass
class _Composition:
    kind: str = 'mole fraction'
    species: List[_CompositionComponent] = field(default_factory=list)


@dataclass
class _CommonProperty:
    name: str = ''
    value: Any = None
    units: str = ''


@dataclass
class _DataPoint:
    values: Dict[str, Any] = field(default_factory=dict)
    composition: Optional[_Composition] = None


def _composition(block: Optional[Dict[str, Any]]) -> Optional[_Composition]:
    """A ChemKED composition block as a _Composition, or None."""
    if not isinstance(block, dict):
        return None
    kind = block.get('kind', 'mole fraction')
    species = []
    for sp in block.get('species') or []:
        amount_raw = sp.get('amount') or []
        if isinstance(amount_raw, list) and amount_raw:
            amount = float(amount_raw[0])
        elif isinstance(amount_raw, (int, float)):
            amount = float(amount_raw)
        else:
            amount = 0.0
        species.append(_CompositionComponent(
            species_name=sp.get('species-name', ''),
            amount=amount,
            amount_units=kind,
            inchi=sp.get('InChI', ''),
            smiles=sp.get('SMILES', ''),
        ))
    return _Composition(kind=kind, species=species)


class ChemKEDDictAdapter:
    """Wraps a ChemKED dict to give its keys as attributes."""

    def __init__(self, d: Dict[str, Any]):
        self._d = d

    # -- Scalar metadata ------------------------------------------------

    @property
    def file_type(self):
        """'experiment' for a ChemKED file (ReSpecTh's other file types are not imported)."""
        return self._d.get('file-type', 'experiment')

    @property
    def file_author(self):
        authors = self._d.get('file-authors') or []
        if authors:
            return authors[0].get('name', '')
        return ''

    @property
    def file_version(self):
        return str(self._d.get('file-version', '0'))

    @property
    def method(self):
        return self._d.get('method', '')

    @property
    def experiment_type(self):
        return self._d.get('experiment-type', '')

    @property
    def apparatus_kind(self):
        app = self._d.get('apparatus') or {}
        if isinstance(app, dict):
            return app.get('kind', '')
        return ''

    @property
    def comments(self):
        return self._d.get('comments') or []

    # -- Apparatus -------------------------------------------------------

    @property
    def apparatus(self):
        app = self._d.get('apparatus')
        if not app:
            return None
        return _Apparatus(
            kind=app.get('kind', ''),
            institution=app.get('institution', ''),
            facility=app.get('facility', ''),
        )

    # -- Reference -------------------------------------------------------

    @property
    def reference(self):
        ref = self._d.get('reference')
        if not ref:
            return None
        authors = [_Author(name=a.get('name', ''), orcid=a.get('ORCID', ''))
                   for a in ref.get('authors', [])]
        year = ref.get('year')
        if year is not None:
            try:
                year = int(year)
            except (ValueError, TypeError):
                year = None
        return _Reference(
            doi=ref.get('doi', ''),
            journal=ref.get('journal', ''),
            volume=str(ref.get('volume', '')),
            pages=ref.get('pages', ''),
            year=year,
            detail=ref.get('detail', ''),
            authors=authors,
        )

    # -- Composition -----------------------------------------------------

    @property
    def initial_composition(self):
        """The species of the common composition (empty when the file gives none)."""
        common = self._d.get('common-properties') or {}
        composition = _composition(common.get('composition'))
        return composition.species if composition else []

    # -- Common properties ------------------------------------------------

    @property
    def common_properties(self):
        common = self._d.get('common-properties') or {}
        result = []
        for key, val in common.items():
            if key in ('composition', 'ignition-type'):
                continue
            parsed_val, units, _unc = _parse_chemked_value(val)
            result.append(_CommonProperty(
                name=key.replace('-', ' '),
                value=parsed_val,
                units=units,
            ))
        return result

    # -- Datapoints ------------------------------------------------------

    @property
    def datapoints(self):
        """The datapoints, each with its numeric values by ChemKED key and its composition."""
        result = []
        for dp in self._d.get('datapoints') or []:
            values = {}
            for key, raw in dp.items():
                val, _units, _unc = _parse_chemked_value(raw)
                if val is not None:
                    values[key] = val
            result.append(_DataPoint(values=values, composition=_composition(dp.get('composition'))))
        return result

    # -- Raw dict access -------------------------------------------------

    @property
    def raw(self):
        """Direct access to the underlying ChemKED dict."""
        return self._d
