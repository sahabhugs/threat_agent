"""Local trajectory compression and case-based retrieval primitives.

The vector is a deterministic behavior descriptor, not a calibrated model score.
"""
from __future__ import annotations

import copy
import json
import math
import re

from .levels import LEVEL_CONVENTION


SUMMARY_VERSION = 'trajectory-keyframes-v1'
EMBEDDING_VERSION = 'behavior-vector-v1'
CASE_POLICY_VERSION = 'standard-aware-cases-v1'
INCLUDED_CASE_STATUSES = frozenset({
    'MATCHED_CONTENT', 'MATCHED_VERSION_CONTENT_UNVERIFIED',
    'STANDARD_UNKNOWN', 'CURRENT_STANDARD_UNAVAILABLE',
})
NUMERIC_FIELDS = ('speed', 'heading', 'altitudeM', 'latitude', 'longitude',
                  'horizontalRangeM', 'distanceToDeviceM')
_SAFE_TOKEN = re.compile(r'[A-Za-z0-9_.:/-]{1,100}\Z')
_EVENT = re.compile(r'(?:起始点|结束点|急转弯\d+°|高度骤降\d+m|'
                    r'高度快速上升\d+m|速度骤增\d+m/s|速度骤降\d+m/s)\Z')
_EVENT_CATEGORIES = {'急转弯', '高度骤降', '高度快速上升', '速度骤增', '速度骤降'}
_ENUM_FEATURES = {
    'zone': {'core', 'primary', 'secondary', 'outside', 'civilian', 'industrial',
             'government-enterprise', 'school', 'military-protected', 'outdoor'},
    'source': {'human-review'},
    'flight_status': {'unknown', 'whitelisted', 'illegal-black-flight'},
    'countermeasure_capability': {'unknown', 'low', 'medium', 'high', 'strong'},
    'mission_phase': {'unknown', 'patrol', 'approach', 'hover', 'departure'},
}
_NUMERIC_FEATURES = {'distance_m', 'speed_m_s', 'altitude_m', 'confidence'}
_BOOLEAN_FEATURES = {'swarm'}
_TARGET_TYPES = {'UNKNOWN', 'UAV', 'CONSUMER_UAV', 'INDUSTRIAL_UAV',
                 'MODIFIED_UAV', 'MILITARY_UAV', 'BIRD'}
_NUMERIC_BOUNDS = {
    'speed': (0.0, None), 'heading': (0.0, 360.0),
    'altitudeM': (0.0, None), 'latitude': (-90.0, 90.0),
    'longitude': (-180.0, 180.0), 'horizontalRangeM': (0.0, None),
    'distanceToDeviceM': (0.0, None),
}
_SITUATION_BOUNDS = {
    'distance_m': (0.0, 10_000_000.0), 'speed_m_s': (0.0, 300.0),
    'altitude_m': (-500.0, 30_000.0), 'confidence': (0.0, 1.0),
}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _bounded(field, value):
    if not _number(value):
        return False
    lower, upper = _NUMERIC_BOUNDS[field]
    return value >= lower if upper is None else lower <= value <= upper


def _angle_delta(left, right):
    return abs((left - right + 180.0) % 360.0 - 180.0)


def _event_labels(previous, current):
    labels = []
    if _number(previous.get('heading')) and _number(current.get('heading')):
        turn = _angle_delta(current['heading'], previous['heading'])
        if turn >= 30.0:
            labels.append('急转弯{}°'.format(round(turn)))
    if _number(previous.get('altitudeM')) and _number(current.get('altitudeM')):
        altitude_delta = current['altitudeM'] - previous['altitudeM']
        if altitude_delta <= -20.0:
            labels.append('高度骤降{}m'.format(round(abs(altitude_delta))))
        elif altitude_delta >= 20.0:
            labels.append('高度快速上升{}m'.format(round(altitude_delta)))
    if _number(previous.get('speed')) and _number(current.get('speed')):
        speed_delta = current['speed'] - previous['speed']
        if speed_delta >= 10.0:
            labels.append('速度骤增{}m/s'.format(round(speed_delta)))
        elif speed_delta <= -10.0:
            labels.append('速度骤降{}m/s'.format(round(abs(speed_delta))))
    return labels


