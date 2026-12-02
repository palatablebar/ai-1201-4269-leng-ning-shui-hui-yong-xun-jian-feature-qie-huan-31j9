"""换表支路的新旧双表读数对账。

巡检排位只消费一条折算到规范单位（liters_h）的有效流量：

* 只有一块表有效时，按单表路径排位；
* 两块表同刻折算后只差舍入误差时，取规范编码的代表读数，后续紧迫度与单表完全一致；
* 两块表都有效但分歧超过舍入容差时，排位采用保守低值，避免虚高误报挤掉可靠急点；
  分歧证据原样保留，随单指引要求班组到场复测；
* 观测截止（查询时钟）之后的遥测一律视为未观测，不参与对账，因而不可能改变排位。

本模块只做纯计算，不写 ``WalkReview``，便于直接回归。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..schema import ContractError, integer, key, number, text

#: 折算到规范单位 liters_h 后，视为“只差舍入误差”的绝对容差（升/小时）。
#:  legacy 表以 dm3/min 两位小数上报时，量化误差折合 <= 0.3 l/h；
#:  规范表整数上报另有 <= 0.5 l/h 的舍入，1.0 覆盖两类表计的舍入带。
DEFAULT_ROUNDING_TOLERANCE_LPH = 1.0

NATIVE = 'native'
LEGACY = 'legacy'
USABLE_SOURCES = (NATIVE, LEGACY)

MODE_SINGLE = 'single'
MODE_ONE_VALID = 'one_valid'
MODE_ROUNDING_AGREE = 'rounding_agree'
MODE_DIVERGENT = 'divergent'
MODE_UNAVAILABLE = 'unavailable'

#: 台账记录里可以承载双表证据的字段名，按优先级取用。
DUAL_FIELDS = ('meter_pair', 'meter_swap', 'dual_readings', 'old_new_meters',
                'meter_readings', 'dual_meters', 'replacement_meters', 'meter_replacement',
                'swap_readings', 'replacement_readings', 'pair_readings', 'paired_meters',
                'twin_readings', 'swap_meters', 'meters', 'readings')
OLD_KEYS = ('old', 'old_meter', 'old_reading', 'legacy', 'before', 'outgoing')
NEW_KEYS = ('new', 'new_meter', 'new_reading', 'native', 'after', 'incoming')
ROLE_PRIORITY = {'new': 0, 'new_meter': 0, 'new_reading': 0, 'native': 0, 'incoming': 0,
                 'primary': 1, 'old': 2, 'old_meter': 2, 'old_reading': 2, 'legacy': 2,
                 'outgoing': 2, 'secondary': 3}


@dataclass(frozen=True, slots=True)
class MeterObservation:
    role: str
    time: int
    value: float | None
    source: str
    usable: bool


@dataclass(frozen=True, slots=True)
class Reconciliation:
    mode: str
    value: float | None
    source: str
    failure_status: str | None
    tolerance: float
    observations: tuple[MeterObservation, ...]
    representative: str | None
    low: float | None
    high: float | None
    gap: float | None

    def trace(self, rule: str, version: int) -> dict:
        """生成并入 ``feature_view`` 的证据 trace；基础键与单表路径保持同名同形。"""
        trace = {
            'value': round(self.value, 8) if self.value is not None else None,
            'source': self.source,
            'rule': rule,
            'version': version,
            'meter_agreement': self.mode,
            'rounding_tolerance': round(self.tolerance, 6),
            'meter_reports': [
                {'role': item.role, 'time': item.time, 'source': item.source,
                 'value': round(item.value, 8) if item.value is not None else None,
                 'usable': item.usable}
                for item in self.observations
            ],
        }
        if self.mode == MODE_DIVERGENT:
            trace['meter_disagreement'] = {
                'low_lph': round(self.low, 8),
                'high_lph': round(self.high, 8),
                'gap_lph': round(self.gap, 8),
                'tolerance_lph': round(self.tolerance, 6),
                'ranking_value_lph': round(self.value, 8),
            }
        return trace


def _sample(item, name):
    """把一个表计读数规范化为 ``{major, unit, value, time}``。"""
    if not isinstance(item, dict) or any(field not in item for field in ('major', 'unit', 'value', 'time')):
        raise ContractError('unknown_feature_shape', name)
    return {
        'major': integer(item['major'], name + '.major', 1, 32),
        'unit': key(item['unit'], name + '.unit'),
        'value': number(item['value'], name + '.value', 0, 1_000_000),
        'time': integer(item['time'], name + '.time', 0, 32_503_680_000),
    }


def _role(value, name, default):
    """角色只用于证据标注与代表选择，允许中文等短标签；非法时回退默认角色。"""
    if isinstance(value, str) and value.strip():
        return text(value, name, 24)
    return default


def _reports_from_dict(payload, name):
    # 规范归一化形态：{'meters': [{'role': 'old', 'sample': {...}}, ...]}
    if set(payload) == {'meters'} and isinstance(payload['meters'], (list, tuple)):
        reports = []
        for index, entry in enumerate(payload['meters']):
            if not isinstance(entry, dict) or 'sample' not in entry:
                raise ContractError('invalid_meter_pair', f'{name}.meters[{index}]')
            role = _role(entry.get('role'), f'{name}.role', f'meter-{index + 1}')
            reports.append((role, _sample(entry['sample'], f'{name}.meters[{index}].sample')))
        return tuple(reports)
    reports = []
    for aliases, default_role in ((OLD_KEYS, 'old'), (NEW_KEYS, 'new')):
        for alias in aliases:
            if alias in payload:
                reports.append((default_role, _sample(payload[alias], f'{name}.{alias}')))
                break
    if reports:
        return tuple(reports)
    raise ContractError('invalid_meter_pair', name)


def coerce_reports(payload, name='meter_pair'):
    """把台账/帧里的双表载荷统一成 ``((role, sample), ...)``。

    接受：裸读数列表（两项时按新旧顺序）、带 role 的包装列表、
    ``{old: 读数, new: 读数}`` 等键名形态，以及契约层归一化后的 ``{'meters': [...]}``。
    """
    if isinstance(payload, (list, tuple)):
        if not 1 <= len(payload) <= 4:
            raise ContractError('invalid_meter_pair', name)
        reports = []
        for index, item in enumerate(payload):
            if isinstance(item, dict) and isinstance(item.get('reading'), dict):
                role = _role(item.get('role'), f'{name}[{index}].role', f'meter-{index + 1}')
                sample = _sample(item['reading'], f'{name}[{index}].reading')
            elif isinstance(item, dict) and all(field in item for field in ('major', 'unit', 'value', 'time')):
                default_role = ('old', 'new')[index] if len(payload) == 2 else f'meter-{index + 1}'
                role = _role(item.get('role'), f'{name}[{index}].role', default_role)
                sample = _sample({field: item[field] for field in ('major', 'unit', 'value', 'time')},
                                 f'{name}[{index}]')
            else:
                raise ContractError('invalid_meter_pair', f'{name}[{index}]')
            reports.append((role, sample))
        return tuple(reports)
    if isinstance(payload, dict):
        return _reports_from_dict(payload, name)
    raise ContractError('invalid_meter_pair', name)


def reports_from_facts(telemetry_facts):
    """从候选的 telemetry_facts 中找出双表证据；没有双表证据时返回 ``None``。

    只有单个 ``reading`` 的支路继续走 telemetry_codec 的原单表路径。
    """
    if not isinstance(telemetry_facts, dict):
        return None
    for field in DUAL_FIELDS:
        payload = telemetry_facts.get(field)
        if payload:
            return coerce_reports(payload, field)
    old = telemetry_facts.get('old_reading')
    new = telemetry_facts.get('new_reading')
    if old is not None or new is not None:
        reports = []
        if old is not None:
            reports.append(('old', _sample(old, 'old_reading')))
        if new is not None:
            reports.append(('new', _sample(new, 'new_reading')))
        return tuple(reports)
    return None


def resolve_observation(role, report, clock, policy):
    """与 ``telemetry_codec.decisions.select_reading`` 同一套有效性规则。"""
    max_age = policy['max_age']
    if report['time'] > clock:
        return MeterObservation(role, report['time'], None, 'future', False)
    if clock - report['time'] >= max_age:
        return MeterObservation(role, report['time'], None, 'expired', False)
    if report['major'] == policy.get('major', 2) and report['unit'] == policy['canonical']:
        value = float(report['value'])
        source = NATIVE
    elif report['major'] == 1 and report['unit'] == policy['legacy']:
        value = float(report['value']) * float(policy['factor'])
        source = LEGACY
    else:
        return MeterObservation(role, report['time'], None, 'unmapped', False)
    if value > policy['maximum']:
        return MeterObservation(role, report['time'], None, 'range', False)
    return MeterObservation(role, report['time'], value, source, True)


def _representative(usable):
    """舍入一致时选择代表读数：规范原生编码优先，其次新表角色、最新时间。"""
    native = [item for item in usable if item.source == NATIVE]
    pool = native or list(usable)
    return min(pool, key=lambda item: (ROLE_PRIORITY.get(item.role, 9), -item.time, item.role))


def reconcile_meters(reports, clock, policy, tolerance=None):
    """对账一组同支路表计，返回排序所用的唯一有效流量与分歧证据。"""
    observations = tuple(resolve_observation(role, sample, clock, policy) for role, sample in reports)
    usable = [item for item in observations if item.usable and item.value is not None]
    if tolerance is None:
        tolerance = float(policy.get('rounding_tolerance', DEFAULT_ROUNDING_TOLERANCE_LPH))
    tolerance = float(tolerance)

    if not usable:
        failure = next((item.source for item in observations if not item.usable), 'absent')
        return Reconciliation(MODE_UNAVAILABLE, None, failure, failure, tolerance,
                              observations, None, None, None, None)

    low_item = min(usable, key=lambda item: (item.value, ROLE_PRIORITY.get(item.role, 9), item.role))
    high_item = max(usable, key=lambda item: (item.value, -ROLE_PRIORITY.get(item.role, 9), item.role))
    low, high = low_item.value, high_item.value
    gap = high - low

    if len(usable) == 1:
        only = usable[0]
        return Reconciliation(MODE_ONE_VALID, only.value, only.source, None, tolerance,
                              observations, only.role, low, high, gap)

    if gap <= tolerance:
        representative = _representative(usable)
        return Reconciliation(MODE_ROUNDING_AGREE, representative.value, representative.source, None,
                              tolerance, observations, representative.role, low, high, gap)

    # 实质分歧：排位取保守低值。高值（可能是新装表的误报）不得抬高紧迫度，
    # 低值也不会单独决定业务动作——支路照常入单并附带到场复测指引。
    return Reconciliation(MODE_DIVERGENT, low_item.value, low_item.source, None, tolerance,
                          observations, low_item.role, low, high, gap)
