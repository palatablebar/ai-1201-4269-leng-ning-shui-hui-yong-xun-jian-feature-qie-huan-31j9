from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import re
import time
import unicodedata


class ContractError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def checksum(value):
    return hashlib.sha256(encode(value).encode('utf-8')).hexdigest()


def phrase(value):
    normalized = unicodedata.normalize('NFKC', value).casefold()
    return ' '.join(normalized.split())


def terms(value):
    return tuple(dict.fromkeys(re.findall(r'[^\W_]+', phrase(value))))


def text(value, field, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ContractError('invalid_text', field)
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ContractError('invalid_text', field)
    return value.strip()


def key(value, name='key'):
    value = text(value, name, 96)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,95}', value):
        raise ContractError('invalid_key', name)
    return value


def integer(value, name, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ContractError('invalid_integer', name)
    return value


def number(value, name, lower, upper):
    if type(value) not in (float, int) or not lower <= value <= upper:
        raise ContractError('invalid_number', name)
    return float(value)


def choices(value, name, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ContractError('invalid_choice', name)
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise ContractError('invalid_boolean', name)
    return value


def strings(value, name, normalizer=text):
    if not isinstance(value, (list, tuple)) or len(value) > 32:
        raise ContractError('invalid_list', name)
    return tuple(dict.fromkeys(normalizer(item, name) for item in value))


def instant(value, name):
    return integer(value, name, 0, 32_503_680_000)


def temporal(row):
    begin = instant(row.get('starts', 0), 'starts')
    end = row.get('ends')
    if end is not None and instant(end, 'ends') <= begin:
        raise ContractError('invalid_window', 'ends must be strictly later than starts')
    return begin, end


@dataclass(frozen=True, slots=True)
class WalkInquiry:
    query: str
    at: int
    actor: str
    scope: str
    limit: int
    telemetry_facts: dict
    thread: str | None

    @classmethod
    def parse(cls, raw, actor=None):
        unknown = raw.keys() - {'query', 'at', 'actor', 'scope', 'limit', 'facts', 'thread'}
        if unknown:
            raise ContractError('unknown_request_field', min(unknown))
        telemetry_facts = raw.get('facts', {})
        if not isinstance(telemetry_facts, dict) or len(telemetry_facts) > 24:
            raise ContractError('invalid_facts', 'facts must be an object with at most 24 fields')
        claimed_actor = raw.get('actor', actor or 'operator')
        if actor is not None and claimed_actor != actor:
            raise ContractError('actor_mismatch', 'the request actor is determined by the gateway')
        return cls(
            text(raw.get('query'), 'query', 480),
            instant(raw.get('at', int(time.time())), 'at'),
            key(claimed_actor, 'actor'),
            key(raw.get('scope', 'desk'), 'scope'),
            integer(raw.get('limit', 5), 'limit', 1, 20),
            validate_request_filters(telemetry_facts),
            key(raw['thread'], 'thread') if raw.get('thread') is not None else None,
        )


@dataclass(frozen=True, slots=True)
class MeterStop:
    ref: str
    label: str
    group: str
    telemetry_facts: dict
    votes: tuple[tuple[str, float], ...] = ()

    @property
    def score(self):
        return math.fsum(weight for _, weight in self.votes)

    def vote(self, name, amount, **updates):
        return replace(self, votes=(*self.votes, (name, amount)), telemetry_facts=self.telemetry_facts | updates)

    def deliver(self, fields):
        result = {'ref': self.ref, 'label': self.label, 'group': self.group, 'score': round(self.score, 8),
                  'signals': {key: round(weight, 8) for key, weight in self.votes}}
        result.update({name: self.telemetry_facts[name] for name in fields if name in self.telemetry_facts})
        return result


@dataclass(slots=True)
class WalkReview:
    demand: WalkInquiry
    branch_terms: tuple[str, ...] = ()
    walk_candidates: dict[str, MeterStop] = field(default_factory=dict)
    reading_exceptions: Counter = field(default_factory=Counter)
    meter_profiles: dict = field(default_factory=dict)
    previous_round: dict = field(default_factory=dict)
    feedback: dict = field(default_factory=dict)
    internal: dict = field(default_factory=dict)
    indexed: set[str] | None = None
    withdrawn: set[str] = field(default_factory=set)
    walk_trace: dict = field(default_factory=dict)
    scheduled_walks: list[dict] = field(default_factory=list)

    def __post_init__(self):
        self.branch_terms = self.branch_terms or terms(self.demand.query)

    def reject(self, reference, reason):
        if self.walk_candidates.pop(reference, None) is not None:
            self.reading_exceptions[reason] += 1

    def ordered(self):
        return sorted(self.walk_candidates.values(), key=lambda entry: (-entry.score, entry.ref))


def active(row, at):
    return row.starts <= at and (row.ends is None or at < row.ends)



def amount(raw, label, minimum, maximum, precision):
    measurement = number(raw, label, minimum, maximum)
    quantized = round(measurement, precision)
    if abs(quantized - measurement) > 1e-9:
        raise ContractError('invalid_precision', label)
    return quantized


def measurements(raw, name):
    if not isinstance(raw, (list,tuple)) or len(raw) != 3:
        raise ContractError('invalid_dimensions', name)
    return tuple(amount(edge, name, .1, 2000, 2) for edge in raw)


def validate_request_filters(submitted):
    checked = {}
    if 'planned_liters_h' in submitted:
        planned_liters_h = submitted['planned_liters_h']
        checked['planned_liters_h'] = number(planned_liters_h, 'planned_liters_h', 0, 1_000_000)
    if 'branch_area' in submitted:
        branch_area = submitted['branch_area']
        checked['branch_area'] = text(branch_area, 'branch_area', 120)
    if 'walk_at' in submitted:
        walk_at = submitted['walk_at']
        checked['walk_at'] = instant(walk_at, 'walk_at')
    if 'priority_tilt' in submitted:
        priority_tilt = submitted['priority_tilt']
        checked['priority_tilt'] = number(priority_tilt, 'priority_tilt', -1, 1)
    if 'minimum_depth' in submitted:
        minimum_depth = submitted['minimum_depth']
        checked['minimum_depth'] = amount(minimum_depth, 'minimum_depth', 0, 25000, 3)
    if 'max_round_minutes' in submitted:
        max_round_minutes = submitted['max_round_minutes']
        checked['max_round_minutes'] = amount(max_round_minutes, 'max_round_minutes', 0, 10000, 2)
    if 'expected_inlet_level' in submitted:
        expected_inlet_level = submitted['expected_inlet_level']
        checked['expected_inlet_level'] = amount(expected_inlet_level, 'expected_inlet_level', 0, 25000, 3)
    if 'max_jitter' in submitted:
        max_jitter = submitted['max_jitter']
        checked['max_jitter'] = amount(max_jitter, 'max_jitter', 0, 100000, 3)
    if 'min_reading_density' in submitted:
        min_reading_density = submitted['min_reading_density']
        checked['min_reading_density'] = amount(min_reading_density, 'min_reading_density', 0, 10000, 0)
    if 'min_pressure_grade' in submitted:
        min_pressure_grade = submitted['min_pressure_grade']
        checked['min_pressure_grade'] = amount(min_pressure_grade, 'min_pressure_grade', 0, 10, 0)
    if 'range_reference' in submitted:
        range_reference = submitted['range_reference']
        checked['range_reference'] = amount(range_reference, 'range_reference', 0, 100, 3)
    if 'max_backpressure' in submitted:
        max_backpressure = submitted['max_backpressure']
        checked['max_backpressure'] = amount(max_backpressure, 'max_backpressure', 0, 2000, 3)
    if 'min_trial_load' in submitted:
        min_trial_load = submitted['min_trial_load']
        checked['min_trial_load'] = amount(min_trial_load, 'min_trial_load', 0, 100000, 3)
    if 'max_discard' in submitted:
        max_discard = submitted['max_discard']
        checked['max_discard'] = amount(max_discard, 'max_discard', 0, 10000, 0)
    if 'min_bypass' in submitted:
        min_bypass = submitted['min_bypass']
        checked['min_bypass'] = amount(min_bypass, 'min_bypass', 0, 100000, 3)
    if 'target_incident_rate' in submitted:
        target_incident_rate = submitted['target_incident_rate']
        checked['target_incident_rate'] = amount(target_incident_rate, 'target_incident_rate', 0, 100, 3)
    if 'min_joint_margin' in submitted:
        min_joint_margin = submitted['min_joint_margin']
        checked['min_joint_margin'] = amount(min_joint_margin, 'min_joint_margin', 0, 10, 0)
    if 'min_tested_valves' in submitted:
        min_tested_valves = submitted['min_tested_valves']
        checked['min_tested_valves'] = amount(min_tested_valves, 'min_tested_valves', 0, 10000, 0)
    if 'max_water_loss' in submitted:
        max_water_loss = submitted['max_water_loss']
        checked['max_water_loss'] = amount(max_water_loss, 'max_water_loss', 0, 100000, 3)
    if 'max_blocked_legs' in submitted:
        max_blocked_legs = submitted['max_blocked_legs']
        checked['max_blocked_legs'] = amount(max_blocked_legs, 'max_blocked_legs', 0, 10000, 0)
    if 'moisture_reference' in submitted:
        moisture_reference = submitted['moisture_reference']
        checked['moisture_reference'] = amount(moisture_reference, 'moisture_reference', 0, 100, 3)
    if 'min_stop_priority' in submitted:
        min_stop_priority = submitted['min_stop_priority']
        checked['min_stop_priority'] = amount(min_stop_priority, 'min_stop_priority', 0, 10, 0)
    if 'max_pass_length' in submitted:
        max_pass_length = submitted['max_pass_length']
        checked['max_pass_length'] = amount(max_pass_length, 'max_pass_length', 0, 25000, 3)
    extras = submitted.keys() - checked.keys()
    if extras:
        raise ContractError('unknown_business_field', min(extras))
    return checked

def extract_measurements(row):
    resolved = {}
    if 'branch_depth' in row:
        branch_depth = row['branch_depth']
        resolved['branch_depth'] = amount(branch_depth, 'branch_depth', 0, 25000, 3)
    if 'schedule_minutes' in row:
        schedule_minutes = row['schedule_minutes']
        resolved['schedule_minutes'] = amount(schedule_minutes, 'schedule_minutes', 0, 10000, 2)
    if 'inlet_level' in row:
        inlet_level = row['inlet_level']
        resolved['inlet_level'] = amount(inlet_level, 'inlet_level', 0, 25000, 3)
    if 'sample_jitter' in row:
        sample_jitter = row['sample_jitter']
        resolved['sample_jitter'] = amount(sample_jitter, 'sample_jitter', 0, 100000, 3)
    if 'reading_density' in row:
        reading_density = row['reading_density']
        resolved['reading_density'] = amount(reading_density, 'reading_density', 0, 10000, 0)
    if 'pressure_unit_grade' in row:
        pressure_unit_grade = row['pressure_unit_grade']
        resolved['pressure_unit_grade'] = amount(pressure_unit_grade, 'pressure_unit_grade', 0, 10, 0)
    if 'saturation_limit' in row:
        saturation_limit = row['saturation_limit']
        resolved['saturation_limit'] = amount(saturation_limit, 'saturation_limit', 0, 100, 3)
    if 'backpressure' in row:
        backpressure = row['backpressure']
        resolved['backpressure'] = amount(backpressure, 'backpressure', 0, 2000, 3)
    if 'trial_load' in row:
        trial_load = row['trial_load']
        resolved['trial_load'] = amount(trial_load, 'trial_load', 0, 100000, 3)
    if 'sample_discard' in row:
        sample_discard = row['sample_discard']
        resolved['sample_discard'] = amount(sample_discard, 'sample_discard', 0, 10000, 0)
    if 'bypass_capacity' in row:
        bypass_capacity = row['bypass_capacity']
        resolved['bypass_capacity'] = amount(bypass_capacity, 'bypass_capacity', 0, 100000, 3)
    if 'incident_rate' in row:
        incident_rate = row['incident_rate']
        resolved['incident_rate'] = amount(incident_rate, 'incident_rate', 0, 100, 3)
    if 'joint_margin' in row:
        joint_margin = row['joint_margin']
        resolved['joint_margin'] = amount(joint_margin, 'joint_margin', 0, 10, 0)
    if 'tested_valves' in row:
        tested_valves = row['tested_valves']
        resolved['tested_valves'] = amount(tested_valves, 'tested_valves', 0, 10000, 0)
    if 'water_loss' in row:
        water_loss = row['water_loss']
        resolved['water_loss'] = amount(water_loss, 'water_loss', 0, 100000, 3)
    if 'route_closed' in row:
        route_closed = row['route_closed']
        resolved['route_closed'] = amount(route_closed, 'route_closed', 0, 10000, 0)
    if 'moisture_tolerance' in row:
        moisture_tolerance = row['moisture_tolerance']
        resolved['moisture_tolerance'] = amount(moisture_tolerance, 'moisture_tolerance', 0, 100, 3)
    if 'stop_priority' in row:
        stop_priority = row['stop_priority']
        resolved['stop_priority'] = amount(stop_priority, 'stop_priority', 0, 10, 0)
    if 'pass_length' in row:
        pass_length = row['pass_length']
        resolved['pass_length'] = amount(pass_length, 'pass_length', 0, 25000, 3)
    return resolved
