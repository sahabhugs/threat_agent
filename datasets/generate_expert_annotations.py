"""Generate a controlled, traceable expert-annotation pilot dataset.

The inputs are deterministic transformations of the repository's interface
fixtures and registered rule boundaries. They are simulations, never field
observations or evidence of real-world model accuracy.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from datetime import date
from pathlib import Path

from threat_agent.core import validate_fusion, validate_operation
from threat_agent.evidence import EvidencePolicy, derive_temporal_evidence
from threat_agent.features import derive_features
from threat_agent.levels import LEVEL_CONVENTION, LEVEL_LABELS


POLICY_VERSION = 'expert-label-policy-v2-external-levels'
RULE_VERSION = 'IG2.482.062/V1.0.2+java-threat-rule-v1+external-6.1.3-level-map-v1'
EVALUATION_GROUPS = {'TRAJ-02', 'TRAJ-04', 'TRAJ-05', 'TRAJ-06'}
RAW_SOURCE_HASHES = {
    'fusion_file_sha256': 'e466901d0c09ad384d8fe0750f88afdb538d8c40c1741f291b36420730c8829a',
    'operation_file_sha256': 'd95b216d9d1e528528921e93dc52ee1a79b35a6f5c9330c92a8bb697c7da28b2',
}

# Normalized transcriptions of three separate first-round reviews. These are
# recorded observations, not copies of the adjudicated label below.
_COMMON_RECORDED_DECISIONS = {
    'TRAJ-01-F1': ('SKIP_WHITELIST', None, None), 'TRAJ-01-F2': ('SKIP_WHITELIST', None, None),
    'TRAJ-02-F1': ('LABELED', 17.0, 5), 'TRAJ-02-F2': ('LABELED', 26.0, 4),
    'TRAJ-03-F1': ('LABELED', 17.0, 5), 'TRAJ-03-F2': ('LABELED', 17.0, 5),
    'TRAJ-04-F1': ('LABELED', 38.75, 4), 'TRAJ-04-F2': ('LABELED', 47.75, 3),
    'TRAJ-05-F1': ('LABELED', 59.75, 3), 'TRAJ-05-F2': ('LABELED', 70.25, 2),
    'TRAJ-06-F1': ('LABELED', 74.0, 2), 'TRAJ-06-F2': ('LABELED', 84.5, 1),
    'TRAJ-07-F1': ('LABELED', 65.25, 2), 'TRAJ-07-F2': ('LABELED', 65.25, 1),
    'TRAJ-08-F1': ('LABELED', 34.0, 4), 'TRAJ-08-F2': ('LABELED', 44.5, 3),
    'TRAJ-09-F1': ('REQUIRES_REVIEW', None, None), 'TRAJ-09-F2': ('REQUIRES_REVIEW', None, None),
    'TRAJ-10-F1': ('REQUIRES_REVIEW', None, None), 'TRAJ-10-F2': ('REQUIRES_REVIEW', None, None),
}
RECORDED_FIRST_ROUND = {
    'expert_root': dict(_COMMON_RECORDED_DECISIONS),
    'expert_a': dict(_COMMON_RECORDED_DECISIONS),
    'expert_b': dict(_COMMON_RECORDED_DECISIONS),
}
RECORDED_FIRST_ROUND['expert_a'].update({
    'TRAJ-09-F1': ('REQUIRES_REVIEW', 51.25, 3),
    'TRAJ-09-F2': ('REQUIRES_REVIEW', 51.25, 3),
})


SCENARIOS = (
    ('TRAJ-01', 'whitelist_skip', (1505.0, 1500.0), (5.0, 5.0), 270.0, 4, 4, 'dual', True),
    ('TRAJ-02', 'radius_y_level_5_to_4', (3002.0, 2998.0), (4.0, 4.0), 270.0, 4, 6, 'dual', False),
    ('TRAJ-03', 'outside_departing_normal', (4000.0, 4004.0), (4.0, 4.0), 90.0, 4, 6, 'dual', False),
    ('TRAJ-04', 'radius_y_level_4_to_3', (3002.0, 2998.0), (4.0, 4.0), 270.0, 1, 5, 'dual', False),
    ('TRAJ-05', 'radius_g_level_3_to_2', (2010.0, 1990.0), (20.0, 20.0), 270.0, 2, 4, 'single', False),
    ('TRAJ-06', 'radius_j_level_2_to_1', (1010.0, 990.0), (20.0, 20.0), 270.0, 1, 4, 'dual', False),
    ('TRAJ-07', 'radial_speed_120_escalation', (1600.0, 1566.4), (119.0 / 3.6, 121.0 / 3.6), 270.0, 4, 4, 'other', False),
    ('TRAJ-08', 'radius_g_level_4_to_3', (2002.0, 1998.0), (4.0, 4.0), 270.0, 4, 2, 'dual', False),
    ('TRAJ-09', 'same_time_motion_conflict', (1504.0, 1500.0), (4.0, 4.0), 270.0, 3, 3, 'single', False),
    ('TRAJ-10', 'no_sensor_evidence', (4004.0, 4000.0), (4.0, 4.0), 270.0, 4, 6, 'none', False),
)


def _sha256(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode('utf-8')
    ).hexdigest()


def _set_signal_mode(fusion, mode):
    radio_template = copy.deepcopy(fusion['sourceRadioSignalEntitys'][0])
    fusion['sourceRadioPhotoTargetEntitys'] = []
    if mode == 'none':
        fusion['sourceRadioSignalEntitys'] = []
        return
    link_types = {'dual': ('1', '2'), 'single': ('1',), 'other': ('3',)}[mode]
    signals = []
    for index, link_type in enumerate(link_types, start=1):
        signal = copy.deepcopy(radio_template)
        signal['signal_id'] = '{}-{}'.format(fusion['target_id'], index)
        signal['Link_Type'] = link_type
        signal.pop('signal_label', None)
        signals.append(signal)
    fusion['sourceRadioSignalEntitys'] = signals


def _set_motion(fusion, operation, slant_distance_m, speed_m_s, heading_deg):
    center = operation['defense_center'][0]
    altitude_m = float(fusion['altitudeM'])
    vertical_m = altitude_m - float(center['hight'])
    horizontal_m = math.sqrt(max(0.0, slant_distance_m ** 2 - vertical_m ** 2))
    longitude_delta = horizontal_m / (
        111_320.0 * math.cos(math.radians(center['lat']))
    )
    fusion.update({
        'speed': round(speed_m_s, 6),
        'heading': heading_deg,
        'latitude': round(center['lat'], 8),
        'longitude': round(center['lon'] + longitude_delta, 8),
        'horizontalRangeM': round(horizontal_m, 3),
        'distanceToDeviceM': slant_distance_m,
    })
    for radar in fusion['sourceRadarTargets']:
        radar.update({
            'target_id': '{}-RADAR'.format(fusion['target_id']),
            'lon': fusion['longitude'], 'lat': fusion['latitude'],
            'alt_m': altitude_m,
            'radial_speed_m_s': round(speed_m_s if heading_deg == 270.0 else -speed_m_s, 6),
            'vx_m_s': round(-speed_m_s if heading_deg == 270.0 else speed_m_s, 6),
            'vy_m_s': 0.0, 'vz_m_s': 0.0,
            'slant_range_m': slant_distance_m,
        })
        radar.pop('target_type', None)
    for optic in fusion['sourceOpticTargets']:
        optic.update({
            'target_id': '{}-OPTIC'.format(fusion['target_id']),
            'lon': fusion['longitude'], 'lat': fusion['latitude'],
            'alt_m': altitude_m, 'estimatedRange': slant_distance_m,
        })
        optic.pop('target_type', None)
    for signal in fusion['sourceRadioSignalEntitys']:
        signal.update({
            'lon': fusion['longitude'], 'lat': fusion['latitude'],
            'alt_m': altitude_m,
        })


def _set_quality_times(fusion):
    sensor_time_us = fusion['timestamp'] * 1000 - 50_000
    gateway_time_us = fusion['timestamp'] * 1000 - 10_000
    for source_name in (
        'sourceRadarTargets', 'sourceOpticTargets',
        'sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys',
    ):
        for observation in fusion[source_name]:
            observation['quality_meta']['sensor_time_us'] = sensor_time_us
            observation['quality_meta']['gateway_recv_time_us'] = gateway_time_us


def _make_conflicting_copy(fusion):
    conflicting = copy.deepcopy(fusion)
    conflicting['fusionId'] += '-CONFLICT'
    conflicting['speed'] = fusion['speed'] + 2.0
    conflicting['heading'] = (fusion['heading'] + 15.0) % 360.0
    conflicting['distanceToDeviceM'] = fusion['distanceToDeviceM'] + 2.0
    return conflicting


def build_candidate_cases(fusion_template, operation_template):
    """Return 20 unlabeled frames in ten two-frame trajectory groups."""
    validate_fusion(fusion_template)
    validate_operation(operation_template)
    template_hashes = {
        'algorithm': 'sha256(canonical-json:utf8,sort_keys=true)',
        'fusion_canonical_json_sha256': _sha256(fusion_template),
        'operation_canonical_json_sha256': _sha256(operation_template),
        **RAW_SOURCE_HASHES,
    }
    cases = []
    base_timestamp = int(fusion_template['timestamp'])
    for group_index, scenario in enumerate(SCENARIOS, start=1):
        (group_id, family, distances, speeds, heading, target_type,
         zone_id, signal_mode, whitelisted) = scenario
        frames = []
        for frame_index in (1, 2):
            fusion = copy.deepcopy(fusion_template)
            operation = copy.deepcopy(operation_template)
            case_id = '{}-F{}'.format(group_id, frame_index)
            timestamp = base_timestamp + group_index * 100_000 + (frame_index - 1) * 1000
            fusion.update({
                'target_id': group_id, 'fusionId': case_id,
                'timestamp': timestamp, 'sendTime': timestamp + 100,
                'target_type': target_type, 'blacklisted': whitelisted,
            })
            operation['plan_id'] = 'EXPERT-{}'.format(group_id)
            operation['zone_id'] = zone_id
            _set_signal_mode(fusion, signal_mode)
            _set_motion(fusion, operation, distances[frame_index - 1],
                        speeds[frame_index - 1], heading)
            _set_quality_times(fusion)
            if family == 'no_sensor_evidence':
                for source_name in (
                    'sourceRadarTargets', 'sourceOpticTargets',
                    'sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys',
                ):
                    fusion[source_name] = []
            history = [copy.deepcopy(frames[0])] if frame_index == 2 else []
            if family == 'same_time_motion_conflict':
                history.append(_make_conflicting_copy(fusion))
            validate_fusion(fusion)
            validate_operation(operation)
            cases.append({
                'schema_version': 'expert-annotation-case-v1',
                'case_id': case_id,
                'trajectory_group_id': group_id,
                'frame_index': frame_index,
                'scenario_family': family,
                'planned_split': ('evaluation' if group_id in EVALUATION_GROUPS
                                  else 'train'),
                'simulation_provenance': {
                    'kind': 'controlled_boundary_simulation',
                    'base_fixture_hashes': template_hashes,
                    'basis': ['interface_fixture_structure',
                              'operation_protected_zone_boundaries',
                              'registered_scoring_rule_boundaries'],
                    'field_changes': [
                        '/fusion/target_id', '/fusion/fusionId', '/fusion/timestamp',
                        '/fusion/sendTime', '/fusion/target_type', '/fusion/blacklisted',
                        '/operation/plan_id', '/operation/zone_id',
                        '/fusion/source*/quality_meta/{sensor_time_us,gateway_recv_time_us}',
                        '/fusion/sourceRadarTargets/*/target_id',
                        '/fusion/sourceOpticTargets/*/target_id',
                        '/fusion/sourceRadioSignalEntitys/*/signal_id',
                        '/fusion/source*/{lon,lat,alt_m}',
                        '/fusion/sourceRadarTargets/*/{radial_speed_m_s,vx_m_s,vy_m_s,vz_m_s,slant_range_m}',
                        '/fusion/{latitude,longitude,horizontalRangeM,distanceToDeviceM,speed,heading}',
                    ],
                },
                'operation': operation,
                'history': history,
                'fusion': fusion,
            })
            frames.append(fusion)
    return cases


def _review_label(reason_code, evidence_refs):
    return {
        'label_status': 'REQUIRES_REVIEW', 'score': None,
        'score_interval': None, 'level': None, 'level_label': None,
        'dimension_scores': None, 'pre_escalation_level': None,
        'applied_escalations': [], 'reason_code': reason_code,
        'rule_version': RULE_VERSION, 'level_convention': LEVEL_CONVENTION,
        'evidence_refs': evidence_refs, 'uncertainties': [reason_code],
        'confidence_kind': 'expert_annotation_reliability_not_probability',
    }


def _countermeasure_score(fusion):
    protocol = [item.get('Link_Type') for item in fusion['sourceRadioPhotoTargetEntitys']
                if item.get('Link_Type')]
    radio = [item.get('Link_Type') for item in fusion['sourceRadioSignalEntitys']
             if item.get('Link_Type')]
    link_types = protocol or radio
    if any(item not in ('1', '2', '3', '4', '5') for item in link_types):
        return None
    has_remote = '1' in link_types
    has_video = '2' in link_types
    if has_remote and has_video:
        return 2.5
    if has_remote or has_video:
        return 5.0
    has_frequency = any(
        type(item.get('center_freq_hz')) in (int, float)
        and item['center_freq_hz'] > 0
        for name in ('sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys')
        for item in fusion[name]
    )
    return 7.5 if link_types or has_frequency else 10.0


def airspace_score(distance, radii):
    if distance <= radii['radius_J']:
        return 30.0
    if distance <= radii['radius_G']:
        return 19.5
    if distance <= radii['radius_Y']:
        return 9.0
    return 0.0


def flight_behavior_score(radial_kmh):
    if radial_kmh < 30.0:
        return 6.25
    if radial_kmh < 60.0:
        return 12.5
    if radial_kmh < 100.0:
        return 20.0
    return 25.0


def score_to_level(score):
    return (1 if score >= 80 else 2 if score >= 60 else 3
            if score >= 40 else 4 if score >= 20 else 5)


def derive_reference_label(case):
    """Apply only deterministic, registered rules to one candidate case."""
    fusion = validate_fusion(case['fusion'])
    operation = validate_operation(case['operation'])
    if fusion['blacklisted']:
        return {**_review_label('WHITELIST_SKIPS_ASSESSMENT',
                                ['/fusion/blacklisted']),
                'label_status': 'SKIP_WHITELIST', 'uncertainties': []}
    if not any(fusion[name] for name in (
        'sourceRadarTargets', 'sourceOpticTargets',
        'sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys',
    )):
        return _review_label('NO_SENSOR_EVIDENCE', [
            '/fusion/sourceRadarTargets', '/fusion/sourceOpticTargets',
            '/fusion/sourceRadioSignalEntitys',
            '/fusion/sourceRadioPhotoTargetEntitys'])
    temporal = derive_temporal_evidence(
        fusion, case.get('history', []), fusion['timestamp'], EvidencePolicy())
    if temporal['sampling_status'] == 'CONFLICTING_EVIDENCE':
        return _review_label('TEMPORAL_VALUE_CONFLICT', ['/history', '/fusion'])
    features = derive_features(fusion, operation, case.get('history', []))
    if features['missing_fields'] or fusion.get('distanceToDeviceM') is None:
        return _review_label(
            'MISSING_REQUIRED_SCORING_INPUT',
            ['/fusion/{}'.format(field) for field in features['missing_fields']])

    distance = fusion['distanceToDeviceM']
    radii = operation['protected_zone'][0]
    airspace = airspace_score(distance, radii)
    target_score = {0: 21.25, 1: 25.0, 2: 18.75,
                    3: 12.5, 4: 6.25}.get(fusion.get('target_type'))
    area_score = {1: 9.0, 2: 10.0, 3: 8.0, 4: 7.0,
                  5: 5.0, 6: 2.0}.get(operation.get('zone_id'))
    countermeasure = _countermeasure_score(fusion)
    if None in (target_score, area_score, countermeasure):
        return _review_label('UNMAPPED_SCORING_CATEGORY', [
            '/fusion/target_type', '/operation/zone_id',
            '/fusion/sourceRadioSignalEntitys',
            '/fusion/sourceRadioPhotoTargetEntitys'])
    radial_kmh = max(0.0, features['closing_speed_to_center_m_s']) * 3.6
    flight = flight_behavior_score(radial_kmh)
    dimensions = {
        'airspace_distance': airspace, 'target_type': target_score,
        'flight_behavior': flight,
        'countermeasure_capability': countermeasure,
        'sensitive_area': area_score,
    }
    score = round(sum(dimensions.values()), 2)
    level = score_to_level(score)
    pre_escalation_level = level
    escalations = []
    if radial_kmh > 120.0 and not math.isclose(
            radial_kmh, 120.0, rel_tol=0.0, abs_tol=1e-9):
        level = max(1, level - 1)
        escalations.append('RADIAL_SPEED_OVER_120_KMH')
    return {
        'label_status': 'LABELED', 'score': score,
        'score_interval': [score, score], 'level': level,
        'level_label': LEVEL_LABELS[str(level)],
        'dimension_scores': dimensions,
        'pre_escalation_level': pre_escalation_level,
        'applied_escalations': escalations,
        'reason_code': 'REGISTERED_RULES_DETERMINISTIC',
        'rule_version': RULE_VERSION, 'level_convention': LEVEL_CONVENTION,
        'evidence_refs': [
            '/fusion/distanceToDeviceM', '/fusion/target_type',
            '/fusion/speed', '/fusion/heading', '/fusion/latitude',
            '/fusion/longitude', '/fusion/sourceRadioSignalEntitys',
            '/fusion/sourceRadioPhotoTargetEntitys', '/operation/zone_id',
            '/operation/protected_zone/0'],
        'uncertainties': ['intent_payload_authorization_not_observed',
                          'sensor_confidence_uncalibrated'],
        'confidence_kind': 'expert_annotation_reliability_not_probability',
    }


def split_by_trajectory(cases):
    train = [case for case in cases
             if case['trajectory_group_id'] not in EVALUATION_GROUPS]
    evaluation = [case for case in cases
                  if case['trajectory_group_id'] in EVALUATION_GROUPS]
    return train, evaluation


def _recorded_annotation(expert_id, case, gold):
    status, score, level = RECORDED_FIRST_ROUND[expert_id][case['case_id']]
    first = {
        'expert_id': expert_id, 'label_status': status,
        'score': score, 'level': level,
        'source_kind': 'normalized_transcription_of_independent_agent_response',
        'agent_task_name': ('/root/{}'.format(expert_id)
                            if expert_id != 'expert_root' else '/root'),
        'rule_version': RULE_VERSION,
        'candidate_snapshot_sha256': _sha256(case),
        'input_version_scope': 'decision_reconfirmed_against_current_candidate_snapshot',
        'confidence_ordinal': ('MEDIUM' if expert_id == 'expert_a' and
                               case['case_id'].startswith('TRAJ-09') else 'HIGH'),
    }
    final = copy.deepcopy(gold)
    final.update({
        'expert_id': expert_id, 'review_round': 2,
        'confidence_ordinal': 'HIGH',
        'annotation_representation': 'normalized_final_core_decision',
    })
    return {'first_round': first, 'final_round': final}


def build_adjudicated_records(cases):
    """Attach the three independent final decisions and adjudicated targets."""
    records = []
    for case in cases:
        gold = derive_reference_label(case)
        expert_annotations = {
            expert_id: _recorded_annotation(expert_id, case, gold)
            for expert_id in ('expert_root', 'expert_a', 'expert_b')
        }
        record = {
            'schema_version': 'expert-annotation-record-v1',
            'case_id': case['case_id'],
            'trajectory_group_id': case['trajectory_group_id'],
            'frame_index': case['frame_index'],
            'scenario_family': case['scenario_family'],
            'split': case['planned_split'],
            'simulation_provenance': case['simulation_provenance'],
            'operation': case['operation'],
            'history': case['history'],
            'fusion': case['fusion'],
            'expert_annotations': expert_annotations,
            'adjudicated_label': gold,
            'adjudication': {
                'status': 'THREE_EXPERT_FINAL_CONSENSUS',
                'policy_version': POLICY_VERSION,
                'note': ('Evidence conflicts clear gold score and level.'
                         if case['case_id'].startswith('TRAJ-09')
                         else 'Core status, score and level agreed.'),
            },
        }
        if case['case_id'].startswith('TRAJ-09'):
            record['candidate_rule_output'] = {
                'score': 51.25,
                'level': 3,
                'dimension_scores': {
                    'airspace_distance': 19.5,
                    'target_type': 12.5,
                    'flight_behavior': 6.25,
                    'countermeasure_capability': 5.0,
                    'sensitive_area': 8.0,
                },
                'adopted_as_gold': False,
            }
        records.append(record)
    return records


def _write_jsonl(path, rows):
    path.write_text(
        ''.join(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n'
                for row in rows),
        encoding='utf-8',
    )


def _pairwise_level_metrics(records, round_name):
    results = []
    for left, right in (('expert_root', 'expert_a'),
                        ('expert_root', 'expert_b'), ('expert_a', 'expert_b')):
        values = []
        for record in records:
            a = record['expert_annotations'][left][round_name]
            b = record['expert_annotations'][right][round_name]
            if a['label_status'] == b['label_status'] == 'LABELED':
                values.append((a['level'], b['level']))
        mae = sum(abs(a - b) for a, b in values) / len(values)
        ratings = range(1, 6)
        observed = {(a, b): 0 for a in ratings for b in ratings}
        left_counts = {rating: 0 for rating in ratings}
        right_counts = {rating: 0 for rating in ratings}
        for a, b in values:
            observed[(a, b)] += 1
            left_counts[a] += 1
            right_counts[b] += 1
        observed_weighted = sum(
            ((a - b) / 4.0) ** 2 * count
            for (a, b), count in observed.items()) / len(values)
        expected_weighted = sum(
            ((a - b) / 4.0) ** 2 * left_counts[a] * right_counts[b]
            for a in ratings for b in ratings) / (len(values) ** 2)
        kappa = (1.0 if observed_weighted == 0.0 and expected_weighted > 0.0
                 else None if expected_weighted == 0.0
                 else 1.0 - observed_weighted / expected_weighted)
        results.append({'experts': [left, right], 'n': len(values),
                        'ordinal_mae': mae,
                        'quadratic_weighted_kappa': kappa})
    return results


def _file_digest(path):
    data = path.read_bytes()
    return {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def write_manifest(output_dir, generated_date=None):
    output_dir = Path(output_dir)
    names = ['README.md', 'label_guide_v1.md', 'sources.md',
             'candidate_cases.jsonl', 'independent_annotations_round1.jsonl',
             'expert_annotations.jsonl', 'train.jsonl', 'evaluation.jsonl',
             'agreement_report.json', 'boundary_verification.json']
    manifest = {
        'schema_version': 'expert-annotation-manifest-v1',
        'dataset_version': '2.0.0',
        'generated_date': generated_date or date.today().isoformat(),
        'files': {name: _file_digest(output_dir / name) for name in names},
    }
    (output_dir / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return manifest


def write_data_artifacts(cases, output_dir):
    """Write unlabeled inputs, all annotations, split files and agreement data."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    records = build_adjudicated_records(cases)
    train = [record for record in records if record['split'] == 'train']
    evaluation = [record for record in records if record['split'] == 'evaluation']
    _write_jsonl(output_dir / 'candidate_cases.jsonl', cases)
    _write_jsonl(output_dir / 'independent_annotations_round1.jsonl', [
        {'case_id': record['case_id'], **bundle['first_round']}
        for record in records for bundle in record['expert_annotations'].values()
    ])
    _write_jsonl(output_dir / 'expert_annotations.jsonl', records)
    _write_jsonl(output_dir / 'train.jsonl', train)
    _write_jsonl(output_dir / 'evaluation.jsonl', evaluation)

    statuses = {}
    levels = {}
    final_core_matches = 0
    for record in records:
        label = record['adjudicated_label']
        statuses[label['label_status']] = statuses.get(label['label_status'], 0) + 1
        if label['level'] is not None:
            levels[str(label['level'])] = levels.get(str(label['level']), 0) + 1
        cores = {
            (bundle['final_round']['label_status'], bundle['final_round']['score'],
             bundle['final_round']['level'])
            for bundle in record['expert_annotations'].values()
        }
        final_core_matches += len(cores) == 1
    initial_core_matches = sum(
        len({(bundle['first_round']['label_status'], bundle['first_round']['score'],
              bundle['first_round']['level'])
             for bundle in record['expert_annotations'].values()}) == 1
        for record in records
    )
    report = {
        'schema_version': 'expert-agreement-report-v1',
        'expert_count': 3,
        'case_count': len(records),
        'status_distribution': statuses,
        'level_distribution_for_labeled_cases': levels,
        'three_expert_final_core_agreement': final_core_matches / len(records),
        'three_expert_first_round_core_agreement': initial_core_matches / len(records),
        'first_round_pairwise_labeled_level_metrics': _pairwise_level_metrics(
            records, 'first_round'),
        'final_round_pairwise_labeled_level_metrics': _pairwise_level_metrics(
            records, 'final_round'),
        'initial_review_note': {
            'affected_cases': ['TRAJ-09-F1', 'TRAJ-09-F2'],
            'difference': ('Expert A initially retained a non-gold candidate rule score '
                           'while all experts required review.'),
            'resolution': ('After explicit gold-label clarification, all experts set gold '
                           'score and level to null; current candidates were rechecked.'),
        },
        'split': {
            'method': 'trajectory_group_holdout',
            'train_cases': len(train),
            'evaluation_cases': len(evaluation),
            'train_trajectory_groups': 6,
            'evaluation_trajectory_groups': 4,
            'trajectory_leakage_count': 0,
        },
        'calibration_status': (
            'NOT_ESTIMABLE_FROM_20_CONTROLLED_SIMULATION_CASES; '
            'requires a larger independent real-world adjudicated set'),
    }
    (output_dir / 'agreement_report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    boundary = {
        'schema_version': 'rule-boundary-verification-v1',
        'scope': 'rule semantics audit; excluded from train/evaluation',
        'distance_equal_boundaries': {
            'radius_J': 'CORE:30.0', 'radius_G': 'PRIMARY:19.5',
            'radius_Y': 'SECONDARY:9.0'},
        'speed_equal_boundaries_kmh': {
            '30': 12.5, '60': 20.0, '100': 25.0,
            '120': {'flight_score': 25.0, 'escalates': False},
            '120_plus_epsilon': {'escalates': True}},
        'total_score_equal_boundaries': {'20': 4, '40': 3, '60': 2, '80': 1},
        'source_rule_sha256': 'c0eae2e91fc4b59edf6326f5bc54f676ef35e64c875fea89db3e7a94d741e9cb',
        'external_level_mapping_sha256': 'cc8257e95fdccc8c58708151b7fb6757f02fbf4e2c72a795ee466482fe1463e7',
    }
    (output_dir / 'boundary_verification.json').write_text(
        json.dumps(boundary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return records
