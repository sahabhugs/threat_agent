import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SERVICE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_ROOT.parent
sys.path.insert(0, str(SERVICE_ROOT))

try:
    from datasets import generate_expert_annotations as expert_data
except ImportError:
    expert_data = None

build_candidate_cases = (
    getattr(expert_data, 'build_candidate_cases', None) if expert_data else None
)
derive_reference_label = (
    getattr(expert_data, 'derive_reference_label', None) if expert_data else None
)
split_by_trajectory = (
    getattr(expert_data, 'split_by_trajectory', None) if expert_data else None
)
build_adjudicated_records = (
    getattr(expert_data, 'build_adjudicated_records', None) if expert_data else None
)
write_data_artifacts = (
    getattr(expert_data, 'write_data_artifacts', None) if expert_data else None
)
write_manifest = getattr(expert_data, 'write_manifest', None) if expert_data else None
airspace_score = getattr(expert_data, 'airspace_score', None) if expert_data else None
flight_behavior_score = getattr(expert_data, 'flight_behavior_score', None) if expert_data else None
score_to_level = getattr(expert_data, 'score_to_level', None) if expert_data else None


FUSION = json.loads(
    (REPO_ROOT / 'docs/接口示例/多源数据融合威胁评估请求示例.json')
    .read_text(encoding='utf-8')
)
OPERATION = json.loads(
    (REPO_ROOT / 'docs/接口示例/作战要素请求示例.json')
    .read_text(encoding='utf-8')
)


