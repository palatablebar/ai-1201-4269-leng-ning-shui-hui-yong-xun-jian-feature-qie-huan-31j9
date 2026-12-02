"""换表支路新旧双表排单规则回归。

覆盖任务约束：
* 同支路新旧表都有效且分歧很大时，排位不得信高值（虚高误报不得挤掉可靠急点），
  也不得简单按低值丢弃真异常——分歧支路照常入单并附带到场复测指引；
* 两表同刻读数换算后只差舍入误差时，紧迫度与单表完全一致；
* 观测截止之后的未来遥测不参与对账，不能改变巡检排位；
* 双表证据走既有发布入口（branch_inventory），只影响巡检排序与随单指引。
"""

import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from condensateops.desk import CondensateDesk
from condensateops.schema import WalkInquiry, MeterStop, WalkReview
from condensateops.telemetry_codec import service as codec_service
from condensateops.telemetry_codec.reconcile import (
    MODE_DIVERGENT, MODE_ROUNDING_AGREE, MODE_ONE_VALID, MODE_UNAVAILABLE,
    coerce_reports, reconcile_meters,
)
from condensateops.water_priority import service as priority_service
from condensateops.walksheet_export import service as export_service
from condensateops.branch_inventory import service as inventory_service

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / 'sample_data' / 'condensate_meter_register.json').read_text(encoding='utf-8'))
SWAP_REQUEST = json.loads((ROOT / 'sample_data' / 'swap_request.json').read_text(encoding='utf-8'))

CODEC_ROWS = DATA['seed']['operations']['telemetry_codec']
PRIORITY_ROWS = DATA['seed']['operations']['water_priority']
FRESHNESS_ROWS = DATA['seed']['operations']['reading_freshness']
WINDOW_ROWS = DATA['seed']['operations']['access_windows']
SHEET_ROWS = DATA['seed']['operations']['walksheet_export']
CLOCK = DATA['demand']['at']

BASE_FACTS = {
    'planned_liters_h': 50,
    'branch_area': 'focus-b',
    'walk_at': 20003,
    'priority_tilt': 0.2,
}


def incoming(at=CLOCK, **facts):
    request = DATA['demand'] | {'at': at, 'facts': dict(BASE_FACTS) | facts}
    return WalkReview(WalkInquiry.parse(request))


def stop(ref, values, group='south'):
    return MeterStop(ref, ref, group, dict(values))


def run_ranking_chain(frame, sheet_rows=None):
    """按 desk 的模块顺序跑排序相关阶段（不含词条与库存召回，候选直接构造）。"""
    from condensateops.reading_freshness import service as freshness_service
    from condensateops.access_windows import service as window_service
    freshness_service.evaluate(frame, FRESHNESS_ROWS)
    codec_service.evaluate(frame, CODEC_ROWS)
    priority_service.evaluate(frame, PRIORITY_ROWS)
    window_service.evaluate(frame, WINDOW_ROWS)
    export_service.evaluate(frame, sheet_rows or [dict(SHEET_ROWS[0], group_cap=20, min_score=-10)])


def meter(major, unit, value, time):
    return {'major': major, 'unit': unit, 'value': value, 'time': time}


