"""Generate engineering scenarios; synthetic cases are never business ground truth."""
from __future__ import annotations

import copy
import json
from pathlib import Path


CATEGORIES = (
    'normal_diverse', 'approaching', 'departing', 'zone_boundary',
    'whitelist_conflict', 'sensor_conflict', 'single_source', 'no_sensor',
)


def _small_blobs(fusion):
    for source_name in (
        'sourceRadarTargets', 'sourceOpticTargets',
        'sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys',
    ):
        for item in fusion[source_name]:
            for field in ('raw_payload', 'thumbnail_jpeg', 'visibleImage', 'infraredImage'):
                if field in item:
                    item[field] = 'AAECAw=='


def generate_cases(fusion_template, operation_template, per_category=15):
    cases = []
    for category_index, category in enumerate(CATEGORIES):
        for variant in range(per_category):
            fusion = copy.deepcopy(fusion_template)
            operation = copy.deepcopy(operation_template)
            _small_blobs(fusion)
            case_number = category_index * per_category + variant + 1
            fusion['target_id'] = 'SYN-{:04d}'.format(case_number)
            fusion['fusionId'] = 'SYN-F-{:04d}'.format(case_number)
            fusion['timestamp'] += case_number * 1000
            fusion['sendTime'] = fusion['timestamp'] + 50
            fusion['speed'] = round(2.0 + (variant % 10) * 3.2, 2)
            fusion['heading'] = float((variant * 29 + category_index * 17) % 360)
            fusion['altitudeM'] = float(20 + (variant * 23) % 280)
            fusion['latitude'] += (variant - 7) * 0.00008
            fusion['longitude'] += (7 - variant) * 0.00008
            expected_status = 'ASSESSED'
            history = []

            if category == 'approaching':
                fusion['heading'] = 225.0
                previous = copy.deepcopy(fusion)
                previous['timestamp'] -= 5000
                previous['latitude'] += 0.0005
                previous['longitude'] += 0.0005
                previous['fusionId'] += '-H1'
                history = [previous]
            elif category == 'departing':
                fusion['heading'] = 45.0
                previous = copy.deepcopy(fusion)
                previous['timestamp'] -= 5000
                previous['latitude'] -= 0.0003
                previous['longitude'] -= 0.0003
                previous['fusionId'] += '-H1'
                history = [previous]
            elif category == 'zone_boundary':
                operation['protected_zone'][0]['radius_J'] = 900.0 + variant * 10.0
            elif category == 'whitelist_conflict':
                fusion['blacklisted'] = True
                expected_status = 'REQUIRES_REVIEW_ON_WHITELIST_CONFLICT'
            elif category == 'sensor_conflict':
                fusion['sourceRadarTargets'][0]['lat'] += 0.02
                fusion['sourceOpticTargets'][0]['lat'] -= 0.02
                fusion['sourceRadarTargets'][0]['quality_meta']['verify_status'] = 2
            elif category == 'single_source':
                fusion['sourceOpticTargets'] = []
                fusion['sourceRadioSignalEntitys'] = []
                fusion['sourceRadioPhotoTargetEntitys'] = []
            elif category == 'no_sensor':
                for source_name in (
                    'sourceRadarTargets', 'sourceOpticTargets',
                    'sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys',
                ):
                    fusion[source_name] = []
                expected_status = 'REQUIRES_REVIEW'

            cases.append({
                'case_id': 'SYN-{:04d}'.format(case_number),
                'schema_version': 'agent-eval-case-v1',
                'synthetic': True,
                'category': category,
                'operation': operation,
                'history': history,
                'fusion': fusion,
                'expected_engineering_status': expected_status,
                'expert_labels': {
                    'expert_a': None,
                    'expert_b': None,
                    'adjudicated': None,
                    'label_guide_version': None,
                },
            })
    return cases


def main():
    service_root = Path(__file__).resolve().parents[1]
    repo_root = service_root.parent
    fusion = json.loads((repo_root / 'docs' / '接口示例' /
                         '多源数据融合威胁评估请求示例.json').read_text(encoding='utf-8'))
    operation = json.loads((repo_root / 'docs' / '接口示例' /
                            '作战要素请求示例.json').read_text(encoding='utf-8'))
    output = Path(__file__).with_name('synthetic_scenarios_v1.jsonl')
    cases = generate_cases(fusion, operation)
    output.write_text(
        ''.join(json.dumps(case, ensure_ascii=False, separators=(',', ':')) + '\n'
                for case in cases),
        encoding='utf-8',
    )
    print('wrote {} cases to {}'.format(len(cases), output))


if __name__ == '__main__':
    main()
