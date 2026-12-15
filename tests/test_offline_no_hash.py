import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from threat_agent.annotation.adjudication import create_sample, record_annotation, adjudicate
from threat_agent.evaluation import build_benchmark_manifest, evaluate_benchmark
from threat_agent.calibration import fit_calibration, evaluate_calibration
from threat_agent.scoring_standard import ScoringStandard


class OfflineBenchmarkWithoutHashTest(unittest.TestCase):
    def test_calibration_uses_full_fit_samples_without_hash(self):
        root = Path(__file__).resolve().parents[2] / 'docs' / '接口示例'
        fusion = json.loads((root / '多源数据融合威胁评估请求示例.json').read_text(encoding='utf-8'))
        operation = json.loads((root / '作战要素请求示例.json').read_text(encoding='utf-8'))
        reference = {'standard_id': 'example', 'version': '1'}
        samples = []
        for index, split in enumerate(('calibration', 'benchmark'), start=1):
            frame = {**fusion, 'target_id': f'T-{index}', 'fusionId': f'F-{index}',
                     'timestamp': fusion['timestamp'] + index * 20_000}
            sample = create_sample(
                sample_id=f'case-{index}', trajectory_group_id=f'group-{index}', split=split,
                source_kind='CONTROLLED_SIMULATION',
                input_snapshot={'fusion': frame, 'operation': operation, 'history': []},
                scoring_standard=reference, annotation_guideline_version='v1',
            )
            decision = {'label_status': 'LABELED', 'level': 3, 'risk_score': 50,
                        'review_required': False, 'evidence_refs': ['/fusion/speed'],
                        'uncertainties': []}
            for annotator in (1, 2):
                sample = record_annotation(sample, {
                    'annotator_id': f'human-{annotator}', 'contributor_type': 'HUMAN',
                    'annotated_at': f'2026-12-01T00:00:0{annotator}+00:00',
                    'decision': decision,
                })
            samples.append(adjudicate(sample, decision=decision, adjudicator_id='human-3',
                                      decided_at='2026-12-01T00:01:00+00:00', reason='agreed'))
        standard = ScoringStandard.from_dict({
            **reference, 'level_convention': 'external-6.1.3-threat-level-v1',
            'score_definition': {'range': [0, 100]}, 'criteria': [{'name': 'distance'}],
            'exceptions': [], 'evidence_requirements': [],
            'effective_date': '2026-01-01', 'approval_status': 'APPROVED',
            'source_document': {'path': 'manual'},
        })
        run = {'run_id': 'run-1', 'model_id': 'local', 'scoring_standard': reference,
               'confidence_event': 'level_exact_match'}
        manifest = build_benchmark_manifest(samples)
        predictions = []
        for sample in samples:
            frame = sample['input_snapshot']['fusion']
            predictions.append({
                'sample_id': sample['sample_id'], 'input_snapshot': sample['input_snapshot'],
                'agent_result': {
                    'status': 'REQUIRES_REVIEW', 'level': 3, 'risk_score': 50,
                    'confidence': 0.6, 'level_convention': standard.level_convention,
                    'target_id': frame['target_id'], 'fusion_id': frame['fusionId'],
                    'plan_id': operation['plan_id'],
                    'scoring_standard': {'status': 'AVAILABLE', **reference},
                },
            })
        artifact = fit_calibration(samples, predictions[:1], manifest, run, standard,
                                   allow_simulation=True)
        report = evaluate_calibration(samples, predictions[1:], manifest, run, standard,
                                      artifact, allow_simulation=True)
        self.assertNotIn('sha256', json.dumps({'artifact': artifact, 'report': report}).lower())
        self.assertEqual(artifact['fit_partition']['sample_ids'], ['case-1'])

    def test_gold_manifest_and_report_use_plain_identities(self):
        root = Path(__file__).resolve().parents[2] / 'docs' / '接口示例'
        fusion = json.loads((root / '多源数据融合威胁评估请求示例.json').read_text(encoding='utf-8'))
        operation = json.loads((root / '作战要素请求示例.json').read_text(encoding='utf-8'))
        reference = {'standard_id': 'example', 'version': '1'}
        sample = create_sample(
            sample_id='case-1', trajectory_group_id='trajectory-1', split='benchmark',
            source_kind='CONTROLLED_SIMULATION',
            input_snapshot={'fusion': fusion, 'operation': operation, 'history': []},
            scoring_standard=reference, annotation_guideline_version='v1',
        )
        decision = {'label_status': 'LABELED', 'level': 3, 'risk_score': 50,
                    'review_required': False, 'evidence_refs': ['/fusion/speed'],
                    'uncertainties': []}
        for index in (1, 2):
            sample = record_annotation(sample, {
                'annotator_id': f'human-{index}', 'contributor_type': 'HUMAN',
                'annotated_at': f'2026-12-01T00:00:0{index}+00:00', 'decision': decision,
            })
        sample = adjudicate(sample, decision=decision, adjudicator_id='human-3',
                            decided_at='2026-12-01T00:01:00+00:00', reason='agreed')
        standard = ScoringStandard.from_dict({
            **reference, 'level_convention': 'external-6.1.3-threat-level-v1',
            'score_definition': {'range': [0, 100]}, 'criteria': [{'name': 'distance'}],
            'exceptions': [], 'evidence_requirements': [],
            'effective_date': '2026-01-01', 'approval_status': 'APPROVED',
            'source_document': {'path': 'manual'},
        })
        manifest = build_benchmark_manifest([sample])
        report = evaluate_benchmark(
            [sample], [], manifest,
            {'run_id': 'run-1', 'model_id': 'local', 'scoring_standard': reference,
             'confidence_event': None},
            standard, allow_simulation=True,
        )
        self.assertNotIn('sha256', json.dumps({'sample': sample, 'manifest': manifest,
                                                'report': report}).lower())
        self.assertEqual(report['coverage']['missing_sample_ids'], ['case-1'])