class TestReconciliationCore(TestCase):
    POLICY = dict(CODEC_ROWS[0])

    def test_rounding_equivalent_pair_collapses_to_native_reading(self):
        reports = (('old', meter(1, 'dm3_min', 1.07, CLOCK - 4)),      # 64.2 l/h
                   ('new', meter(2, 'liters_h', 64, CLOCK - 3)))        # 64.0 l/h
        decision = reconcile_meters(reports, CLOCK, self.POLICY)
        self.assertEqual(decision.mode, MODE_ROUNDING_AGREE)
        self.assertAlmostEqual(decision.gap, 0.2, places=9)
        # 代表读数取规范原生表，值与单表路径逐位一致。
        self.assertEqual(decision.value, 64.0)
        self.assertEqual(decision.source, 'native')

    def test_divergent_pair_ranks_by_conservative_low(self):
        reports = (('old', meter(1, 'dm3_min', 1.0, CLOCK - 5)),       # 60 l/h
                   ('new', meter(2, 'liters_h', 420, CLOCK - 2)))      # 420 l/h
        decision = reconcile_meters(reports, CLOCK, self.POLICY)
        self.assertEqual(decision.mode, MODE_DIVERGENT)
        self.assertEqual(decision.value, 60.0)
        self.assertEqual(decision.source, 'legacy')
        self.assertEqual(decision.low, 60.0)
        self.assertEqual(decision.high, 420.0)
        self.assertEqual(decision.gap, 360.0)
        trace = decision.trace('desk-policy', 1)
        self.assertEqual(trace['meter_disagreement']['ranking_value_lph'], 60.0)
        self.assertEqual({r['usable'] for r in trace['meter_reports']}, {True})

    def test_future_report_after_cutoff_is_invisible(self):
        reports = (('old', meter(1, 'dm3_min', 1.0, CLOCK - 4)),       # 60 l/h valid
                   ('new', meter(2, 'liters_h', 500, CLOCK + 5)))      # future high
        decision = reconcile_meters(reports, CLOCK, self.POLICY)
        self.assertEqual(decision.mode, MODE_ONE_VALID)
        self.assertEqual(decision.value, 60.0)
        future = [o for o in decision.observations if o.role == 'new'][0]
        self.assertFalse(future.usable)
        self.assertEqual(future.source, 'future')

    def test_future_only_pair_falls_back_like_single_path(self):
        reports = (('new', meter(2, 'liters_h', 500, CLOCK + 1)),)
        decision = reconcile_meters(reports, CLOCK, self.POLICY)
        self.assertEqual(decision.mode, MODE_UNAVAILABLE)
        self.assertEqual(decision.failure_status, 'future')
        self.assertIsNone(decision.value)

    def test_expired_and_unmapped_are_per_meter_statuses(self):
        expired = reconcile_meters((('old', meter(1, 'dm3_min', 1.0, CLOCK - 100)),), CLOCK, self.POLICY)
        self.assertEqual(expired.mode, MODE_UNAVAILABLE)
        self.assertEqual(expired.failure_status, 'expired')
        unmapped = reconcile_meters((('x', meter(17, 'liters_h', 1, CLOCK - 1)),), CLOCK, self.POLICY)
        self.assertEqual(unmapped.failure_status, 'unmapped')

    def test_rounding_tolerance_is_configurable(self):
        policy = dict(self.POLICY, rounding_tolerance=10)
        reports = (('old', meter(2, 'liters_h', 60, CLOCK - 1)),
                   ('new', meter(2, 'liters_h', 68, CLOCK - 1)))
        decision = reconcile_meters(reports, CLOCK, policy)
        self.assertEqual(decision.mode, MODE_ROUNDING_AGREE)
        strict = reconcile_meters(reports, CLOCK, dict(self.POLICY, rounding_tolerance=1))
        self.assertEqual(strict.mode, MODE_DIVERGENT)

    def test_coerce_accepts_all_ledger_shapes(self):
        sample = meter(2, 'liters_h', 64, CLOCK - 3)
        as_dict = coerce_reports({'old': meter(1, 'dm3_min', 1.07, CLOCK - 4), 'new': sample}, 'meter_swap')
        self.assertEqual([role for role, _ in as_dict], ['old', 'new'])
        as_list = coerce_reports([meter(1, 'dm3_min', 1.07, CLOCK - 4), sample], 'meter_pair')
        self.assertEqual([role for role, _ in as_list], ['old', 'new'])
        wrapped = coerce_reports([{'role': 'new', 'reading': sample}], 'meter_pair')
        self.assertEqual(wrapped[0][0], 'new')
        canonical = {'meters': [{'role': 'old', 'sample': meter(1, 'dm3_min', 1.0, CLOCK - 4)},
                                {'role': 'new', 'sample': sample}]}
        again = coerce_reports(canonical, 'meter_pair')
        self.assertEqual(len(again), 2)
        # 其他常见字段命名与裸读数列表形态同样可对账。
        alias = coerce_reports([meter(2, 'liters_h', 60, CLOCK - 1),
                                meter(2, 'liters_h', 61, CLOCK - 1)], 'meter_readings')
        self.assertEqual([role for role, _ in alias], ['old', 'new'])


