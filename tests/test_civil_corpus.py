import unittest

from datasets.build_civil_corpus import simulation_events, split_events
from datasets.civil_observation import replay_observations


class CivilCorpusTest(unittest.TestCase):
    def test_expectations_hold_on_both_sides_of_event_split(self):
        train, evaluation = split_events(simulation_events())
        self.assertEqual((len(train), len(evaluation)), (6, 4))
        self.assertFalse({x['event_id'] for x in train} & {x['event_id'] for x in evaluation})
        masks = set()
        for event in train + evaluation:
            actual = replay_observations(event['reports'])
            self.assertEqual(len(actual), len(event['expected']))
            for row, expected in zip(actual, event['expected']):
                masks.add(row['source_mask'])
                self.assertDictEqual({key: row[key] for key in expected}, expected)
        self.assertEqual(len(masks), 16)

    def test_split_rejects_duplicate_event_id(self):
        event = simulation_events()[0]
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            split_events([event, event])
