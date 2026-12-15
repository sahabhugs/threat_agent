"""Independent score support checks; evidence presence never certifies a score."""
import copy
import re

from .claims import resolve_evidence_ref
from .scoring_standard_context import ScoringStandardContextBuilder


_STATUSES = {'SUPPORTED', 'PARTIAL', 'UNVERIFIABLE'}
_EVIDENCE_ROOTS = {'fusion', 'operation', 'normalized', 'trajectory_summary',
                   'derived_features', 'temporal_evidence', 'type_evidence'}


class ScoreValidityVerifier:
    def __init__(self, standard_validators=None):
        """Optional trusted code is registered by exact (id, version).

        No business validator is installed by default. Documents cannot name,
        import or execute code. A registered validator must independently report
        standard compliance and score validity, including exceptions and rules
        which generic evidence checks cannot interpret.
        """
        self._validators = dict(standard_validators or {})
        for key, validator in self._validators.items():
            if (not isinstance(key, tuple) or len(key) != 2
                    or any(not isinstance(part, str) or not part for part in key)
                    or not callable(validator)):
                raise ValueError('validators require (standard_id, version) and callable')

    def verify(self, candidate, evidence, scoring_standard):
        context = ScoringStandardContextBuilder().build(scoring_standard)
        return self._verify_with_context(candidate, evidence, scoring_standard, context)

    def _verify_with_context(self, candidate, evidence, scoring_standard, context):
        checks, missing = [], []

        def check(status, reason, **details):
            checks.append({'status': status, 'reason_code': reason, **details})

        def result(status, reason, compliance_status=None, compliance_reason=None):
            return {'status': status, 'reason_code': reason, 'checks': checks,
                    'missing_requirements': missing,
                    'standard_compliance': {
                        'status': compliance_status or status,
                        'reason_code': compliance_reason or reason}}

        if context['status'] != 'AVAILABLE':
            check('UNVERIFIABLE', context['reason_code'])
            return result('UNVERIFIABLE', context['reason_code'])
        excluded = evidence.get('assessment_scope', {}).get('excluded_fields', [])

        def allowed(ref):
            # Decode and re-encode to prevent escaped JSON pointers bypassing exclusions.
            if not isinstance(ref, str) or not ref.startswith('/'):
                return False
            parts = ref[1:].split('/')
            if any(re.search(r'~(?![01])', part) for part in parts):
                return False
            decoded = [part.replace('~1', '/').replace('~0', '~') for part in parts]
            if decoded[0] not in _EVIDENCE_ROOTS:
                return False
            canonical = '/' + '/'.join(part.replace('~', '~0').replace('/', '~1') for part in decoded)
            return not any(canonical == ref or canonical.startswith(ref + '/')
                           for ref in ['/operation/action_status'] + list(excluded))

        requirement_ids = set()
        for requirement in context['evidence_requirements']:
            identifier, ref = requirement.get('id'), requirement.get('ref')
            if (not isinstance(identifier, str) or not identifier.strip()
                    or identifier in requirement_ids or not allowed(ref)):
                check('UNVERIFIABLE', 'UNSUPPORTED_EVIDENCE_REQUIREMENT')
                missing.append({'id': identifier, 'ref': ref})
                continue
            requirement_ids.add(identifier)
            found, value = resolve_evidence_ref(evidence, ref)
            present = found and value is not None and not (
                isinstance(value, str) and not value.strip()
                or isinstance(value, (dict, list)) and not value)
            check('SUPPORTED' if present else 'PARTIAL',
                  'REQUIRED_EVIDENCE_PRESENT' if present else 'REQUIRED_EVIDENCE_MISSING',
                  requirement_id=identifier, ref=ref)
            if not present:
                missing.append({'id': identifier, 'ref': ref})

        allowed_refs, criterion_ids = set(), set()
        for criterion in context['evaluation_dimensions']:
            identifier, refs = criterion.get('id'), criterion.get('evidence_refs')
            if (not isinstance(identifier, str) or not identifier.strip()
                    or identifier in criterion_ids or not isinstance(refs, list)
                    or not refs or any(not allowed(ref) for ref in refs)):
                check('UNVERIFIABLE', 'UNSUPPORTED_SCORING_CRITERION')
                continue
            criterion_ids.add(identifier)
            allowed_refs.update(refs)
        for factor in candidate['key_factors']:
            for ref in factor['refs']:
                if not allowed(ref) or ref not in allowed_refs:
                    check('PARTIAL', 'SCORING_FACTOR_OUTSIDE_DECLARED_DIMENSIONS', ref=ref)
        if evidence.get('temporal_evidence', {}).get('sampling_status') == 'CONFLICTING_EVIDENCE':
            check('PARTIAL', 'TEMPORAL_EVIDENCE_CONFLICT')
        if evidence.get('type_evidence', {}).get('status') == 'CONFLICTING_EVIDENCE':
            check('PARTIAL', 'TARGET_TYPE_CONFLICT')
        if candidate['uncertainties']:
            check('PARTIAL', 'MODEL_REPORTED_UNCERTAINTY')
        if any(item['status'] != 'SUPPORTED' for item in checks):
            status = 'UNVERIFIABLE' if any(item['status'] == 'UNVERIFIABLE' for item in checks) else 'PARTIAL'
            return result(status, 'SCORING_EVIDENCE_OR_COVERAGE_GAP')
        key = (scoring_standard.standard_id, scoring_standard.version)
        validator = self._validators.get(key)
        if validator is None:
            check('UNVERIFIABLE', 'NO_STANDARD_SPECIFIC_SCORE_VALIDATOR')
            return result('PARTIAL', 'NO_STANDARD_SPECIFIC_SCORE_VALIDATOR', 'UNVERIFIABLE')
        try:
            # Keep a validator from changing the candidate, evidence or service state through inputs.
            validated = validator(copy.deepcopy(candidate), copy.deepcopy(evidence), scoring_standard)
            for field in ('score_standard_compliance', 'score_validity'):
                entry = validated[field]
                if (entry['status'] not in _STATUSES
                        or not isinstance(entry['reason_code'], str) or not entry['reason_code'].strip()):
                    raise ValueError('invalid standard validator result')
            compliance, validity = validated['score_standard_compliance'], validated['score_validity']
        except Exception:
            check('UNVERIFIABLE', 'STANDARD_SCORE_VALIDATOR_FAILED')
            return result('UNVERIFIABLE', 'STANDARD_SCORE_VALIDATOR_FAILED')
        check(compliance['status'], compliance['reason_code'], scope='score_standard_compliance')
        check(validity['status'], validity['reason_code'], scope='score_validity')
        status = validity['status']
        reason = validity['reason_code']
        if status == 'SUPPORTED' and compliance['status'] != 'SUPPORTED':
            status, reason = 'PARTIAL', 'SCORING_STANDARD_COMPLIANCE_NOT_SUPPORTED'
        return result(status, reason, compliance['status'], compliance['reason_code'])
