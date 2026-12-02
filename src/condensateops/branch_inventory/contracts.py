from collections import defaultdict
from dataclasses import dataclass
from math import log1p

from ..schema import ContractError, amount, extract_measurements, instant, integer, key, number, phrase, strings, temporal, terms, text


@dataclass(frozen=True, slots=True)
class MeterPoint:
    ref: str
    label: str
    group: str
    field: str
    keywords: tuple[str, ...]
    starts: int
    ends: int | None
    quality: float
    telemetry_facts: dict

    @classmethod
    def parse(cls, row):
        row = append_supplier_record(row)
        unexpected = row.keys() - {'ref', 'label', 'group', 'field', 'keywords', 'starts', 'ends', 'quality'} - ROW_FIELDS.keys()
        if unexpected:
            raise ContractError('unknown_listing_field', min(unexpected))
        starts, ends = temporal(row)
        label = text(row.get('label'), 'label', 160)
        field = text(row.get('field', label), 'field', 700)
        keywords = strings(row.get('keywords', []), 'keywords', lambda v, n: phrase(text(v, n)))
        telemetry_facts = {name: check(row[name], name) for name, check in ROW_FIELDS.items() if name in row}
        telemetry_facts.update(extract_measurements(row))
        missing = REQUIRED - telemetry_facts.keys()
        if missing:
            raise ContractError('missing_listing_field', min(missing))
        return cls(key(row.get('ref'), 'ref'), label, key(row.get('group'), 'group'), field, keywords,
                   starts, ends, number(row.get('quality', .5), 'quality', 0, 1), telemetry_facts)

    def dump(self):
        return dict(ref=self.ref, label=self.label, group=self.group, field=self.field, keywords=list(self.keywords),
                    starts=self.starts, ends=self.ends, quality=self.quality, **self.telemetry_facts)

    def token_weights(self):
        exact = terms(self.label)
        alias = {token for field in self.keywords for token in terms(field)}
        notes = set(terms(self.field))
        weighted = {token: .35 for token in notes}
        weighted.update({token: 1.15 for token in alias})
        weighted.update({token: 2.0 for token in exact})
        return weighted


def string_tags(value, name):
    return strings(value, name, lambda part, field: phrase(text(part, field, 72)))

def metric_sample(value, name):
    if not isinstance(value, dict) or value.keys() != {'major', 'unit', 'value', 'time'}:
        raise ContractError('unknown_feature_shape', name)
    return {
        'major': integer(value['major'], name + '.major', 1, 32),
        'unit': key(value['unit'], name + '.unit'),
        'value': number(value['value'], name + '.value', 0, 1_000_000),
        'time': instant(value['time'], name + '.time'),
    }


def meter_pair_role(value, name, default):
    if isinstance(value, str) and value.strip():
        return text(value, name, 24)
    return default


