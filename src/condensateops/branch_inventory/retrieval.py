from collections import Counter, defaultdict
from math import log1p
import re

from ..schema import MeterStop, active, instant, number, phrase, terms

class Shelf:
    def __init__(self, rows):
        self.listings = tuple(rows)

    def lexical(self, frame, eligible):
        valid = list(eligible.values())
        if not valid:
            return
        query = tuple(dict.fromkeys(frame.branch_terms))
        vocabulary = {row.ref: Counter(re.findall(r'[^\W_]+',phrase(row.label+' '+row.field))) for row in valid}
        df = Counter(symbol for tokens in vocabulary.values() for symbol in query if tokens[symbol])
        document_mean = sum(sum(count.values()) for count in vocabulary.values())/len(valid)
        for record in valid:
            if frame.indexed is not None and record.ref not in frame.indexed:
                continue
            counts = vocabulary[record.ref]
            title = set(terms(record.label))
            aliases = {word for text in record.keywords for word in terms(text)}
            length = sum(counts.values())
            hits = {}
            for token in query:
                occurrences = counts[token] + int(token in aliases)
                if not occurrences:
                    continue
                importance = log1p((len(valid) - df[token] + .5)/(df[token] + .5))
                saturation = occurrences*2.1/(occurrences + 1.1*(.65 + .35*length/max(1,document_mean)))
                hits[token] = importance*saturation*(1.3 if token in title else 1)
            if hits:
                yield record, sum(hits.values()) / max(1,len(query)) + .12*record.quality, hits


def lexical_candidates(frame, rows):
    shelf = Shelf(rows)
    visible = {}
    for row in shelf.listings:
        if row.ref in frame.withdrawn or not active(row, frame.demand.at):
            continue
        if permitted(frame, row):
            visible[row.ref] = row
    scores = list(shelf.lexical(frame, visible))
    for row, weight, hits in scores:
        telemetry_facts = row.telemetry_facts | {'starts': row.starts, 'ends': row.ends, 'field': row.field,
                             'keywords': row.keywords, 'matched': sorted(hits)}
        frame.walk_candidates[row.ref] = MeterStop(row.ref, row.label, row.group, telemetry_facts).vote('lexical', weight)
    augment(frame, visible)
    operational_constraints(frame)


def permitted(frame, row):
    return True
RRF_OFFSET = 17
LEXICAL_WEIGHT = 1.05
DOMAIN_WEIGHT = 0.55
DOMAIN_LABEL = 'telemetry_codec'

def domain_lane(frame, inventory):
    selected_branch = frame.demand.telemetry_facts.get('branch_area')
    if selected_branch is None:
        return ()
    return ordered((.5 + row.telemetry_facts.get('fault_signal', 0), reference)
                   for reference, row in inventory.items() if row.telemetry_facts.get('location_code') == selected_branch)


def ordered(scored):
    above_zero = (pair for pair in scored if pair[0] > 0)
    return tuple(ref for _, ref in sorted(above_zero, key=lambda pair: (-pair[0], pair[1]))[:120])


def reciprocal(lanes):
    sums = defaultdict(float)
    for weight, ranking in lanes:
        for position, ref in enumerate(dict.fromkeys(ranking), 1):
            sums[ref] += weight / (RRF_OFFSET + position)
    return dict(sums)


def augment(frame, visible):
    rank_based = tuple(item.ref for item in frame.ordered())
    policy_based = domain_lane(frame, visible)
    fused = reciprocal(((LEXICAL_WEIGHT, rank_based), (DOMAIN_WEIGHT, policy_based)))
    for ref, normal in fused.items():
        previous = frame.walk_candidates.get(ref)
        listing = visible[ref]
        if previous is None:
            telemetry_facts = listing.telemetry_facts | {'starts': listing.starts, 'ends': listing.ends, 'field': listing.field,
                                     'keywords': listing.keywords, 'matched': []}
        else:
            telemetry_facts = previous.telemetry_facts
        methods = tuple(method for method, ordering in (('term', rank_based), (DOMAIN_LABEL, policy_based)) if ref in ordering)
        frame.walk_candidates[ref] = MeterStop(ref, listing.label, listing.group, telemetry_facts | {'recall': methods}).vote('rank_fusion', normal * RRF_OFFSET)
    frame.walk_trace['recall'] = {'terms': len(rank_based), DOMAIN_LABEL: len(policy_based)}


def check_branch_depth(record, minimum):
    measured = record.telemetry_facts.get('branch_depth')
    if measured is None:
        return None
    minimum = number(minimum, 'minimum_depth', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (6.0 + clearance)
    return 0.31 * ratio, {'units': 'm', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_schedule_minutes(record, maximum):
    measured = record.telemetry_facts.get('schedule_minutes')
    if measured is None:
        return None
    maximum = number(maximum, 'max_round_minutes', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (20.0 + clearance)
    return 0.32 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_inlet_level(record, target):
    measured = record.telemetry_facts.get('inlet_level')
    if measured is None:
        return None
    target = number(target, 'expected_inlet_level', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 5.0:
        return None
    ratio = 1 - gap / 5.0
    return 0.34 * ratio, {'units': 'm', 'observed': measured,
                               'request': target, 'constraint': 'near'}


def operational_constraints(frame):
    checks = (
        ('minimum_depth', check_branch_depth, 'branch_depth'),
        ('max_round_minutes', check_schedule_minutes, 'schedule_minutes'),
        ('expected_inlet_level', check_inlet_level, 'inlet_level'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'branch_inventory'}
            credibility.append(weight)
        else:
            frame.walk_candidates[ref] = entry.vote('branch_inventory_measurements', sum(credibility), criteria=explanations)
