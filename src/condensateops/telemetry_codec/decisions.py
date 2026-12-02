from ..schema import ContractError, instant, number
from ..schema import number
from .contracts import applicable
from .reconcile import MODE_UNAVAILABLE, reconcile_meters, reports_from_facts


def select_reading(report, at, version):
    if not report:
        return None, 'absent'
    policy = version.values
    if report['time'] > at:
        return None, 'future'
    if at - report['time'] >= policy['max_age']:
        return None, 'expired'
    if report['major'] == policy.get('major', 2) and report['unit'] == policy['canonical']:
        return report['value'], 'native'
    if report['major'] == 1 and report['unit'] == policy['legacy']:
        return report['value'] * policy['factor'], 'legacy'
    return None, 'unmapped'


def evaluate_telemetry(frame, policies):
    rows = applicable(frame, policies)
    if not rows:
        return
    sheet = rows[0]
    clock = min(frame.demand.at, instant(frame.demand.telemetry_facts.get('observed_at', frame.demand.at), 'observed_at'))
    version = frame.meter_profiles.get('telemetry_codec', {}).get('version', 0)
    for ref, entry in list(frame.walk_candidates.items()):
        reports = reports_from_facts(entry.telemetry_facts)
        if reports is None:
            value, status = select_reading(entry.telemetry_facts.get('reading'), clock, sheet)
            if value is not None and value > sheet.values['maximum']:
                value, status = None, 'range'
            if value is None:
                frame.reading_exceptions['fallback_telemetry' + '_' + status] += 1
                value = sheet.values['fallback']
            score = contribution(value, sheet.values['maximum']) * sheet.weight
            trace = {'value': round(value, 8), 'source': status, 'rule': sheet.ref, 'version': version}
            frame.walk_candidates[ref] = entry.vote('recovered_flow', score, feature_view=trace)
            continue

        # 换表支路：新旧双表先对账，再把唯一的有效流量送入与单表完全相同的打分路径。
        decision = reconcile_meters(reports, clock, sheet.values)
        if decision.mode == MODE_UNAVAILABLE:
            status = decision.failure_status or 'absent'
            frame.reading_exceptions['fallback_telemetry' + '_' + status] += 1
            value = sheet.values['fallback']
            trace = decision.trace(sheet.ref, version)
            trace['value'] = round(value, 8)
            trace['source'] = status
        else:
            value = decision.value
            trace = decision.trace(sheet.ref, version)
        score = contribution(value, sheet.values['maximum']) * sheet.weight
        frame.walk_candidates[ref] = entry.vote('recovered_flow', score, feature_view=trace)


def contribution(value, maximum):
    return min(1., value / maximum)

def check_sample_jitter(record, maximum):
    measured = record.telemetry_facts.get('sample_jitter')
    if measured is None:
        return None
    maximum = number(maximum, 'max_jitter', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (4.0 + clearance)
    return 0.33 * ratio, {'units': 's', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_reading_density(record, minimum):
    measured = record.telemetry_facts.get('reading_density')
    if measured is None:
        return None
    minimum = number(minimum, 'min_reading_density', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (6.0 + clearance)
    return 0.31 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_pressure_unit_grade(record, minimum):
    measured = record.telemetry_facts.get('pressure_unit_grade')
    if measured is None:
        return None
    minimum = number(minimum, 'min_pressure_grade', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (2.0 + clearance)
    return 0.29 * ratio, {'units': 'grade', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_saturation_limit(record, target):
    measured = record.telemetry_facts.get('saturation_limit')
    if measured is None:
        return None
    target = number(target, 'range_reference', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 25.0:
        return None
    ratio = 1 - gap / 25.0
    return 0.35 * ratio, {'units': 'percent', 'observed': measured,
                               'request': target, 'constraint': 'near'}


def operational_constraints(frame):
    checks = (
        ('max_jitter', check_sample_jitter, 'sample_jitter'),
        ('min_reading_density', check_reading_density, 'reading_density'),
        ('min_pressure_grade', check_pressure_unit_grade, 'pressure_unit_grade'),
        ('range_reference', check_saturation_limit, 'saturation_limit'),
    )
    filtered = [(field, evaluator, metric, frame.demand.telemetry_facts[field]) for field, evaluator, metric in checks
                if field in frame.demand.telemetry_facts]
    if not filtered:
        return
    for ref, entry in list(frame.walk_candidates.items()):
        explanations = dict(entry.telemetry_facts.get('criteria', {}))
        credibility = []
        for field, verify, metric, value in filtered:
            admissible = verify(entry, value)
            if admissible is None:
                frame.reject(ref, metric + '_constraint')
                break
            weight, proof = admissible
            explanations[field] = proof | {'field': metric, 'stage': 'telemetry_codec'}
            credibility.append(weight)
        else:
            frame.walk_candidates[ref] = entry.vote('telemetry_codec_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_telemetry(frame, policies)