def meter_pair_sample(value, name):
    """换表支路的新旧双表读数，归一化为 ``{'meters': [{'role','sample'}]}``。

    支持裸读数列表（两项按新旧顺序）、带 role/reading 的包装列表，
    以及 ``{'old': 读数, 'new': 读数}`` 等键名形态；归一化结果可原样往返。
    """
    if isinstance(value, dict) and set(value) == {'meters'} and isinstance(value['meters'], (list, tuple)):
        normalized = []
        for index, entry in enumerate(value['meters']):
            if not isinstance(entry, dict) or not isinstance(entry.get('sample'), dict):
                raise ContractError('invalid_meter_pair', f'{name}.meters[{index}]')
            role = meter_pair_role(entry.get('role'), f'{name}.role', f'meter-{index + 1}')
            normalized.append({'role': role,
                               'sample': metric_sample(entry['sample'], f'{name}.meters[{index}].sample')})
        return {'meters': normalized}
    if isinstance(value, (list, tuple)):
        if not 1 <= len(value) <= 4:
            raise ContractError('invalid_meter_pair', name)
        normalized = []
        for index, item in enumerate(value):
            if isinstance(item, dict) and isinstance(item.get('reading'), dict):
                role = meter_pair_role(item.get('role'), f'{name}[{index}].role', f'meter-{index + 1}')
                sample = metric_sample(item['reading'], f'{name}[{index}].reading')
            elif isinstance(item, dict) and all(field in item for field in ('major', 'unit', 'value', 'time')):
                default_role = ('old', 'new')[index] if len(value) == 2 else f'meter-{index + 1}'
                role = meter_pair_role(item.get('role'), f'{name}[{index}].role', default_role)
                sample = metric_sample({field: item[field] for field in ('major', 'unit', 'value', 'time')},
                                        f'{name}[{index}]')
            else:
                raise ContractError('invalid_meter_pair', f'{name}[{index}]')
            normalized.append({'role': role, 'sample': sample})
        return {'meters': normalized}
    if isinstance(value, dict):
        role_aliases = (
            ('old', ('old', 'old_meter', 'old_reading', 'legacy', 'before', 'outgoing')),
            ('new', ('new', 'new_meter', 'new_reading', 'native', 'after', 'incoming')),
        )
        normalized = []
        for role, aliases in role_aliases:
            for alias in aliases:
                if alias in value:
                    normalized.append({'role': role, 'sample': metric_sample(value[alias], f'{name}.{alias}')})
                    break
        if normalized:
            return {'meters': normalized}
    raise ContractError('invalid_meter_pair', name)

ROW_FIELDS = {
    'source_trace': lambda value, name: validate_supplier_trace(value, name),
    'search_hint': string_tags,
    'location_code': key,
    'display_note': key,
    'queue_depth': lambda value, name: integer(value, name, 0, 86_400),
    'available_units': lambda value, name: integer(value, name, 0, 86_400),
    'received_at': instant,
    'source_marker': key,
    'secondary_aliases': string_tags,
    'reading': metric_sample,
    'meter_pair': meter_pair_sample,
    'meter_swap': meter_pair_sample,
    'dual_readings': meter_pair_sample,
    'old_new_meters': meter_pair_sample,
    'meter_readings': meter_pair_sample,
    'dual_meters': meter_pair_sample,
    'replacement_meters': meter_pair_sample,
    'meter_replacement': meter_pair_sample,
    'swap_readings': meter_pair_sample,
    'replacement_readings': meter_pair_sample,
    'pair_readings': meter_pair_sample,
    'paired_meters': meter_pair_sample,
    'twin_readings': meter_pair_sample,
    'swap_meters': meter_pair_sample,
    'meters': meter_pair_sample,
    'readings': meter_pair_sample,
    'old_reading': metric_sample,
    'new_reading': metric_sample,
    'safe_flow': lambda value, name: number(value, name, 0, 1_000_000),
    'fault_signal': lambda value, name: number(value, name, 0, 1),
    'access_after': instant,
    'access_before': instant,
    'branch_depth': lambda value, name: number(value, name, 0, 1_000_000),
    'schedule_minutes': lambda value, name: number(value, name, 0, 1_000_000),
    'inlet_level': lambda value, name: number(value, name, 0, 1_000_000),
    'sample_jitter': lambda value, name: number(value, name, 0, 1_000_000),
    'reading_density': lambda value, name: number(value, name, 0, 1_000_000),
    'pressure_unit_grade': lambda value, name: number(value, name, 0, 1_000_000),
    'saturation_limit': lambda value, name: number(value, name, 0, 1_000_000),
    'backpressure': lambda value, name: number(value, name, 0, 1_000_000),
    'trial_load': lambda value, name: number(value, name, 0, 1_000_000),
    'sample_discard': lambda value, name: number(value, name, 0, 1_000_000),
    'bypass_capacity': lambda value, name: number(value, name, 0, 1_000_000),
    'incident_rate': lambda value, name: number(value, name, 0, 1_000_000),
    'joint_margin': lambda value, name: number(value, name, 0, 1_000_000),
    'tested_valves': lambda value, name: number(value, name, 0, 1_000_000),
    'water_loss': lambda value, name: number(value, name, 0, 1_000_000),
    'route_closed': lambda value, name: number(value, name, 0, 1_000_000),
    'moisture_tolerance': lambda value, name: number(value, name, 0, 1_000_000),
    'stop_priority': lambda value, name: number(value, name, 0, 1_000_000),
    'pass_length': lambda value, name: number(value, name, 0, 1_000_000),
}


