import unittest

from datasets.build_civil_corpus import frame, simulation_events, split_events
from datasets.civil_observation import replay_observations
from threat_agent.core import ValidationError, validate_fusion


class CivilCorpusTest(unittest.TestCase):
    def test_link_type_uses_the_wire_enum_in_both_sources(self):
        for source in ('sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys'):
            for value in ('0', '1', '2', '3', '4', '5', 'UNKNOWN', '-1', '6', 1, True, None, ''):
                with self.subTest(source=source, value=value):
                    fusion = frame('test', 0, mask='1111')
                    for radio in ('sourceRadioSignalEntitys', 'sourceRadioPhotoTargetEntitys'):
                        fusion[radio][0]['Link_Type'] = '0'
                    fusion[source][0]['Link_Type'] = value
                    if value in ('0', '1', '2', '3', '4', '5'):
                        self.assertEqual(validate_fusion(fusion)[source][0]['Link_Type'], value)
                    else:
                        with self.assertRaisesRegex(ValidationError, 'Link_Type'):
                            validate_fusion(fusion)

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
