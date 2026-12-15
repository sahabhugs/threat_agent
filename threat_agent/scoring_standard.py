"""Immutable scoring-standard documents, without scoring or approval decisions."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
import math
import re
from types import MappingProxyType
from typing import Optional


APPROVAL_STATUSES = ('UNCONFIRMED', 'DRAFT', 'APPROVED', 'REJECTED', 'RETIRED')
_FIELDS = frozenset((
    'standard_id', 'version', 'level_convention', 'score_definition',
    'criteria', 'exceptions', 'evidence_requirements', 'effective_date',
    'approval_status', 'source_document',
))


class ScoringStandardError(ValueError):
    """A standard document violates its structural or integrity contract."""


def _plain(value):
    """Copy JSON data, accepting the immutable representation as well."""
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ScoringStandardError('JSON object keys must be strings')
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ScoringStandardError('standard must contain only finite JSON data')


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ScoringStandardError(f'{label} must be a nonempty string')


@dataclass(frozen=True)
class ScoringStandard:
    standard_id: str
    version: str
    level_convention: str
    score_definition: Mapping
    criteria: tuple
    exceptions: tuple
    evidence_requirements: tuple
    effective_date: Optional[str]
    approval_status: str
    source_document: Mapping

    def __post_init__(self):
        document = self.to_dict()
        for field in ('standard_id', 'version', 'level_convention'):
            _text(document[field], field)
        if self.approval_status not in APPROVAL_STATUSES:
            raise ScoringStandardError('unknown approval_status')
        if self.effective_date is not None:
            if (not isinstance(self.effective_date, str)
                    or re.fullmatch(r'\d{4}-\d{2}-\d{2}', self.effective_date) is None):
                raise ScoringStandardError('effective_date must be YYYY-MM-DD or null')
            try:
                date.fromisoformat(self.effective_date)
            except ValueError as exc:
                raise ScoringStandardError('effective_date is not a valid date') from exc
        if not isinstance(self.score_definition, Mapping):
            raise ScoringStandardError('score_definition must be an object')
        for field in ('criteria', 'exceptions', 'evidence_requirements'):
            entries = getattr(self, field)
            if (not isinstance(entries, (list, tuple))
                    or any(not isinstance(item, Mapping) or not item for item in entries)):
                raise ScoringStandardError(f'{field} must be an array of nonempty objects')
        source = self.source_document
        if not isinstance(source, Mapping) or set(source) != {'path'}:
            raise ScoringStandardError('source_document requires exactly path')
        _text(source['path'], 'source_document.path')
        if self.approval_status == 'APPROVED' and (
                self.effective_date is None or not self.score_definition or not self.criteria):
            raise ScoringStandardError('APPROVED requires effective_date, score_definition and criteria')
        for field in ('score_definition', 'criteria', 'exceptions',
                      'evidence_requirements', 'source_document'):
            object.__setattr__(self, field, _freeze(document[field]))

    @classmethod
    def from_dict(cls, document):
        """Validate a standard document without derived identifiers."""
        if not isinstance(document, Mapping):
            raise ScoringStandardError('standard must be an object')
        document = _plain(document)
        unknown = set(document) - _FIELDS
        missing = _FIELDS - set(document)
        if unknown or missing:
            raise ScoringStandardError(
                f'invalid standard fields: unknown={sorted(unknown)}, missing={sorted(missing)}')
        return cls(**document)

    def to_dict(self):
        """Return an independent, JSON-serializable copy for audit or storage."""
        return {field: _plain(getattr(self, field)) for field in sorted(_FIELDS)}