def _frame(row, events):
    result = {'timestamp': row['timestamp'], 'events': events}
    for name in NUMERIC_FIELDS:
        if _number(row.get(name)):
            result[name] = 0.0 if name == 'heading' and row[name] == 360 else row[name]
    return result


def compress_trajectory(history, current, max_keyframes=8, max_points=30):
    """Reduce a bounded raw trajectory to endpoints, extrema, and change points."""
    if type(max_keyframes) is not int or not 2 <= max_keyframes <= 12:
        raise ValueError('max_keyframes must be in [2,12]')
    rows = [copy.deepcopy(row) for row in list(history) + [current]
            if isinstance(row, dict) and type(row.get('timestamp')) is int]
    rows.sort(key=lambda row: row['timestamp'])
    rows = rows[-max_points:]
    if not rows:
        return {'version': SUMMARY_VERSION, 'sample_count': 0,
                'raw_points_considered': 0, 'keyframes': [], 'narrative': '无有效轨迹点',
                'event_counts': {}, 'events_omitted': 0, 'numeric_aggregates': {}}

    events = {index: _event_labels(rows[index - 1], rows[index])
              for index in range(1, len(rows))}
    endpoints = {0, len(rows) - 1}
    selected = set(endpoints)
    event_indexes = {index for index, labels in events.items() if labels}
    selected.update(event_indexes)
    extrema_indexes = set()
    for field in ('speed', 'altitudeM', 'distanceToDeviceM'):
        candidates = [(row[field], index) for index, row in enumerate(rows)
                      if _number(row.get(field))]
        if candidates:
            extrema_indexes.add(min(candidates)[1])
            extrema_indexes.add(max(candidates)[1])
    selected.update(extrema_indexes)

    if len(selected) > max_keyframes:
        selected = set(endpoints)
        extrema_queue = sorted(extrema_indexes - endpoints)
        event_queue = sorted(event_indexes - endpoints,
                             key=lambda index: (-len(events.get(index, [])), index))
        queues = [extrema_queue, event_queue] if extrema_queue else [event_queue]
        while len(selected) < max_keyframes and any(queues):
            for queue in list(queues):
                while queue and queue[0] in selected:
                    queue.pop(0)
                if queue and len(selected) < max_keyframes:
                    selected.add(queue.pop(0))
                if not queue:
                    queues.remove(queue)
    event_counts = {}
    for labels in events.values():
        for label in labels:
            category = re.sub(r'[\d°.m/s]+', '', label)
            event_counts[category] = event_counts.get(category, 0) + 1
    omitted = len(event_indexes - selected)
    aggregates = {}
    for field in NUMERIC_FIELDS:
        field_values = [(0.0 if field == 'heading' and row[field] == 360 else row[field])
                        for row in rows if _number(row.get(field))]
        if field_values:
            aggregates[field] = {
                'first': field_values[0], 'last': field_values[-1],
                'min': min(field_values), 'max': max(field_values),
            }
    keyframes = [_frame(rows[index], events.get(index) or
                        (['起始点'] if index == 0 else ['结束点']))
                 for index in sorted(selected)]
    end_ms = rows[-1]['timestamp']
    phrases = []
    for frame in keyframes:
        offset_s = max(0, round((end_ms - frame['timestamp']) / 1000.0))
        label = '、'.join(frame['events'])
        phrases.append('T-{}s {}'.format(offset_s, label))
    if omitted:
        phrases.append('另有{}个事件点未展开'.format(omitted))
    return {
        'version': SUMMARY_VERSION,
        'sample_count': len(rows),
        'raw_points_considered': len(rows),
        'window_start_ms': rows[0]['timestamp'],
        'window_end_ms': end_ms,
        'keyframes': keyframes,
        'narrative': ' -> '.join(phrases),
        'event_counts': event_counts,
        'events_omitted': omitted,
        'numeric_aggregates': aggregates,
    }


