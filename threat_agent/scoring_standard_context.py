"""Project scoring-standard data into bounded assessment context, without scoring."""
from datetime import date, datetime, timezone

from .levels import LEVEL_CONVENTION, LEVEL_LABELS
from .scoring_standard import ScoringStandard, ScoringStandardError


class ScoringStandardContextBuilder:
    def build(self, standard, *, as_of=None):
        """Expose clauses only for an approved, effective, compatible standard.

        Approval is owner-supplied metadata. AVAILABLE means context can be
        supplied; it does not certify the rules or validate a candidate score.
        Source paths and source document prose are never included.
        """
        if as_of is None:
            as_of = datetime.now(timezone.utc).date()
        if type(as_of) is not date:
            raise ScoringStandardError('as_of must be a date')
        context = {'status': 'UNAVAILABLE', 'as_of_date': as_of.isoformat()}
        if standard is None:
            return {**context, 'reason_code': 'SCORING_STANDARD_NOT_CONFIGURED'}
        if not isinstance(standard, ScoringStandard):
            raise ScoringStandardError('standard must be ScoringStandard or None')
        context.update({
            'standard_id': standard.standard_id, 'version': standard.version,
            'approval_status': standard.approval_status,
            'effective_date': standard.effective_date,
            'level_convention': standard.level_convention,
        })
        if standard.approval_status != 'APPROVED':
            return {**context, 'reason_code': 'SCORING_STANDARD_NOT_APPROVED'}
        if standard.level_convention != LEVEL_CONVENTION:
            return {**context, 'reason_code': 'SCORING_STANDARD_LEVEL_CONVENTION_MISMATCH'}
        if date.fromisoformat(standard.effective_date) > as_of:
            return {**context, 'reason_code': 'SCORING_STANDARD_NOT_EFFECTIVE'}
        document = standard.to_dict()
        return {
            **context, 'status': 'AVAILABLE',
            'level_semantics': dict(LEVEL_LABELS),
            'score_definition': document['score_definition'],
            'evaluation_dimensions': document['criteria'],
            'exceptions': document['exceptions'],
            'evidence_requirements': document['evidence_requirements'],
        }
