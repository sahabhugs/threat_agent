"""Strict local JSON loading for scoring-standard infrastructure only."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .local_paths import local_path
from .scoring_standard import ScoringStandard, ScoringStandardError


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ScoringStandardError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _reject_constant(value):
    raise ScoringStandardError(f'non-finite JSON number: {value}')


class ScoringStandardLoader:
    """Load metadata without approving it or connecting it to the Agent.

    Approval metadata is supplied by the owner, never inferred from file presence.
    """

    def load(self, path):
        try:
            text = Path(path).read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError) as exc:
            raise ScoringStandardError('cannot read scoring standard as UTF-8') from exc
        return self.loads(text)

    def loads(self, text):
        if not isinstance(text, str):
            raise ScoringStandardError('standard JSON must be text')
        try:
            document = json.loads(text, object_pairs_hook=_unique_object,
                                  parse_constant=_reject_constant)
            standard = ScoringStandard.from_dict(document)
        except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
            raise ScoringStandardError('invalid scoring standard JSON') from exc
        return standard


def scoring_standard_from_env(environ=None):
    """Load explicitly configured local data; never auto-select a draft file."""
    values = os.environ if environ is None else environ
    path = values.get('AGENT_SCORING_STANDARD_PATH', '').strip()
    if not path:
        return None
    return ScoringStandardLoader().load(local_path(path))
