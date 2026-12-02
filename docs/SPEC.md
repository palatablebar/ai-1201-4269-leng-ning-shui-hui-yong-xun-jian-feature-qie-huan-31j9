# 冷凝水回用巡检特征切换接口与数据契约

遥测字段版本 → 同窗口特征选择 → 回用支路优先级 → 巡检点证据。同一查询固定读一个 SQLite 版本。配置表不变时，发布复用之前的模块版本；倒排只复制原有效切片并替换受影响的键。

## 业务请求

- `POST /api/order-walk` 接受 `query`、`scope`、`limit`、`facts` 及可选 `thread`。`query` 最长 480 个字符，结果量上限 20。样本业务字段为 `planned_liters_h`, `branch_area`, `walk_at`, `priority_tilt`, `minimum_depth`, `max_jitter`, `min_trial_load`。
- `POST /api/releases` 接受 `command`、`expected`、`reason`、按模块传递的 `operations`、`withdrawals` 或独立 `restore`。每项变更全量替换同键记录，`{"ref":"物料标识","delete":true}` 删除原记录。相同命令重试返回原回执；以同一标识提交不同内容返回 409。
- `GET /api/status` 返回已提交的版本号、当前模块摘要和最近 15 次发布。每条查询也记录版本、请求者和结果数量。有效期及窗口为 `[starts, ends)`，时间字段按 UTC 秒处理，样本用独立重放时钟。
- 结果信用度与候选筛选属于业务规则。主要文本通道以标题、别名和原文的命中权重结合当前可见集合的逆文档频率打分；另一条按业务字段独立召回。秩融合对每路第 r 位累加 `权重 / (常数 + r)`，同分按记录号。窗口、权限、禁用和版本条件仍能淘汰命中项。

## 发布表字段

| 模块表 | 职责 | 字段 |
|---|---|---|
| `return_pipe_terms` | 组合词条按业务域和有效期解析，再沿别名展开。 | `form`, `expansions`, `scope`, `priority` |
| `branch_inventory` | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `label`, `group`, `field`, `keywords`, `location_code`, `quality`, `reading`, `meter_pair`, `meter_swap`, `meter_readings`, `old_reading`, `new_reading`, `safe_flow`, `fault_signal`, `access_after`, `access_before`, `branch_depth`, `schedule_minutes`, `inlet_level`, `sample_jitter`, `reading_density`, `pressure_unit_grade`, `saturation_limit`, `backpressure`, `trial_load`, `sample_discard`, `bypass_capacity`, `incident_rate`, `joint_margin`, `tested_valves`, `water_loss`, `route_closed`, `moisture_tolerance`, `stop_priority`, `pass_length` |
| `telemetry_codec` | 兼容每小时升与每分钟立方分米的遥测旧字段，并对账换表支路的新旧双表 | `canonical`, `legacy`, `factor`, `max_age`, `fallback`, `maximum`, `rounding_tolerance` |
| `reading_freshness` | 过滤不满足现场流量复测阈值的支路 | `low`, `high`, `margin` |
| `water_priority` | 将近期开关波动和回收流量转成巡检紧迫度 | `field`, `neutral`, `temperature`, `ceiling` |
| `access_windows` | 按人员进出许可窗口过滤巡检点 | `start_field`, `end_field`, `span`, `cutoff` |
| `walksheet_export` | 按交付门槛生成业务动作，附参考数据和诊断。 | `group_cap`, `min_score` |

## 换表双表排单

换表中的冷凝水支路在同一条 `branch_inventory` 记录上携带新旧两块表的读数，沿既有 `POST /api/order-walk` 入口排单，不新增发布阶段。双表证据可选形态：

- `meter_swap`：`{"old": <读数>, "new": <读数>}`；
- `meter_pair` / `meter_readings`：两项读数的列表，每项为 `{major, unit, value, time}`，或 `{"role":"old|new", "reading": <读数>}` 包装；两项裸读数按新旧顺序归一；
- 顶层 `old_reading` 与 `new_reading` 两个单读数字段。

读数形状与单表 `reading` 相同（`major`、`unit`、`value`、`time`），发布时统一归一化并随版本往返；无法解析的双表载荷按该行登记原因码（`invalid_meter_pair` / `unknown_feature_shape`），不影响同批其他有效变更。

对账时钟为 `min(query.at, facts.observed_at)`，与单表遥测同一截止口径。每块表先经 `telemetry_codec` 的有效性规则（未来、过期、单位映射、封顶）折算到规范单位 `liters_h`：

1. 没有任何有效表计：走与单表相同的保守兜底（`fallback`）并登记 `fallback_telemetry_<status>`；
2. 仅一块有效：按该表读数排位，trace 标记 `meter_agreement=one_valid`；
3. 两块都有效且折算差值不超过 `rounding_tolerance`（默认 1.0 l/h，可在 `telemetry_codec` 策略行配置）：判定为舍入误差，取规范原生编码（`major` 与 `canonical` 一致）的代表读数，后续 `recovered_flow`、`walk_priority`、`flow_sensor_agreement` 等投票与同读数单表支路逐位一致，trace 标记 `rounding_agree`；
4. 差值超过容差：判定实质分歧（`divergent`），排位流量取两表折算值的保守低值，避免虚高误报借高值抬高紧迫度挤掉可靠急点；两块读数、差值与排位值保留在 `feature_view.meter_reports` / `meter_disagreement` 中。

分歧支路不因分歧被淘汰：仍受既有窗口、业务阈值、分组容量与 `limit` 约束，正常入单。随单指引 `walk_instructions` 在双表支路额外给出 `meter_agreement`、`meter_recheck_required`、`meter_readings`、`reading_gap_lph` 与中文 `guidance`，分歧时 `recheck_meter=true`，要求班组到场用校准仪表复测并回填；应答 `context.meter_swap_guidance` 汇总 `recheck_required`、`rounding_agreed`、`partial_or_unavailable` 三组。观测截止之后的遥测对该次查询不可见，任何未来高值都不能改变排位。

## 异常与恢复

单行时间区间倒置、重复业务键、已删除记录重复删或同一作用域内规则重叠时，发布回执登记原因码，保留同批其他有效变更。
通过 `restore` 指向已提交版本，系统提交一个新的发布号。撤回登记及当前的权限或禁用表继续生效，可由发布者单独调整。
查询降级统一由相同业务路径输出。无匹配时 `result` 为空，`context.decision` 返回带 `no_action` 的结论。
