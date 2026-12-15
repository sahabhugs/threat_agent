import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.annotation.adjudication import create_sample


class AnnotationWithoutHashTest(unittest.TestCase):
    def test_sample_uses_plain_standard_identity_and_snapshot(self):
        root = Path(__file__).resolve().parents[2] / 'docs' / '接口示例'
        fusion = json.loads((root / '多源数据融合威胁评估请求示例.json').read_text(encoding='utf-8'))
        operation = json.loads((root / '作战要素请求示例.json').read_text(encoding='utf-8'))
        sample = create_sample(
            sample_id='case-1', trajectory_group_id='trajectory-1', split='benchmark',
            source_kind='CONTROLLED_SIMULATION',
            input_snapshot={'fusion': fusion, 'operation': operation, 'history': []},
            scoring_standard={'standard_id': 'example', 'version': '1'},
            annotation_guideline_version='v1',
        )
        self.assertNotIn('sha256', json.dumps(sample).lower())
        self.assertEqual(sample['scoring_standard'], {'standard_id': 'example', 'version': '1'})