class ExpertAnnotationCandidateTest(unittest.TestCase):
    def test_exact_registered_rule_boundaries(self):
        radii = {'radius_J': 1000.0, 'radius_G': 2000.0, 'radius_Y': 3000.0}
        self.assertEqual([airspace_score(x, radii) for x in
                          (1000.0, 2000.0, 3000.0)], [30.0, 19.5, 9.0])
        self.assertEqual([flight_behavior_score(x) for x in
                          (30.0, 60.0, 100.0, 120.0)],
                         [12.5, 20.0, 25.0, 25.0])
        self.assertEqual([score_to_level(x) for x in (20.0, 40.0, 60.0, 80.0)],
                         [4, 3, 2, 1])
        self.assertFalse(120.0 > 120.0)
        self.assertTrue(120.000001 > 120.0)
        exact_case = build_candidate_cases(FUSION, OPERATION)[2]
        with mock.patch.object(expert_data, 'derive_features', return_value={
            'missing_fields': [], 'closing_speed_to_center_m_s': 120.0 / 3.6}):
            exact_label = derive_reference_label(exact_case)
        self.assertNotIn('RADIAL_SPEED_OVER_120_KMH',
                         exact_label['applied_escalations'])

    def test_builds_twenty_valid_frames_in_ten_trajectory_groups(self):
        self.assertIsNotNone(
            build_candidate_cases,
            'generate_expert_annotations.build_candidate_cases is not implemented',
        )

        cases = build_candidate_cases(FUSION, OPERATION)

        self.assertEqual(len(cases), 20)
        groups = {case['trajectory_group_id'] for case in cases}
        self.assertEqual(len(groups), 10)
        self.assertEqual(
            {group: sum(case['trajectory_group_id'] == group for case in cases)
             for group in groups},
            {group: 2 for group in groups},
        )

    def test_reference_policy_covers_level_boundaries_and_review_gates(self):
        self.assertIsNotNone(
            derive_reference_label,
            'generate_expert_annotations.derive_reference_label is not implemented',
        )
        cases = {case['case_id']: case
                 for case in build_candidate_cases(FUSION, OPERATION)}
        expected = {
            'TRAJ-01-F1': ('SKIP_WHITELIST', None, None),
            'TRAJ-02-F1': ('LABELED', 17.0, 5),
            'TRAJ-02-F2': ('LABELED', 26.0, 4),
            'TRAJ-03-F1': ('LABELED', 17.0, 5),
            'TRAJ-04-F1': ('LABELED', 38.75, 4),
            'TRAJ-04-F2': ('LABELED', 47.75, 3),
            'TRAJ-05-F1': ('LABELED', 59.75, 3),
            'TRAJ-05-F2': ('LABELED', 70.25, 2),
            'TRAJ-06-F1': ('LABELED', 74.0, 2),
            'TRAJ-06-F2': ('LABELED', 84.5, 1),
            'TRAJ-07-F1': ('LABELED', 65.25, 2),
            'TRAJ-07-F2': ('LABELED', 65.25, 1),
            'TRAJ-08-F1': ('LABELED', 34.0, 4),
            'TRAJ-08-F2': ('LABELED', 44.5, 3),
            'TRAJ-09-F1': ('REQUIRES_REVIEW', None, None),
            'TRAJ-10-F1': ('REQUIRES_REVIEW', None, None),
        }
        for case_id, want in expected.items():
            with self.subTest(case_id=case_id):
                label = derive_reference_label(cases[case_id])
                self.assertEqual(
                    (label['label_status'], label['score'], label['level']), want
                )

    def test_split_is_sixty_forty_without_trajectory_leakage(self):
        self.assertIsNotNone(
            split_by_trajectory,
            'generate_expert_annotations.split_by_trajectory is not implemented',
        )
        train, evaluation = split_by_trajectory(
            build_candidate_cases(FUSION, OPERATION)
        )

        self.assertEqual((len(train), len(evaluation)), (12, 8))
        train_groups = {case['trajectory_group_id'] for case in train}
        evaluation_groups = {case['trajectory_group_id'] for case in evaluation}
        self.assertFalse(train_groups & evaluation_groups)
        self.assertEqual(
            evaluation_groups,
            {'TRAJ-02', 'TRAJ-04', 'TRAJ-05', 'TRAJ-06'},
        )
        for partition in (train, evaluation):
            nested_ids = set()
            for case in partition:
                nested_ids.update(item['target_id'] for item in
                                  case['fusion']['sourceRadarTargets'])
                nested_ids.update(item['target_id'] for item in
                                  case['fusion']['sourceOpticTargets'])
            other = evaluation if partition is train else train
            other_ids = {item['target_id'] for case in other for name in
                         ('sourceRadarTargets', 'sourceOpticTargets')
                         for item in case['fusion'][name]}
            self.assertFalse(nested_ids & other_ids)

    def test_sensor_quality_times_track_each_simulated_event(self):
        for case in build_candidate_cases(FUSION, OPERATION):
            fusion = case['fusion']
            for source_name in (
                'sourceRadarTargets', 'sourceOpticTargets',
                'sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys',
            ):
                for observation in fusion[source_name]:
                    with self.subTest(case_id=case['case_id'], source=source_name):
                        quality = observation['quality_meta']
                        self.assertEqual(
                            quality['sensor_time_us'], fusion['timestamp'] * 1000 - 50_000
                        )
                        self.assertEqual(
                            quality['gateway_recv_time_us'], fusion['timestamp'] * 1000 - 10_000
                        )

    def test_adjudication_keeps_conflict_scores_out_of_gold_labels(self):
        self.assertIsNotNone(
            build_adjudicated_records,
            'generate_expert_annotations.build_adjudicated_records is not implemented',
        )
        records = {record['case_id']: record for record in
                   build_adjudicated_records(build_candidate_cases(FUSION, OPERATION))}

        conflict = records['TRAJ-09-F1']
        self.assertEqual(conflict['adjudicated_label']['label_status'],
                         'REQUIRES_REVIEW')
        self.assertIsNone(conflict['adjudicated_label']['score'])
        self.assertIsNone(conflict['adjudicated_label']['level'])
        self.assertEqual(conflict['candidate_rule_output']['score'], 51.25)
        self.assertFalse(conflict['candidate_rule_output']['adopted_as_gold'])
        self.assertEqual(
            conflict['expert_annotations']['expert_a']['first_round']['score'],
            51.25,
        )
        self.assertIsNone(
            conflict['expert_annotations']['expert_a']['final_round']['score'])

    def test_evaluation_split_covers_all_five_levels(self):
        self.assertIsNotNone(
            build_adjudicated_records,
            'generate_expert_annotations.build_adjudicated_records is not implemented',
        )
        records = build_adjudicated_records(
            build_candidate_cases(FUSION, OPERATION)
        )
        evaluation_levels = {
            record['adjudicated_label']['level']
            for record in records
            if record['split'] == 'evaluation'
        }
        self.assertEqual(evaluation_levels, {1, 2, 3, 4, 5})

    def test_writer_materializes_auditable_sixty_forty_dataset(self):
        self.assertIsNotNone(
            write_data_artifacts,
            'generate_expert_annotations.write_data_artifacts is not implemented',
        )
        with tempfile.TemporaryDirectory() as directory:
            write_data_artifacts(
                build_candidate_cases(FUSION, OPERATION), Path(directory)
            )
            expected_counts = {
                'candidate_cases.jsonl': 20,
                'independent_annotations_round1.jsonl': 60,
                'expert_annotations.jsonl': 20,
                'train.jsonl': 12,
                'evaluation.jsonl': 8,
            }
            for name, count in expected_counts.items():
                rows = [json.loads(line) for line in
                        (Path(directory) / name).read_text(encoding='utf-8').splitlines()]
                self.assertEqual(len(rows), count, name)
            report = json.loads(
                (Path(directory) / 'agreement_report.json').read_text(encoding='utf-8')
            )
            self.assertEqual(report['three_expert_final_core_agreement'], 1.0)
            self.assertEqual(report['three_expert_first_round_core_agreement'], 0.9)
            for metric in report['first_round_pairwise_labeled_level_metrics']:
                self.assertEqual(metric['quadratic_weighted_kappa'], 1.0)
                self.assertEqual(metric['ordinal_mae'], 0.0)

    def test_rule_sources_are_present(self):
        for path in (
            REPO_ROOT / 'docs/接口示例/多源数据融合威胁评估请求示例.json',
            REPO_ROOT / 'src/main/resources/rules/threat-assessment/threat_level_assessment.drl',
            REPO_ROOT / 'src/main/java/com/counteruav/messaging/kafka/ThreatAssessmentRequestMapper.java',
            REPO_ROOT / 'src/main/java/com/counteruav/model/ThreatLevel.java',
            REPO_ROOT / 'src/main/java/com/counteruav/messaging/kafka/ThreatAssessmentFusionTarget.java',
        ):
            self.assertTrue(path.is_file(), path)

    def test_checked_in_artifacts_and_manifest_are_fresh(self):
        checked = SERVICE_ROOT / 'datasets/expert_annotations_v1'
        generated_names = (
            'candidate_cases.jsonl', 'independent_annotations_round1.jsonl',
            'expert_annotations.jsonl', 'train.jsonl', 'evaluation.jsonl',
            'agreement_report.json', 'boundary_verification.json')
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            write_data_artifacts(build_candidate_cases(FUSION, OPERATION), target)
            for name in generated_names:
                self.assertEqual((target / name).read_bytes(),
                                 (checked / name).read_bytes(), name)
        manifest = json.loads((checked / 'manifest.json').read_text(encoding='utf-8'))
        for name, metadata in manifest['files'].items():
            data = (checked / name).read_bytes()
            self.assertEqual(metadata['bytes'], len(data), name)
            self.assertEqual(set(metadata), {'bytes'}, name)


if __name__ == '__main__':
    unittest.main()