class TestUrgencyParityAndRanking(TestCase):
    def _codec_and_priority(self, values):
        frame = incoming()
        frame.meter_profiles['telemetry_codec'] = {'version': 1, 'digest': 'd'}
        frame.walk_candidates['opt'] = stop('opt', values)
        codec_service.evaluate(frame, CODEC_ROWS)
        priority_service.evaluate(frame, PRIORITY_ROWS)
        return frame.walk_candidates['opt']

    def test_rounding_pair_has_identical_urgency_to_single_meter(self):
        single = self._codec_and_priority({
            'fault_signal': 0.41, 'safe_flow': 150,
            'reading': meter(2, 'liters_h', 64, CLOCK - 3)})
        paired = self._codec_and_priority({
            'fault_signal': 0.41, 'safe_flow': 150,
            'meter_swap': {'old': meter(1, 'dm3_min', 1.07, CLOCK - 4),
                           'new': meter(2, 'liters_h', 64, CLOCK - 3)}})
        self.assertEqual(paired.telemetry_facts['feature_view']['meter_agreement'], MODE_ROUNDING_AGREE)
        self.assertEqual(paired.telemetry_facts['calibrated_priority'],
                         single.telemetry_facts['calibrated_priority'])
        self.assertEqual(paired.score, single.score)
        self.assertEqual(paired.telemetry_facts['feature_view']['value'],
                         single.telemetry_facts['feature_view']['value'])

    def test_future_high_does_not_change_rank_vs_low_single(self):
        paired = self._codec_and_priority({
            'fault_signal': 0.4, 'safe_flow': 150,
            'meter_pair': [meter(1, 'dm3_min', 1.0, CLOCK - 4),
                           meter(2, 'liters_h', 500, CLOCK + 5)]})
        low_single = self._codec_and_priority({
            'fault_signal': 0.4, 'safe_flow': 150,
            'reading': meter(1, 'dm3_min', 1.0, CLOCK - 4)})
        self.assertEqual(paired.score, low_single.score)
        self.assertEqual(paired.telemetry_facts['calibrated_priority'],
                         low_single.telemetry_facts['calibrated_priority'])

    def test_divergent_branch_enters_sheet_with_recheck_guidance(self):
        frame = incoming()
        frame.meter_profiles['telemetry_codec'] = {'version': 1, 'digest': 'd'}
        frame.walk_candidates['swap'] = stop('swap', {
            'fault_signal': 0.45, 'safe_flow': 150,
            'access_after': 19980, 'access_before': 20120,
            'meter_pair': [meter(1, 'dm3_min', 1.0, CLOCK - 5),
                           meter(2, 'liters_h', 420, CLOCK - 2)]}, group='east')
        run_ranking_chain(frame)
        self.assertEqual([w['ref'] for w in frame.scheduled_walks], ['swap'])
        instructions = frame.scheduled_walks[0]['walk_instructions']
        self.assertTrue(instructions['meter_recheck_required'])
        self.assertTrue(instructions['recheck_meter'])
        self.assertIn('复测', instructions['guidance'])
        self.assertEqual([r['liters_per_hour'] for r in instructions['meter_readings']], [60.0, 420.0])
        self.assertEqual(frame.reading_exceptions, {})
        summary = frame.walk_trace['meter_swap_guidance']['recheck_required']
        self.assertEqual([item['ref'] for item in summary], ['swap'])

    def test_false_high_swap_does_not_crowd_reliable_urgent_point(self):
        frame = incoming()
        frame.meter_profiles['telemetry_codec'] = {'version': 1, 'digest': 'd'}
        window = {'access_after': 19970, 'access_before': 20120}
        frame.walk_candidates['reliable'] = stop('reliable', dict(window, safe_flow=200,
            fault_signal=0.93, reading=meter(2, 'liters_h', 72, CLOCK - 2)), group='central')
        frame.walk_candidates['false-high'] = stop('false-high', dict(window, safe_flow=150,
            fault_signal=0.45,
            meter_pair=[meter(1, 'dm3_min', 1.0, CLOCK - 5),
                        meter(2, 'liters_h', 420, CLOCK - 2)]), group='east')
        frame.walk_candidates['real-anomaly'] = stop('real-anomaly', dict(window, safe_flow=120,
            fault_signal=0.82,
            meter_swap={'old': meter(1, 'dm3_min', 0.9, CLOCK - 10),
                        'new': meter(2, 'liters_h', 210, CLOCK - 2)}), group='west')
        run_ranking_chain(frame)
        order = [w['ref'] for w in frame.scheduled_walks]
        self.assertLess(order.index('reliable'), order.index('false-high'))
        # 真异常分歧支路仍然入单，且排在虚高支路之前（高故障信号保留其紧迫度）。
        self.assertIn('real-anomaly', order)
        self.assertLess(order.index('real-anomaly'), order.index('false-high'))
        by_ref = {w['ref']: w for w in frame.scheduled_walks}
        self.assertTrue(by_ref['false-high']['walk_instructions']['meter_recheck_required'])
        self.assertTrue(by_ref['real-anomaly']['walk_instructions']['meter_recheck_required'])


