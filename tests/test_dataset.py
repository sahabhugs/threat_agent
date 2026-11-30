import json
import sys
import unittest
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT))

from datasets.generate_scenarios import CATEGORIES, generate_cases

REPO_ROOT = SERVICE_ROOT.parent
FUSION = json.loads((REPO_ROOT / 'docs/接口示例/多源数据融合威胁评估请求示例.json').read_text(encoding='utf-8'))
OPERATION = json.loads((REPO_ROOT / 'docs/接口示例/作战要素请求示例.json').read_text(encoding='utf-8'))


class DatasetTest(unittest.TestCase):
    def test_generator_creates_120_unlabeled_stratified_cases(self):
        cases = generate_cases(FUSION, OPERATION)
        self.assertEqual(len(cases), 120)
        self.assertEqual({case['category'] for case in cases}, set(CATEGORIES))
        self.assertEqual(len({case['case_id'] for case in cases}), 120)
        self.assertTrue(all(case['expert_labels']['adjudicated'] is None for case in cases))
        self.assertTrue(all('level' not in case['expected_engineering_status'].lower()
                            for case in cases))


if __name__ == '__main__':
    unittest.main()
