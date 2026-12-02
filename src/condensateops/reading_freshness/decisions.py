from ..schema import number
from ..schema import number
from .contracts import applicable


def evaluate_capacity(frame, policies):
    valid = applicable(frame, policies)
    if not valid:
        return
    sizing = valid[0]
    lower, upper = (sizing.values[k] for k in ('low', 'high'))
    desired = number(frame.demand.telemetry_facts.get('planned_liters_h', lower), 'planned_liters_h', 0, 1_000_000)
    allowance = desired * (1 + sizing.values['margin'])
    if desired < lower or allowance > upper:
        for reference in tuple(frame.walk_candidates):
            frame.reject(reference, 'flow_limit')
        return
    width = upper - lower
    for reference, choice in list(frame.walk_candidates.items()):
        ceiling = choice.telemetry_facts.get('safe_flow')
        if ceiling is None or min(ceiling, upper) < allowance:
            frame.reject(reference, 'flow_limit')
            continue
        slack = min(ceiling, upper) - allowance
        normalized = slack / width if width else 0.
        frame.walk_candidates[reference] = choice.vote('water_capacity', sizing.weight * normalized,
                                               operating_slack=round(slack, 4))




def check_backpressure(record, maximum):
    measured = record.telemetry_facts.get('backpressure')
    if measured is None:
        return None
    maximum = number(maximum, 'max_backpressure', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (6.0 + clearance)
    return 0.32 * ratio, {'units': 'kPa', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_trial_load(record, minimum):
    measured = record.telemetry_facts.get('trial_load')
    if measured is None:
        return None
    minimum = number(minimum, 'min_trial_load', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (19.0 + clearance)
    return 0.35 * ratio, {'units': 'lph', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_sample_discard(record, maximum):
    measured = record.telemetry_facts.get('sample_discard')
    if measured is None:
        return None
    maximum = number(maximum, 'max_discard', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (2.0 + clearance)
    return 0.28 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_bypass_capacity(record, minimum):
    measured = record.telemetry_facts.get('bypass_capacity')
    if measured is None:
        return None
    minimum = number(minimum, 'min_bypass', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (9.0 + clearance)
    return 0.3 * ratio, {'units': 'lph', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}


def operational_constraints(frame):
    checks = (
        ('max_backpressure', check_backpressure, 'backpressure'),
        ('min_trial_load', check_trial_load, 'trial_load'),
        ('max_discard', check_sample_discard, 'sample_discard'),
        ('min_bypass', check_bypass_capacity, 'bypass_capacity'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'reading_freshness'}
            credibility.append(weight)
        else:
            frame.walk_candidates[ref] = entry.vote('reading_freshness_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_capacity(frame, policies)
