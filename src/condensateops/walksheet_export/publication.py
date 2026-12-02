from collections import Counter, defaultdict
from heapq import heappop, heappush
from .contracts import outlet

def select_representatives(frame, versions):
    settings = outlet(frame,versions)
    by_group = defaultdict(list)
    for ref, model in tuple(frame.walk_candidates.items()):
        if model.score < settings.min_score:
            frame.reject(ref, 'below_evidence_floor')
            continue
        evidence = result_record(model,frame)
        if validate_proof(evidence,frame):
            by_group[model.group].append((model,evidence))
        else:
            frame.reject(ref,'publication_evidence_missing')
    candidates = []
    for group, packets in by_group.items():
        packets.sort(key=lambda pair: operational_priority(pair[0],frame))
        extras = packets[settings.group_cap:]
        for model,_ in extras:
            frame.reject(model.ref,'publication_group_limit')
        candidates.extend(packets[:settings.group_cap])
    primary = settings.fields.get('mandatory_group')
    candidates.sort(key=lambda pair: (primary is not None and pair[0].group!=primary, operational_priority(pair[0],frame)))
    delivered = [packet for _,packet in candidates[:frame.demand.limit]]
    if len(delivered) < settings.fields.get('minimum_choices',0) or (primary and not any(x['group']==primary for x in delivered)):
        frame.reading_exceptions['coverage_below_publication_minimum'] += 1
    return finalize(frame,settings,delivered)


def operational_priority(option, frame):
    at = frame.demand.at
    request = frame.demand.telemetry_facts
    return (-(option.telemetry_facts.get('feature_view',{}).get('source') in ('native','legacy')), -option.telemetry_facts.get('calibrated_priority', 0), -option.score, option.ref)


def finalize(frame, proof, delivered):
    frame.scheduled_walks = delivered
    frame.walk_trace['decision'] = 'order-walk_ready' if delivered else 'order-walk_no_action'
    frame.walk_trace['publication'] = proof.ref
    attach_meter_swap_guidance(frame)
    attach_bundle(frame)
    publication_record(frame)


def attach_meter_swap_guidance(frame):
    """汇总随单双表指引，供入口应答的 context 与台账核对使用。"""
    rechecks, equivalent, partial = [], [], []
    for item in frame.scheduled_walks:
        instructions = item.get('walk_instructions') or {}
        agreement = instructions.get('meter_agreement')
        if not agreement or agreement == 'single':
            continue
        entry = {'ref': item.get('ref'), 'label': item.get('label'),
                 'agreement': agreement, 'guidance': instructions.get('guidance')}
        if instructions.get('meter_recheck_required'):
            entry['reading_gap_lph'] = instructions.get('reading_gap_lph')
            entry['meter_readings'] = instructions.get('meter_readings')
            rechecks.append(entry)
        elif agreement == 'rounding_agree':
            equivalent.append(entry)
        else:
            partial.append(entry)
    if rechecks or equivalent or partial:
        frame.walk_trace['meter_swap_guidance'] = {
            'recheck_required': rechecks,
            'rounding_agreed': equivalent,
            'partial_or_unavailable': partial,
            'policy': 'divergent_pairs_enter_walksheet_with_onsite_recheck'}


RESULT_KEYS = ('feature_view', 'calibrated_priority', 'itinerary', 'recall', 'criteria', 'source_trace')


def result_record(entry, frame):
    record = entry.deliver(RESULT_KEYS)
    record['walk_stop'] = {'branch': entry.ref, 'reading': entry.telemetry_facts.get('feature_view'), 'visit_at': entry.telemetry_facts.get('itinerary', {}).get('start')}
    return record


KNOWN_CRITERIA = ('minimum_depth', 'max_round_minutes', 'expected_inlet_level', 'max_jitter', 'min_reading_density', 'min_pressure_grade', 'range_reference', 'max_backpressure', 'min_trial_load', 'max_discard', 'min_bypass', 'target_incident_rate', 'min_joint_margin', 'min_tested_valves', 'max_water_loss', 'max_blocked_legs', 'moisture_reference', 'min_stop_priority', 'max_pass_length')