def behavior_vector(summary):
    """Create a fixed local vector for cosine retrieval without network dependencies."""
    frames = summary.get('keyframes', []) if isinstance(summary, dict) else []
    if not frames:
        return [0.0] * 18
    aggregates = summary.get('numeric_aggregates', {})
    speed = aggregates.get('speed', {})
    altitude = aggregates.get('altitudeM', {})
    distance = aggregates.get('distanceToDeviceM', {})
    duration = max(0, summary.get('window_end_ms', 0) - summary.get('window_start_ms', 0))
    heading = aggregates.get('heading', {}).get('last', 0.0)
    event_counts = summary.get('event_counts', {})
    return [
        min(summary.get('sample_count', 0), 30) / 30.0,
        min(duration, 120_000) / 120_000.0,
        speed.get('first', 0.0) / 100.0, speed.get('last', 0.0) / 100.0,
        speed.get('min', 0.0) / 100.0, speed.get('max', 0.0) / 100.0,
        math.sin(math.radians(heading)), math.cos(math.radians(heading)),
        altitude.get('first', 0.0) / 500.0, altitude.get('last', 0.0) / 500.0,
        altitude.get('min', 0.0) / 500.0, altitude.get('max', 0.0) / 500.0,
        distance.get('first', 0.0) / 5000.0, distance.get('last', 0.0) / 5000.0,
        float(event_counts.get('急转弯', 0)),
        float(event_counts.get('高度骤降', 0)),
        float(event_counts.get('高度快速上升', 0)),
        float(event_counts.get('速度骤增', 0) + event_counts.get('速度骤降', 0)),
    ]


def cosine_similarity(left, right):
    if (len(left) != len(right) or not left
            or any(not _number(value) for value in list(left) + list(right))):
        raise ValueError('embedding dimensions do not match')
    left_scale = max(abs(value) for value in left)
    right_scale = max(abs(value) for value in right)
    if left_scale == 0.0 or right_scale == 0.0:
        return 0.0
    scaled_left = [value / left_scale for value in left]
    scaled_right = [value / right_scale for value in right]
    left_norm = math.hypot(*scaled_left)
    right_norm = math.hypot(*scaled_right)
    cosine = math.fsum(a * b for a, b in zip(scaled_left, scaled_right)) \
        / (left_norm * right_norm)
    if not math.isfinite(cosine):
        raise ValueError('cosine similarity is not finite')
    return round(max(-1.0, min(1.0, cosine)), 6)


def validate_trajectory_summary(summary):
    required = {'version', 'sample_count', 'raw_points_considered', 'window_start_ms',
                'window_end_ms', 'keyframes', 'narrative', 'event_counts', 'events_omitted',
                'numeric_aggregates'}
    if not isinstance(summary, dict) or set(summary) != required:
        raise ValueError('behavior_summary fields are invalid')
    if summary['version'] != SUMMARY_VERSION:
        raise ValueError('behavior_summary version is incompatible')
    if (type(summary['sample_count']) is not int or not 1 <= summary['sample_count'] <= 30
            or summary['raw_points_considered'] != summary['sample_count']
            or type(summary['window_start_ms']) is not int
            or type(summary['window_end_ms']) is not int
            or summary['window_start_ms'] > summary['window_end_ms']
            or type(summary['events_omitted']) is not int or summary['events_omitted'] < 0):
        raise ValueError('behavior_summary bounds are invalid')
    frames = summary['keyframes']
    if not isinstance(frames, list) or not 1 <= len(frames) <= 12:
        raise ValueError('behavior_summary keyframes are invalid')
    clean_frames, previous_time = [], None
    for frame in frames:
        if (not isinstance(frame, dict) or not {'timestamp', 'events'} <= set(frame)
                or set(frame) - {'timestamp', 'events'} - set(NUMERIC_FIELDS)
                or type(frame['timestamp']) is not int
                or not summary['window_start_ms'] <= frame['timestamp'] <= summary['window_end_ms']
                or previous_time is not None and frame['timestamp'] < previous_time
                or not isinstance(frame['events'], list) or not frame['events']
                or any(not isinstance(event, str) or not _EVENT.fullmatch(event)
                       for event in frame['events'])):
            raise ValueError('behavior_summary keyframe is invalid')
        if any(not _bounded(key, value) for key, value in frame.items()
               if key in NUMERIC_FIELDS):
            raise ValueError('behavior_summary contains an out-of-bounds value')
        clean_frame = copy.deepcopy(frame)
        if clean_frame.get('heading') == 360:
            clean_frame['heading'] = 0.0
        clean_frames.append(clean_frame)
        previous_time = frame['timestamp']
    if frames[0]['timestamp'] != summary['window_start_ms'] \
            or frames[-1]['timestamp'] != summary['window_end_ms']:
        raise ValueError('behavior_summary endpoints are missing')
    if (not isinstance(summary['event_counts'], dict)
            or any(key not in _EVENT_CATEGORIES
                   or type(value) is not int or not 0 <= value <= summary['sample_count'] - 1
                   for key, value in summary['event_counts'].items())):
        raise ValueError('behavior_summary event counts are invalid')
    aggregates = summary['numeric_aggregates']
    if not isinstance(aggregates, dict) or set(aggregates) - set(NUMERIC_FIELDS):
        raise ValueError('behavior_summary numeric aggregates are invalid')
    clean_aggregates = {}
    for field, values in aggregates.items():
        if (not isinstance(values, dict) or set(values) != {'first', 'last', 'min', 'max'}
                or any(not _bounded(field, value) for value in values.values())
                or values['min'] > values['max']
                or not values['min'] <= values['first'] <= values['max']
                or not values['min'] <= values['last'] <= values['max']):
            raise ValueError('behavior_summary numeric aggregate is invalid')
        clean_values = copy.deepcopy(values)
        if field == 'heading':
            clean_values = {key: (0.0 if value == 360 else value)
                            for key, value in clean_values.items()}
        clean_aggregates[field] = clean_values
    clean = copy.deepcopy(summary)
    clean['keyframes'] = clean_frames
    clean['numeric_aggregates'] = clean_aggregates
    # Narrative is generated locally from validated events and never trusted from callers.
    phrases = []
    for frame in clean_frames:
        offset_s = max(0, round((summary['window_end_ms'] - frame['timestamp']) / 1000.0))
        phrases.append('T-{}s {}'.format(offset_s, '、'.join(frame['events'])))
    if summary['events_omitted']:
        phrases.append('另有{}个事件点未展开'.format(summary['events_omitted']))
    clean['narrative'] = ' -> '.join(phrases)
    return clean


