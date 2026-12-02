import json
from pathlib import Path
from unittest import TestCase

from condensateops.schema import WalkInquiry, MeterStop, WalkReview
from condensateops.reading_freshness import service
from condensateops.reading_freshness import decisions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'condensate_meter_register.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['reading_freshness']
BASE_FACTS = ('planned_liters_h', 'branch_area', 'walk_at', 'priority_tilt')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, **telemetry_facts):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | telemetry_facts}
    return WalkReview(WalkInquiry.parse(request))



def ready(values, **request):
    frame = incoming(**request)
    frame.walk_candidates['option'] = MeterStop('option','candidate','north',values)
    return frame


class TestBusinessRules(TestCase):
    def test_reject_duplicate_references(self):
        # TRAP-14: same sheet has two competing updates for a single business key.
        updates = [ROWS[0], ROWS[0]]
        stored, denied = service.apply_patch([], updates, 1)
        self.assertEqual(stored, [])
        self.assertEqual([row['code'] for row in denied], ['duplicate_patch_key'] * 2)

    def test_all_supplied_rows_round_trip(self):
        stored, denied = service.apply_patch([], ROWS, 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), len(ROWS))
        actual = [type(row['ref']) for row in stored]
        self.assertEqual(actual, [str] * len(ROWS))

    def test_tombstone_writes_one_record(self):
        stored, _ = service.apply_patch([], ROWS, 1)
        after, denied = service.apply_patch(stored, [{'ref': ROWS[0]['ref'], 'delete': True}], 2)
        self.assertEqual(denied, [])
        self.assertEqual(len(after), len(stored) - 1)
        self.assertNotIn(ROWS[0]['ref'], {row['ref'] for row in after})


    def test_reserve_changes_admissible_limit(self):
        frame = ready({'safe_flow': 600}, **{'planned_liters_h': ROWS[0]['low']})
        service.evaluate(frame, ROWS)
        self.assertGreaterEqual(frame.walk_candidates['option'].telemetry_facts['operating_slack'], 0)

    def test_weak_candidate_cannot_offer_capacity(self):
        result = ready({'safe_flow': 0}, **{'planned_liters_h': ROWS[0]['low']})
        service.evaluate(result, ROWS)
        self.assertEqual(result.reading_exceptions['flow_limit'], 1)

    def test_degenerate_capacity_range(self):
        # TRAP-36: a zero-width range should have zero contribution, rather than a divide by zero.
        only = dict(ROWS[0], low=10, high=10, margin=0)
        frame = ready({'safe_flow': 10}, **{'planned_liters_h': 10})
        service.evaluate(frame, [only])
        self.assertEqual(frame.walk_candidates['option'].votes[-1][1], 0)