def supplier_value(value, label):
    if not isinstance(value,dict) or value.keys() != {'quantity','unit'}:
        raise ContractError('invalid_supplier_observation', label)
    quantity = number(value['quantity'], label, 0, 1_000_000)
    unit = text(value['unit'], label, 24)
    return quantity, unit


def decode_branch_depth(panel):
    branch_depth_series = panel.get('CND:branch-depth')
    if branch_depth_series is None:
        return ()
    reported_branch_depth, declared_unit = supplier_value(branch_depth_series, 'CND:branch-depth')
    if declared_unit == 'm':
        converted = reported_branch_depth
    elif declared_unit == 'cm':
        converted = round(reported_branch_depth * 0.01, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:branch-depth')
    indexed_branch_depth = amount(converted, 'branch_depth', 0, 25000, 3)
    return ('branch_depth', indexed_branch_depth, 'm')



def decode_schedule_minutes(panel):
    schedule_minutes_series = panel.get('CND:schedule-minutes')
    if schedule_minutes_series is None:
        return ()
    reported_schedule_minutes, declared_unit = supplier_value(schedule_minutes_series, 'CND:schedule-minutes')
    if declared_unit == 'min':
        converted = reported_schedule_minutes
    elif declared_unit == 's':
        converted = round(reported_schedule_minutes * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:schedule-minutes')
    indexed_schedule_minutes = amount(converted, 'schedule_minutes', 0, 10000, 2)
    return ('schedule_minutes', indexed_schedule_minutes, 'min')



def decode_inlet_level(panel):
    inlet_level_series = panel.get('CND:inlet-level')
    if inlet_level_series is None:
        return ()
    reported_inlet_level, declared_unit = supplier_value(inlet_level_series, 'CND:inlet-level')
    if declared_unit == 'm':
        converted = reported_inlet_level
    elif declared_unit == 'cm':
        converted = round(reported_inlet_level * 0.01, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:inlet-level')
    indexed_inlet_level = amount(converted, 'inlet_level', 0, 25000, 3)
    return ('inlet_level', indexed_inlet_level, 'm')



def decode_sample_jitter(panel):
    sample_jitter_series = panel.get('CND:sample-jitter')
    if sample_jitter_series is None:
        return ()
    reported_sample_jitter, declared_unit = supplier_value(sample_jitter_series, 'CND:sample-jitter')
    if declared_unit == 's':
        converted = reported_sample_jitter
    elif declared_unit == 'ms':
        converted = round(reported_sample_jitter * 0.001, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:sample-jitter')
    indexed_sample_jitter = amount(converted, 'sample_jitter', 0, 100000, 3)
    return ('sample_jitter', indexed_sample_jitter, 's')



def decode_reading_density(panel):
    reading_density_series = panel.get('CND:reading-density')
    if reading_density_series is None:
        return ()
    reported_reading_density, declared_unit = supplier_value(reading_density_series, 'CND:reading-density')
    if declared_unit == 'count':
        converted = reported_reading_density
    elif declared_unit == 'count':
        converted = round(reported_reading_density * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:reading-density')
    indexed_reading_density = amount(converted, 'reading_density', 0, 10000, 0)
    return ('reading_density', indexed_reading_density, 'count')



def decode_pressure_unit_grade(panel):
    pressure_unit_grade_series = panel.get('CND:pressure-unit-grade')
    if pressure_unit_grade_series is None:
        return ()
    reported_pressure_unit_grade, declared_unit = supplier_value(pressure_unit_grade_series, 'CND:pressure-unit-grade')
    if declared_unit == 'grade':
        converted = reported_pressure_unit_grade
    elif declared_unit == 'grade':
        converted = round(reported_pressure_unit_grade * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:pressure-unit-grade')
    indexed_pressure_unit_grade = amount(converted, 'pressure_unit_grade', 0, 10, 0)
    return ('pressure_unit_grade', indexed_pressure_unit_grade, 'grade')



def decode_saturation_limit(panel):
    saturation_limit_series = panel.get('CND:saturation-limit')
    if saturation_limit_series is None:
        return ()
    reported_saturation_limit, declared_unit = supplier_value(saturation_limit_series, 'CND:saturation-limit')
    if declared_unit == 'percent':
        converted = reported_saturation_limit
    elif declared_unit == 'fraction':
        converted = round(reported_saturation_limit * 100, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:saturation-limit')
    indexed_saturation_limit = amount(converted, 'saturation_limit', 0, 100, 3)
    return ('saturation_limit', indexed_saturation_limit, 'percent')



def decode_backpressure(panel):
    backpressure_series = panel.get('CND:backpressure')
    if backpressure_series is None:
        return ()
    reported_backpressure, declared_unit = supplier_value(backpressure_series, 'CND:backpressure')
    if declared_unit == 'kPa':
        converted = reported_backpressure
    elif declared_unit == 'Pa':
        converted = round(reported_backpressure * 0.001, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:backpressure')
    indexed_backpressure = amount(converted, 'backpressure', 0, 2000, 3)
    return ('backpressure', indexed_backpressure, 'kPa')



def decode_trial_load(panel):
    trial_load_series = panel.get('CND:trial-load')
    if trial_load_series is None:
        return ()
    reported_trial_load, declared_unit = supplier_value(trial_load_series, 'CND:trial-load')
    if declared_unit == 'lph':
        converted = reported_trial_load
    elif declared_unit == 'l/min':
        converted = round(reported_trial_load * 60, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:trial-load')
    indexed_trial_load = amount(converted, 'trial_load', 0, 100000, 3)
    return ('trial_load', indexed_trial_load, 'lph')



def decode_sample_discard(panel):
    sample_discard_series = panel.get('CND:sample-discard')
    if sample_discard_series is None:
        return ()
    reported_sample_discard, declared_unit = supplier_value(sample_discard_series, 'CND:sample-discard')
    if declared_unit == 'count':
        converted = reported_sample_discard
    elif declared_unit == 'count':
        converted = round(reported_sample_discard * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:sample-discard')
    indexed_sample_discard = amount(converted, 'sample_discard', 0, 10000, 0)
    return ('sample_discard', indexed_sample_discard, 'count')



def decode_bypass_capacity(panel):
    bypass_capacity_series = panel.get('CND:bypass-capacity')
    if bypass_capacity_series is None:
        return ()
    reported_bypass_capacity, declared_unit = supplier_value(bypass_capacity_series, 'CND:bypass-capacity')
    if declared_unit == 'lph':
        converted = reported_bypass_capacity
    elif declared_unit == 'l/min':
        converted = round(reported_bypass_capacity * 60, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:bypass-capacity')
    indexed_bypass_capacity = amount(converted, 'bypass_capacity', 0, 100000, 3)
    return ('bypass_capacity', indexed_bypass_capacity, 'lph')



def decode_incident_rate(panel):
    incident_rate_series = panel.get('CND:incident-rate')
    if incident_rate_series is None:
        return ()
    reported_incident_rate, declared_unit = supplier_value(incident_rate_series, 'CND:incident-rate')
    if declared_unit == 'percent':
        converted = reported_incident_rate
    elif declared_unit == 'fraction':
        converted = round(reported_incident_rate * 100, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:incident-rate')
    indexed_incident_rate = amount(converted, 'incident_rate', 0, 100, 3)
    return ('incident_rate', indexed_incident_rate, 'percent')



def decode_joint_margin(panel):
    joint_margin_series = panel.get('CND:joint-margin')
    if joint_margin_series is None:
        return ()
    reported_joint_margin, declared_unit = supplier_value(joint_margin_series, 'CND:joint-margin')
    if declared_unit == 'grade':
        converted = reported_joint_margin
    elif declared_unit == 'grade':
        converted = round(reported_joint_margin * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:joint-margin')
    indexed_joint_margin = amount(converted, 'joint_margin', 0, 10, 0)
    return ('joint_margin', indexed_joint_margin, 'grade')



def decode_tested_valves(panel):
    tested_valves_series = panel.get('CND:tested-valves')
    if tested_valves_series is None:
        return ()
    reported_tested_valves, declared_unit = supplier_value(tested_valves_series, 'CND:tested-valves')
    if declared_unit == 'count':
        converted = reported_tested_valves
    elif declared_unit == 'count':
        converted = round(reported_tested_valves * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:tested-valves')
    indexed_tested_valves = amount(converted, 'tested_valves', 0, 10000, 0)
    return ('tested_valves', indexed_tested_valves, 'count')



def decode_water_loss(panel):
    water_loss_series = panel.get('CND:water-loss')
    if water_loss_series is None:
        return ()
    reported_water_loss, declared_unit = supplier_value(water_loss_series, 'CND:water-loss')
    if declared_unit == 'lph':
        converted = reported_water_loss
    elif declared_unit == 'l/min':
        converted = round(reported_water_loss * 60, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:water-loss')
    indexed_water_loss = amount(converted, 'water_loss', 0, 100000, 3)
    return ('water_loss', indexed_water_loss, 'lph')



def decode_route_closed(panel):
    route_closed_series = panel.get('CND:route-closed')
    if route_closed_series is None:
        return ()
    reported_route_closed, declared_unit = supplier_value(route_closed_series, 'CND:route-closed')
    if declared_unit == 'count':
        converted = reported_route_closed
    elif declared_unit == 'count':
        converted = round(reported_route_closed * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:route-closed')
    indexed_route_closed = amount(converted, 'route_closed', 0, 10000, 0)
    return ('route_closed', indexed_route_closed, 'count')



def decode_moisture_tolerance(panel):
    moisture_tolerance_series = panel.get('CND:moisture-tolerance')
    if moisture_tolerance_series is None:
        return ()
    reported_moisture_tolerance, declared_unit = supplier_value(moisture_tolerance_series, 'CND:moisture-tolerance')
    if declared_unit == 'percent':
        converted = reported_moisture_tolerance
    elif declared_unit == 'fraction':
        converted = round(reported_moisture_tolerance * 100, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:moisture-tolerance')
    indexed_moisture_tolerance = amount(converted, 'moisture_tolerance', 0, 100, 3)
    return ('moisture_tolerance', indexed_moisture_tolerance, 'percent')



def decode_stop_priority(panel):
    stop_priority_series = panel.get('CND:stop-priority')
    if stop_priority_series is None:
        return ()
    reported_stop_priority, declared_unit = supplier_value(stop_priority_series, 'CND:stop-priority')
    if declared_unit == 'grade':
        converted = reported_stop_priority
    elif declared_unit == 'grade':
        converted = round(reported_stop_priority * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:stop-priority')
    indexed_stop_priority = amount(converted, 'stop_priority', 0, 10, 0)
    return ('stop_priority', indexed_stop_priority, 'grade')



def decode_pass_length(panel):
    pass_length_series = panel.get('CND:pass-length')
    if pass_length_series is None:
        return ()
    reported_pass_length, declared_unit = supplier_value(pass_length_series, 'CND:pass-length')
    if declared_unit == 'm':
        converted = reported_pass_length
    elif declared_unit == 'cm':
        converted = round(reported_pass_length * 0.01, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'CND:pass-length')
    indexed_pass_length = amount(converted, 'pass_length', 0, 25000, 3)
    return ('pass_length', indexed_pass_length, 'm')


WORKSHEET_NAME = 'sensor_worksheet'


def append_supplier_record(row):
    shipment = row.get(WORKSHEET_NAME)
    if shipment is None:
        return row
    if not isinstance(shipment,dict) or shipment.keys() != {'meter_day','signed_at','observations'}:
        raise ContractError('invalid_supplier_document', WORKSHEET_NAME)
    signer = key(shipment['meter_day'], 'meter_day')
    signed = instant(shipment['signed_at'], 'signed_at')
    panel = shipment['observations']
    if isinstance(panel,dict) is False or not panel:
        raise ContractError('empty_supplier_observations', WORKSHEET_NAME)
    previous_stamp = row.get('received_at', signed)
    if instant(previous_stamp, 'received_at') < signed:
        raise ContractError('future_supplier_document', signer)
    raw = {key: value for key, value in row.items() if key!=WORKSHEET_NAME}
    converters = (
        ('CND:branch-depth', decode_branch_depth),
        ('CND:schedule-minutes', decode_schedule_minutes),
        ('CND:inlet-level', decode_inlet_level),
        ('CND:sample-jitter', decode_sample_jitter),
        ('CND:reading-density', decode_reading_density),
        ('CND:pressure-unit-grade', decode_pressure_unit_grade),
        ('CND:saturation-limit', decode_saturation_limit),
        ('CND:backpressure', decode_backpressure),
        ('CND:trial-load', decode_trial_load),
        ('CND:sample-discard', decode_sample_discard),
        ('CND:bypass-capacity', decode_bypass_capacity),
        ('CND:incident-rate', decode_incident_rate),
        ('CND:joint-margin', decode_joint_margin),
        ('CND:tested-valves', decode_tested_valves),
        ('CND:water-loss', decode_water_loss),
        ('CND:route-closed', decode_route_closed),
        ('CND:moisture-tolerance', decode_moisture_tolerance),
        ('CND:stop-priority', decode_stop_priority),
        ('CND:pass-length', decode_pass_length),
    )
    roster = {name for name,_ in converters}
    invalid = panel.keys() - roster
    if invalid:
        raise ContractError('unknown_supplier_metric', min(invalid))
    worksheet = {'batch':signer,'signed_at':signed,'unit_map':{},'kind':'walk_guide'}
    for header, decoder in converters:
        verified = decoder(panel)
        if not verified:
            continue
        measurement, net_value, unit = verified
        if measurement in raw and raw[measurement] != net_value:
            raise ContractError('supplier_value_disagrees', header)
        raw[measurement] = net_value
        worksheet['unit_map'][measurement] = unit
    raw['source_trace'] = worksheet
    raw['received_at'] = previous_stamp
    return raw


def validate_supplier_trace(published, name):
    if not isinstance(published,dict) or published.keys() != {'batch','signed_at','unit_map','kind'}:
        raise ContractError('invalid_supplier_trace',name)
    if published['kind'] != 'walk_guide':
        raise ContractError('unexpected_supplier_source',name)
    units = published['unit_map']
    unit_reference = {'branch_depth': 'm', 'schedule_minutes': 'min', 'inlet_level': 'm', 'sample_jitter': 's', 'reading_density': 'count', 'pressure_unit_grade': 'grade', 'saturation_limit': 'percent', 'backpressure': 'kPa', 'trial_load': 'lph', 'sample_discard': 'count', 'bypass_capacity': 'lph', 'incident_rate': 'percent', 'joint_margin': 'grade', 'tested_valves': 'count', 'water_loss': 'lph', 'route_closed': 'count', 'moisture_tolerance': 'percent', 'stop_priority': 'grade', 'pass_length': 'm'}
    if not isinstance(units,dict) or not units or any(unit_reference.get(field) != unit for field,unit in units.items()):
        raise ContractError('unmapped_supplier_trace',name)
    return {'batch':key(published['batch']), 'signed_at':instant(published['signed_at'],name),
             'unit_map':units, 'kind':'walk_guide'}

REQUIRED = frozenset(())


def verify(row, existing):
    for starts, stops in (('access_after', 'access_before'),):
        begin, end = row.telemetry_facts.get(starts), row.telemetry_facts.get(stops)
        if (begin is None) != (end is None) or (begin is not None and begin >= end):
            raise ContractError('invalid_listing_window', row.ref)
    if not row.token_weights():
        raise ContractError('empty_search_index', row.ref)
    earlier = existing.get(row.ref)
    observed = row.telemetry_facts.get('received_at')
    if earlier and observed is not None and earlier.get('received_at', 0) > observed:
        raise ContractError('late_listing_update', row.ref)
