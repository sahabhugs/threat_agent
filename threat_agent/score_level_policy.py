"""Check candidate score/level consistency using explicitly supplied ranges."""
import math

from .scoring_standard_context import ScoringStandardContextBuilder


def finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


class ScoreLevelPolicy:
    def verify(self, candidate, scoring_standard):
        context = ScoringStandardContextBuilder().build(scoring_standard)
        return self._verify_with_context(candidate, context)

    def _verify_with_context(self, candidate, context):
        if context['status'] != 'AVAILABLE':
            return {'status': 'UNVERIFIABLE', 'reason_code': context['reason_code']}
        return self.verify_mapping(candidate, context['score_definition'].get('level_mapping'))

    def verify_mapping(self, candidate, mapping):
        score, level = candidate.get('risk_score'), candidate.get('level')
        if (not finite_number(score) or not 0 <= score <= 100
                or type(level) is not int or level not in range(1, 6)):
            return {'status': 'UNVERIFIABLE', 'reason_code': 'INVALID_SCORE_OR_LEVEL'}
        if mapping is None:
            return {'status': 'UNVERIFIABLE', 'reason_code': 'NO_APPROVED_SCORE_LEVEL_MAPPING'}
        if not self._valid_mapping(mapping):
            return {'status': 'UNVERIFIABLE', 'reason_code': 'INVALID_SCORE_LEVEL_MAPPING'}
        matched = next(row for row in mapping if (
            (score > row['minimum'] or score == row['minimum'] and row['include_minimum'])
            and (score < row['maximum'] or score == row['maximum'] and row['include_maximum'])
        ))
        expected = matched['level']
        return {'status': 'CONSISTENT' if level == expected else 'MISMATCH',
                'reason_code': 'SCORE_LEVEL_CONSISTENT' if level == expected else 'SCORE_LEVEL_MISMATCH',
                'expected_level': expected, 'candidate_level': level}

    @staticmethod
    def _valid_mapping(mapping):
        fields = {'level', 'minimum', 'maximum', 'include_minimum', 'include_maximum'}
        if not isinstance(mapping, list) or len(mapping) != 5:
            return False
        for row in mapping:
            if (not isinstance(row, dict) or set(row) != fields
                    or type(row['level']) is not int or row['level'] not in range(1, 6)
                    or not finite_number(row['minimum']) or not finite_number(row['maximum'])
                    or not 0 <= row['minimum'] < row['maximum'] <= 100
                    or type(row['include_minimum']) is not bool
                    or type(row['include_maximum']) is not bool):
                return False
        ordered = sorted(mapping, key=lambda row: row['minimum'])
        return (len({row['level'] for row in ordered}) == 5
                and ordered[0]['minimum'] == 0 and ordered[0]['include_minimum']
                and ordered[-1]['maximum'] == 100 and ordered[-1]['include_maximum']
                and all(left['maximum'] == right['minimum']
                        and left['include_maximum'] != right['include_minimum']
                        for left, right in zip(ordered, ordered[1:])))
