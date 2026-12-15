"""Adapt validated Agent candidates to the documented section 6.1.3 payload."""
import copy
import math


class UnpublishableAssessment(ValueError):
    """The assessment cannot truthfully satisfy the section 6.1.3 contract."""


def _bounded_number(value, name, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UnpublishableAssessment(f'{name} must be numeric')
    try:
        value = float(value)
    except OverflowError as exc:
        raise UnpublishableAssessment(f'{name} is outside its documented range') from exc
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise UnpublishableAssessment(f'{name} is outside its documented range')
    return value


def build_threat_result(fusion, result, *, send_time_ms):
    if not isinstance(fusion, dict) or not isinstance(result, dict):
        raise UnpublishableAssessment('fusion and result must be objects')
    if result.get('status') not in ('ASSESSED', 'REQUIRES_REVIEW'):
        raise UnpublishableAssessment('assessment status has no publishable candidate')

    level = result.get('level')
    if isinstance(level, bool) or not isinstance(level, int) or level not in range(1, 6):
        raise UnpublishableAssessment('level must be an integer from 1 through 5')
    score = _bounded_number(result.get('risk_score'), 'risk_score', 0.0, 100.0)
    reasoning = result.get('reasoning')
    if not isinstance(reasoning, str) or not reasoning.strip():
        raise UnpublishableAssessment('assess_reasoning must not be empty')
    if isinstance(send_time_ms, bool) or not isinstance(send_time_ms, int) or send_time_ms < 0:
        raise UnpublishableAssessment('sendTime must be a non-negative integer')

    assessment = {
        'level': str(level),
        'score': int(score) if score.is_integer() else score,
        'assess_reasoning': reasoning.strip(),
    }
    if 'confidence' in result and result['confidence'] is not None:
        confidence = _bounded_number(result['confidence'], 'confidence', 0.0, 1.0)
        assessment['AI_confidence'] = confidence * 100.0
    target_type = fusion.get('target_type')
    if isinstance(target_type, int) and not isinstance(target_type, bool) and target_type in range(5):
        assessment['threat_type'] = str(target_type)

    output = copy.deepcopy(fusion)
    output['sendTime'] = send_time_ms
    output['threatAssessment'] = [assessment]
    validate_threat_result(output)
    return output


def validate_threat_result(document):
    if not isinstance(document, dict):
        raise UnpublishableAssessment('threat result must be an object')
    private_fields = {'message_id', 'status', 'agent', 'audit'} & document.keys()
    if private_fields:
        raise UnpublishableAssessment('private Agent envelope fields are not valid in section 6.1.3')
    send_time = document.get('sendTime')
    if isinstance(send_time, bool) or not isinstance(send_time, int) or send_time < 0:
        raise UnpublishableAssessment('sendTime must be a non-negative integer')
    target_id = document.get('target_id')
    if not isinstance(target_id, str) or not target_id.strip():
        raise UnpublishableAssessment('target_id must be a non-empty string')
    assessments = document.get('threatAssessment')
    if not isinstance(assessments, list) or len(assessments) != 1:
        raise UnpublishableAssessment('threatAssessment must contain exactly one result')
    assessment = assessments[0]
    if not isinstance(assessment, dict):
        raise UnpublishableAssessment('threatAssessment item must be an object')
    allowed_fields = {
        'level', 'threat_type', 'score', 'assess_reasoning', 'AI_confidence',
    }
    if set(assessment) - allowed_fields:
        raise UnpublishableAssessment('threatAssessment contains unsupported fields')
    if assessment.get('level') not in ('1', '2', '3', '4', '5'):
        raise UnpublishableAssessment('level must use the section 6.1.3 string convention')
    _bounded_number(assessment.get('score'), 'score', 0.0, 100.0)
    reasoning = assessment.get('assess_reasoning')
    if not isinstance(reasoning, str) or not reasoning.strip():
        raise UnpublishableAssessment('assess_reasoning must not be empty')
    if 'threat_type' in assessment and assessment['threat_type'] not in ('0', '1', '2', '3', '4'):
        raise UnpublishableAssessment('threat_type is outside the documented enumeration')
    if 'AI_confidence' in assessment:
        _bounded_number(assessment['AI_confidence'], 'AI_confidence', 0.0, 100.0)
    return document
