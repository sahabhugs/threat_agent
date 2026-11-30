import copy
import unittest

from datasets.civil_observation import SOURCE_KEYS, replay_observations, validate_observation
from threat_agent.core import ValidationError


def frame(target='A', station='S1', time=1000, **extra):
    return {
        'target_id': target, 'reportingStation': station, 'timestamp': time,
        'blacklisted': False, **{key: [] for key in SOURCE_KEYS}, **extra,
    }


class CivilObservationTest(unittest.TestCase):
    def test_wire_aircraft_type_is_optional_nullable_text_and_preserved(self):
        for aircraft_type in ('multirotor', None):
            report = frame(aircraft_type=aircraft_type)
            self.assertEqual(validate_observation(report), report)
        self.assertNotIn('aircraft_type', validate_observation(frame()))
        with self.assertRaisesRegex(ValidationError, 'aircraft_type'):
            validate_observation(frame(aircraft_type=17))

    def test_an_empty_source_array_is_not_an_omitted_key(self):
        self.assertEqual(replay_observations([frame()])[0]['source_mask'], '0000')
        incomplete = frame()
        del incomplete[SOURCE_KEYS[0]]
        with self.assertRaisesRegex(ValidationError, SOURCE_KEYS[0]):
            validate_observation(incomplete)

    def test_replay_separates_interleaved_targets_and_stations(self):
        reports = [frame(), frame(target='B'), frame(station='S2'),
                   frame(time=2000), frame(station='S2', time=3000)]
        original = copy.deepcopy(reports)
        result = replay_observations(reports)
        self.assertEqual([row['sample_count'] for row in result], [1, 1, 1, 2, 2])
        self.assertEqual(result[3]['sampling_status'], 'COMPLETE')
        self.assertEqual(result[3]['source_mask'], '0000')
        self.assertEqual(reports, original)

    def test_replay_distinguishes_duplicate_conflict_and_late_arrival(self):
        earlier = frame(time=1000, speed=1)
        later = frame(time=9000, speed=2)
        results = replay_observations([earlier, later, later, {**later, 'speed': 3}, earlier])
        self.assertEqual(results[1]['sampling_status'], 'GAPPED')
        self.assertEqual(results[2]['duplicate_event_count'], 1)
        self.assertEqual(results[3]['sampling_status'], 'CONFLICTING_EVIDENCE')
        self.assertEqual(results[4]['arrival_status'], 'LATE')
        self.assertEqual(results[4]['sample_count'], 1)

    def test_replay_requires_explicit_event_time(self):
        with self.assertRaisesRegex(ValidationError, 'timestamp'):
            validate_observation(frame(time=None))

    def test_a_repeated_conflicting_value_is_both_a_duplicate_and_a_conflict(self):
        one, two = frame(speed=1), frame(speed=2)
        last = replay_observations([one, two, two])[-1]
        self.assertEqual(last['sampling_status'], 'CONFLICTING_EVIDENCE')
        self.assertEqual(last['duplicate_event_count'], 1)

    def test_window_gap_and_lateness_boundaries_are_inclusive(self):
        rows = replay_observations(frame(time=time) for time in (0, 5000, 10000, 8000))
        self.assertEqual(rows[1]['sampling_status'], 'COMPLETE')
        self.assertEqual(rows[2]['sample_count'], 3)
        self.assertEqual(rows[3]['arrival_status'], 'OUT_OF_ORDER')
        self.assertEqual(rows[3]['late_by_ms'], 2000)

    def test_default_thirty_point_history_keeps_all_twenty_four_reports(self):
        rows = replay_observations(frame(time=time) for time in range(24))
        self.assertEqual(rows[-1]['sample_count'], 24)

    def test_history_summary_compacts_repeated_source_availability(self):
        reports = [frame(time=1000 * index) for index in range(8)]
        original = copy.deepcopy(reports)
        summary = replay_observations(reports)[-1].get('history_summary')

        self.assertEqual(summary, {
            'report_count': 8,
            'keyframes': [
                {'timestamp': 0, 'sources': [{'source_mask': '0000', 'ref': '/0'}]},
                {'timestamp': 7000, 'sources': [{'source_mask': '0000', 'ref': '/7'}]},
            ],
            'gaps': [],
            'conflicts': [],
        })
        self.assertEqual(reports, original)

    def test_history_summary_preserves_gaps_and_conflicts_at_the_same_time(self):
        reports = [frame(time=0), frame(target='B', time=500),
                   frame(time=1000), frame(time=7001, speed=1),
                   frame(time=7001, speed=2), frame(time=8000)]
        summary = replay_observations(reports)[-1].get('history_summary', {})

        self.assertEqual(summary.get('report_count'), 5)
        self.assertEqual(summary.get('gaps'), [
            {'start_ms': 1000, 'end_ms': 7001, 'duration_ms': 6001, 'refs': ['/2', '/3']},
        ])
        self.assertEqual(summary.get('conflicts'), [
            {'timestamp': 7001, 'refs': ['/3', '/4']},
        ])

    def test_history_summary_keeps_source_changes_and_excludes_future_reports(self):
        radar = {'target_id': 'fixture',
                 'quality_meta': {'source_id': 'fixture', 'sensor_time_us': 2000000,
                                  'gateway_recv_time_us': 2000000,
                                  'trust_level': 0, 'verify_status': 0},
                 'lon': 0, 'lat': 0, 'alt_m': 0, 'radial_speed_m_s': 0}
        reports = [frame(time=0), frame(time=1000),
                   frame(time=2000, sourceRadarTargets=[radar]),
                   frame(time=5000), frame(time=3500)]
        summary = replay_observations(reports)[-1].get('history_summary', {})

        self.assertEqual(summary.get('keyframes'), [
            {'timestamp': 0, 'sources': [{'source_mask': '0000', 'ref': '/0'}]},
            {'timestamp': 2000, 'sources': [{'source_mask': '1000', 'ref': '/2'}]},
            {'timestamp': 3500, 'sources': [{'source_mask': '0000', 'ref': '/4'}]},
        ])


if __name__ == '__main__':
    unittest.main()