class TestInventoryContractRoundTrip(TestCase):
    def test_meter_swap_row_publishes_and_indexes(self):
        row = {
            'ref': 'swap-contract', 'label': '换表合同往返点', 'group': 'south',
            'field': '冷凝回水 换表 复测', 'keywords': ['冷凝回水', '换表'],
            'location_code': 'focus-b', 'starts': 19700, 'ends': None, 'quality': 0.8,
            'meter_swap': {'old': meter(1, 'dm3_min', 1.0, 19996),
                           'new': meter(2, 'liters_h', 64, 19997)},
            'safe_flow': 150, 'fault_signal': 0.4,
            'access_after': 19980, 'access_before': 20120,
            'branch_depth': 9.0, 'sample_jitter': 3.0, 'trial_load': 40.0,
        }
        stored, denied = inventory_service.apply_patch([], [row], 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]['meter_swap']['meters'][1]['sample']['value'], 64)
        # 归一化后的行可再次发布（模拟下一版增量）并参与倒排索引。
        again, denied_again = inventory_service.apply_patch(stored, stored, 2)
        self.assertEqual(denied_again, [])
        pairs = list(inventory_service.index_rows(again))
        self.assertTrue(any(ref == 'swap-contract' for ref, _token in pairs))
        self.assertIn('换表', {token for _ref, token in pairs})

    def test_malformed_pair_is_rejected_with_code(self):
        row = {'ref': 'swap-bad', 'label': '坏双表', 'group': 'south',
               'field': '冷凝回水 换表', 'keywords': ['冷凝回水'], 'starts': 19700,
               'meter_pair': [{'major': 2, 'unit': 'liters_h', 'value': 1}]}  # 缺 time
        _, denied = inventory_service.apply_patch([], [row], 1)
        self.assertEqual([item['code'] for item in denied], ['invalid_meter_pair'])
        bad_dict = {'ref': 'swap-bad2', 'label': '坏双表二', 'group': 'south',
                    'field': '冷凝回水 换表', 'keywords': ['冷凝回水'], 'starts': 19700,
                    'meter_swap': {'old': {'major': 2, 'unit': 'liters_h', 'value': 1}}}
        _, denied_dict = inventory_service.apply_patch([], [bad_dict], 1)
        self.assertEqual([item['code'] for item in denied_dict], ['unknown_feature_shape'])


class TestDeskOrderWalkEntry(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.desk = CondensateDesk(Path(self.tmp.name) / 'swap.sqlite3')
        receipt = self.desk.publish(deepcopy(DATA['seed']))
        self.assertEqual(receipt['revision'], 1)

    def test_swap_request_orders_and_guides_through_existing_entry(self):
        reply = self.desk.lookup(deepcopy(SWAP_REQUEST))
        self.assertEqual(reply['revision'], 1)
        self.assertEqual(reply['context']['decision'], 'order-walk_ready')
        by_ref = {item['ref']: item for item in reply['result']}
        for ref in ('swap-rounded-b', 'swap-false-high', 'swap-real-anomaly',
                    'swap-future-probe', 'urgent-reliable'):
            self.assertIn(ref, by_ref)

        order = [item['ref'] for item in reply['result']]
        self.assertLess(order.index('urgent-reliable'), order.index('swap-false-high'))

        false_high = by_ref['swap-false-high']
        instructions = false_high['walk_instructions']
        self.assertTrue(instructions['meter_recheck_required'])
        self.assertTrue(instructions['recheck_meter'])
        self.assertIn('到场', instructions['guidance'])
        self.assertEqual([r['liters_per_hour'] for r in instructions['meter_readings']], [60.0, 420.0])
        self.assertEqual(false_high['walk_stop']['reading']['value'], 60.0)

        # 舍入一致的换表支路紧迫度与同读数单表支路逐位相同。
        rounded = by_ref['swap-rounded-b']
        single_b = by_ref['replacement-b']
        self.assertEqual(rounded['calibrated_priority'], single_b['calibrated_priority'])
        self.assertEqual(rounded['walk_stop']['reading']['meter_agreement'], MODE_ROUNDING_AGREE)

        # 截止后的 500 l/h 遥测被隔离为 future，排位值仍是截止前的 60。
        future_probe = by_ref['swap-future-probe']
        reading = future_probe['walk_stop']['reading']
        self.assertEqual(reading['meter_agreement'], MODE_ONE_VALID)
        self.assertEqual(reading['value'], 60.0)
        future_report = [r for r in reading['meter_reports'] if r['role'] == 'new'][0]
        self.assertEqual(future_report['source'], 'future')
        self.assertFalse(future_report['usable'])

        summary_refs = {item['ref'] for item in reply['context']['meter_swap_guidance']['recheck_required']}
        self.assertEqual(summary_refs, {'swap-false-high', 'swap-real-anomaly'})

    def test_same_request_is_deterministic(self):
        first = self.desk.lookup(deepcopy(SWAP_REQUEST))
        second = self.desk.lookup(deepcopy(SWAP_REQUEST))
        self.assertEqual(first['result'], second['result'])
        self.assertEqual(first['profiles'], second['profiles'])

    def test_main_demand_still_runs_and_keeps_recheck_branches_available(self):
        reply = self.desk.lookup(deepcopy(DATA['demand']))
        self.assertTrue(reply['result'])
        # 主样本请求 limit=5：虚高支路不得压过可靠急点占据首位。
        self.assertEqual(reply['result'][0]['ref'], 'urgent-reliable')
        false_high = next(item for item in reply['result'] if item['ref'] == 'swap-false-high')
        self.assertTrue(false_high['walk_instructions']['meter_recheck_required'])