def _validated_features(features):
    if not isinstance(features, dict) or len(features) > 32:
        raise ValueError('situation_features are invalid')
    clean = {}
    for key, value in features.items():
        if key in _ENUM_FEATURES:
            if not isinstance(value, str) or value not in _ENUM_FEATURES[key]:
                raise ValueError('situation feature enum is invalid')
        elif key in _NUMERIC_FEATURES:
            lower, upper = _SITUATION_BOUNDS[key]
            if not _number(value) or not lower <= value <= upper:
                raise ValueError('situation feature number is invalid')
        elif key in _BOOLEAN_FEATURES:
            if type(value) is not bool:
                raise ValueError('situation feature boolean is invalid')
        else:
            raise ValueError('situation feature key is invalid')
        clean[key] = value
    return clean


def validate_confirmed_case(case):
    required = {'case_id', 'behavior_summary', 'situation_features',
                'confirmed_target_type', 'confirmed_threat_level',
                'level_convention', 'confirmation'}
    if (not isinstance(case, dict) or not required <= set(case)
            or set(case) - required - {'scoring_standard'}):
        raise ValueError('confirmed case fields are invalid')
    if (not isinstance(case['case_id'], str)
            or not _SAFE_TOKEN.fullmatch(case['case_id'])):
        raise ValueError('case_id is invalid')
    if (not isinstance(case['confirmed_target_type'], str)
            or case['confirmed_target_type'] not in _TARGET_TYPES):
        raise ValueError('confirmed_target_type is invalid')
    if type(case['confirmed_threat_level']) is not int or case['confirmed_threat_level'] not in range(1, 6):
        raise ValueError('confirmed_threat_level must be in [1,5]')
    if case['level_convention'] != LEVEL_CONVENTION:
        raise ValueError('confirmed case level convention is incompatible')
    confirmation = case['confirmation']
    if (not isinstance(confirmation, dict)
            or set(confirmation) != {'source', 'reviewer_id', 'confirmed_at_ms'}
            or not isinstance(confirmation['source'], str)
            or not _SAFE_TOKEN.fullmatch(confirmation['source'])
            or not isinstance(confirmation['reviewer_id'], str)
            or not _SAFE_TOKEN.fullmatch(confirmation['reviewer_id'])
            or type(confirmation['confirmed_at_ms']) is not int
            or confirmation['confirmed_at_ms'] <= 0):
        raise ValueError('confirmation provenance is invalid')
    clean = copy.deepcopy(case)
    clean['scoring_standard'] = validate_case_standard(case.get('scoring_standard'))
    clean['behavior_summary'] = validate_trajectory_summary(case['behavior_summary'])
    clean['situation_features'] = _validated_features(case['situation_features'])
    if len(json.dumps(clean, ensure_ascii=False, allow_nan=False)) > 16_384:
        raise ValueError('confirmed case is too large')
    return clean


