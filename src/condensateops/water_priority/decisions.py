from math import exp

from ..schema import number
from ..schema import number
from .contracts import applicable


def logistic(logit):
    if logit >= 0:
        low_tail = exp(-logit)
        return 1 / (1 + low_tail)
    low_tail = exp(logit)
    return low_tail / (1 + low_tail)


def evaluate_priority(frame, policies):
    settings = applicable(frame, policies)
    if not settings:
        return
    row = settings[0]
    params = row.values
    tilt = number(frame.demand.telemetry_facts.get('priority_tilt', 0), 'priority_tilt', -1, 1)
    for ref, item in list(frame.walk_candidates.items()):
        observed = item.telemetry_facts.get(params['field'])
        if observed is None or observed > params['ceiling']:
            frame.reject(ref, 'telemetry_outside_range')
            continue
        feature = item.telemetry_facts.get('feature_view', {})
        logit = (observed - params['neutral']) / params['temperature']
        priority = projection(logit, feature.get('value', 0), tilt)
        frame.walk_candidates[ref] = item.vote('walk_priority', row.weight * logistic(priority),
                                        calibrated_priority=round(logistic(priority), 7))


def projection(logit, value, tilt):
    return logit + min(2., value / 90) + tilt

def check_incident_rate(record, target):
    measured = record.telemetry_facts.get('incident_rate')
    if measured is None:
        return None
    target = number(target, 'target_incident_rate', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 7.0:
        return None
    ratio = 1 - gap / 7.0
    return 0.36 * ratio, {'units': 'percent', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_joint_margin(record, minimum):
    measured = record.telemetry_facts.get('joint_margin')
    if measured is None:
        return None
    minimum = number(minimum, 'min_joint_margin', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (6.0 + clearance)
    return 0.31 * ratio, {'units': 'grade', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_tested_valves(record, minimum):
    measured = record.telemetry_facts.get('tested_valves')
    if measured is None:
        return None
    minimum = number(minimum, 'min_tested_valves', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (3.0 + clearance)
    return 0.31 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_water_loss(record, maximum):
    measured = record.telemetry_facts.get('water_loss')
    if measured is None:
        return None
    maximum = number(maximum, 'max_water_loss', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (5.0 + clearance)
    return 0.27 * ratio, {'units': 'lph', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('target_incident_rate', check_incident_rate, 'incident_rate'),
        ('min_joint_margin', check_joint_margin, 'joint_margin'),
        ('min_tested_valves', check_tested_valves, 'tested_valves'),
        ('max_water_loss', check_water_loss, 'water_loss'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'water_priority'}
            credibility.append(weight)
        else:
            frame.walk_candidates[ref] = entry.vote('water_priority_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_priority(frame, policies)
    add_meter_coherence(frame, policies)



def add_meter_coherence(frame, versions):
    # A fallback point stays schedulable. A valid branch with consistent telemetry is preferred.
    for branch, report in list(frame.walk_candidates.items()):
        evidence = report.telemetry_facts.get('feature_view')
        if not evidence or evidence['source'] not in {'legacy','native'}:
            continue
        physical_limit = report.telemetry_facts.get('safe_flow')
        if physical_limit is None or physical_limit <= 0:
            continue
        fraction = evidence['value'] / physical_limit
        if fraction <= 1:
            reward = min(.25,.4 * fraction)
            frame.walk_candidates[branch] = report.vote('flow_sensor_agreement',reward,
                reconciliation={'baseline':physical_limit,'sample_to_capacity':round(fraction,6)})
        else:
            frame.reading_exceptions['reading_above_branch_capacity'] += 1
            frame.walk_candidates[branch] = report.vote('flow_sensor_agreement',-.45,
                reconciliation={'baseline':physical_limit,'sample_to_capacity':round(fraction,6)})
