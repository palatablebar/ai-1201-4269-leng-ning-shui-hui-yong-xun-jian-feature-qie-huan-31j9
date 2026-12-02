from ..schema import instant
from ..schema import number
from .contracts import applicable


def evaluate_window(frame, policies):
    windows = applicable(frame, policies)
    if not windows:
        return
    calendar = windows[0]
    contract = calendar.values
    wanted = instant(frame.demand.telemetry_facts.get('walk_at', frame.demand.at), 'walk_at')
    # A request may reserve a future window, but the calendar cannot supply a past reservation.
    first = max(frame.demand.at, wanted)
    for reference, action in list(frame.walk_candidates.items()):
        opens = action.telemetry_facts.get(contract['start_field'])
        stops = action.telemetry_facts.get(contract['end_field'])
        if opens is None or stops is None:
            frame.reject(reference, 'missing_window')
            continue
        begins = max(opens, first)
        latest = stops - contract['cutoff']
        ends = begins + contract['span']
        if not opens < stops or begins >= latest or ends > latest:
            frame.reject(reference, 'branch_inaccessible')
            continue
        slack = latest - ends
        weight = window_value(begins, first, slack, calendar.weight)
        frame.walk_candidates[reference] = action.vote('walk_slot', weight,
                                                itinerary={'opens': opens, 'start': begins, 'finish': ends, 'deadline': latest})


def window_value(begins, first, slack, weight):
    return weight / (1 + (begins - first) / 12) + min(.25, slack / 60)

def check_route_closed(record, maximum):
    measured = record.telemetry_facts.get('route_closed')
    if measured is None:
        return None
    maximum = number(maximum, 'max_blocked_legs', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (2.0 + clearance)
    return 0.3 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_moisture_tolerance(record, target):
    measured = record.telemetry_facts.get('moisture_tolerance')
    if measured is None:
        return None
    target = number(target, 'moisture_reference', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 8.0:
        return None
    ratio = 1 - gap / 8.0
    return 0.37 * ratio, {'units': 'percent', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_stop_priority(record, minimum):
    measured = record.telemetry_facts.get('stop_priority')
    if measured is None:
        return None
    minimum = number(minimum, 'min_stop_priority', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (3.0 + clearance)
    return 0.34 * ratio, {'units': 'grade', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_pass_length(record, maximum):
    measured = record.telemetry_facts.get('pass_length')
    if measured is None:
        return None
    maximum = number(maximum, 'max_pass_length', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (22.0 + clearance)
    return 0.26 * ratio, {'units': 'm', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('max_blocked_legs', check_route_closed, 'route_closed'),
        ('moisture_reference', check_moisture_tolerance, 'moisture_tolerance'),
        ('min_stop_priority', check_stop_priority, 'stop_priority'),
        ('max_pass_length', check_pass_length, 'pass_length'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'access_windows'}
            credibility.append(weight)
        else:
            frame.walk_candidates[ref] = entry.vote('access_windows_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_window(frame, policies)