def attach_bundle(frame):
    status = {'missing': [], 'applied': {}, 'active_release_profiles': len(frame.meter_profiles)}
    requested = [field for field in KNOWN_CRITERIA if field in frame.demand.telemetry_facts]
    for field in requested:
        values = [item['criteria'][field] for item in frame.scheduled_walks if field in item.get('criteria', {})]
        if not values:
            status['missing'].append(field)
            continue
        readings = [proof['observed'] for proof in values]
        status['applied'][field] = {'stage': values[0]['stage'], 'min': min(readings), 'max': max(readings),
                                    'coverage': len(values), 'units': values[0]['units']}
    if requested:
        frame.walk_trace['evidence'] = status


def meter_guidance(sample):
    """把双表对账结果转成随单指引；分歧支路必须提示班组到场复测。"""
    agreement = sample.get('meter_agreement', 'single')
    guidance = {'meter_agreement': agreement}
    reports = sample.get('meter_reports') or ()
    readings = [{'role': item.get('role'), 'time': item.get('time'),
                 'liters_per_hour': item.get('value'), 'source': item.get('source'),
                 'usable': item.get('usable')} for item in reports]
    if agreement == 'divergent':
        disagreement = sample.get('meter_disagreement') or {}
        guidance.update({
            'meter_recheck_required': True,
            'meter_readings': readings,
            'reading_gap_lph': disagreement.get('gap_lph'),
            'ranking_value_lph': disagreement.get('ranking_value_lph', sample.get('value')),
            'guidance': ('换表支路新旧表同刻换算读数仍有分歧，排位按保守低值计算；'
                         '班组到场后用校准仪表对该冷凝水支路复测，核对换表台账与两块表计，'
                         '以现场复测值为准并回填结果。'),
        })
    elif agreement == 'rounding_agree':
        guidance.update({
            'meter_pair_equivalent': True,
            'meter_readings': readings,
            'guidance': '新旧表同刻读数换算后仅差舍入误差，紧迫度与单表一致；随单核对两块表计读数即可。',
        })
    elif agreement == 'one_valid':
        guidance.update({
            'meter_pair_partial': True,
            'meter_readings': readings,
            'guidance': '双表中仅一块在观测截止前有效，排位按有效表计计算；到场确认另一块表计状态并补测。',
        })
    elif agreement == 'unavailable':
        guidance.update({
            'meter_pair_unavailable': True,
            'meter_readings': readings,
            'guidance': '换表支路两块表计在观测截止前均无有效读数，已按保守兜底流量排位；到场先核对表计与遥测链路并复测。',
        })
    return guidance


def validate_proof(packet, frame):
    walk = packet['walk_stop']
    sample = walk.get('reading')
    if sample:
        if sample['value'] < 0 or sample['version'] <= 0 and frame.meter_profiles:
            return False
        instructions = {'visit_at': walk['visit_at'], 'liters_per_hour': sample['value'],
                        'recheck_meter': sample['source'] not in ('native', 'legacy')}
        # 只有经过双表对账的证据才附加随单指引；普通单表支路保持原有指引结构。
        if sample.get('meter_agreement'):
            instructions.update(meter_guidance(sample))
            # 两表实质分歧时，即使排位取的是有效表计，也必须到场复测。
            if sample.get('meter_agreement') == 'divergent':
                instructions['recheck_meter'] = True
        packet['walk_instructions'] = instructions
    return True


from ..schema import checksum


def publication_record(frame):
    if not frame.scheduled_walks:
        return
    proof = [value['walk_instructions'] for value in frame.scheduled_walks if 'walk_instructions' in value]
    origin = {name: frame.meter_profiles[name] for name in ('return_pipe_terms', 'branch_inventory', 'access_windows', 'walksheet_export') if name in frame.meter_profiles}
    packet = {'records': proof, 'catalogue': origin, 'scope': frame.demand.scope, 'time': frame.demand.at}
    if proof:
        frame.walk_trace['walksheet_export_receipt'] = {'count': len(proof), 'digest': checksum(packet),
                                                         'versions': {key: value['version'] for key, value in origin.items()}}
