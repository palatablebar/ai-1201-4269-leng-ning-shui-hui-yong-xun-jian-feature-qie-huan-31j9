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
| `branch_inventory` | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `label`, `group`, `field`, `keywords`, `location_code`, `quality`, `reading`, `safe_flow`, `fault_signal`, `access_after`, `access_before`, `branch_depth`, `schedule_minutes`, `inlet_level`, `sample_jitter`, `reading_density`, `pressure_unit_grade`, `saturation_limit`, `backpressure`, `trial_load`, `sample_discard`, `bypass_capacity`, `incident_rate`, `joint_margin`, `tested_valves`, `water_loss`, `route_closed`, `moisture_tolerance`, `stop_priority`, `pass_length` |
| `telemetry_codec` | 兼容每小时升与每分钟立方分米的遥测旧字段 | `canonical`, `legacy`, `factor`, `max_age`, `fallback`, `maximum` |
| `reading_freshness` | 过滤不满足现场流量复测阈值的支路 | `low`, `high`, `margin` |
| `water_priority` | 将近期开关波动和回收流量转成巡检紧迫度 | `field`, `neutral`, `temperature`, `ceiling` |
| `access_windows` | 按人员进出许可窗口过滤巡检点 | `start_field`, `end_field`, `span`, `cutoff` |
| `walksheet_export` | 按交付门槛生成业务动作，附参考数据和诊断。 | `group_cap`, `min_score` |

## 异常与恢复

单行时间区间倒置、重复业务键、已删除记录重复删或同一作用域内规则重叠时，发布回执登记原因码，保留同批其他有效变更。
通过 `restore` 指向已提交版本，系统提交一个新的发布号。撤回登记及当前的权限或禁用表继续生效，可由发布者单独调整。
查询降级统一由相同业务路径输出。无匹配时 `result` 为空，`context.decision` 返回带 `no_action` 的结论。