def validate_case_standard(reference):
    """A missing legacy identity stays unknown."""
    if reference is None:
        return None
    if (not isinstance(reference, dict)
            or not {'standard_id', 'version'} <= set(reference)
            or set(reference) - {'standard_id', 'version'}
            or any(not isinstance(reference[key], str) or not reference[key].strip()
                   for key in ('standard_id', 'version'))):
        raise ValueError('case scoring standard identity is invalid')
    try:
        for key in ('standard_id', 'version'):
            reference[key].encode('utf-8')
    except UnicodeError as exc:
        raise ValueError('case scoring standard identity must be valid UTF-8') from exc
    return {'standard_id': reference['standard_id'], 'version': reference['version']}


def active_standard_reference(context):
    if context is None:
        return None
    if not isinstance(context, dict) or context.get('status') not in ('AVAILABLE', 'UNAVAILABLE'):
        raise ValueError('case retrieval standard context is invalid')
    if context['status'] == 'UNAVAILABLE':
        return None
    return validate_case_standard({key: context.get(key)
                                   for key in ('standard_id', 'version')})


def case_standard_compatibility(case, standard_context=None):
    reference = validate_case_standard(case.get('scoring_standard'))
    active = active_standard_reference(standard_context)
    if reference is None:
        return 'STANDARD_UNKNOWN' if active is None else 'STANDARD_IDENTITY_MISSING'
    if active is None:
        return 'CURRENT_STANDARD_UNAVAILABLE'
    if reference['standard_id'] != active['standard_id']:
        return 'STANDARD_ID_MISMATCH'
    if reference['version'] != active['version']:
        return 'STANDARD_VERSION_MISMATCH'
    return 'MATCHED_VERSION_CONTENT_UNVERIFIED'


def case_retrieval_policy(standard_context=None):
    active = active_standard_reference(standard_context)
    return {'version': CASE_POLICY_VERSION, 'top_k': 3, 'similarity': 'cosine',
            'embedding': EMBEDDING_VERSION,
            'standard_mode': 'MATCH_CURRENT_STANDARD' if active is not None else 'BACKGROUND_ONLY',
            'matching_fields': ['standard_id', 'version']}


def build_case_context(cases, standard_context=None):
    """Shared model projection and audit selection; never trust stored compatibility labels."""
    policy = case_retrieval_policy(standard_context)
    selected, audit = [], []
    if not isinstance(cases, (list, tuple)):
        return None, audit
    # Public retrieval has a limit of ten; prompt context always has at most three.
    for raw_case in cases[:10]:
        try:
            similarity = raw_case.get('similarity')
            if not _number(similarity) or not -1.0 <= similarity <= 1.0:
                continue
            case = validate_confirmed_case({key: value for key, value in raw_case.items()
                                           if key not in ('similarity', 'standard_compatibility')})
            compatibility = case_standard_compatibility(case, standard_context)
            if compatibility not in INCLUDED_CASE_STATUSES:
                continue
        except (AttributeError, OverflowError, TypeError, ValueError):
            continue
        reference_id = 'case-{}'.format(len(selected) + 1)
        selected.append({
            'reference_id': reference_id, 'similarity': similarity,
            'behavior_summary': case['behavior_summary'],
            'situation_features': case['situation_features'],
            'confirmed_target_type': case['confirmed_target_type'],
            'confirmed_threat_level': case['confirmed_threat_level'],
            'scoring_standard': case['scoring_standard'],
            'standard_compatibility': compatibility,
        })
        audit.append({'reference_id': reference_id, 'case_id': case['case_id'],
                      'similarity': similarity, 'scoring_standard': case['scoring_standard'],
                      'standard_compatibility': compatibility})
        if len(selected) == 3:
            break
    return ({'retrieved_cases': selected, 'retrieval_policy': policy} if selected else None), audit


def valid_embedding(value):
    return (isinstance(value, list) and len(value) == 18
            and all(_number(item) and abs(item) <= 10_000.0 for item in value))
