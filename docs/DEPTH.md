# 规则和回归索引

## 功能模块

| 模块 | 使用者动作 | 入口 | 核心文件 | 回归测试 |
|---|---|---|---|---|
| M1 return_pipe_terms | 组合词条按业务域和有效期解析，再沿别名展开。 | `return_pipe_terms.service` | `src/condensateops/return_pipe_terms/rewrite.py` `src/condensateops/return_pipe_terms/contracts.py` | `tests/test_return_pipe_terms.py` |
| M2 branch_inventory | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `branch_inventory.service` | `src/condensateops/branch_inventory/retrieval.py` `src/condensateops/branch_inventory/contracts.py` | `tests/test_branch_inventory.py` |
| M3 telemetry_codec | 兼容每小时升与每分钟立方分米的遥测旧字段 | `telemetry_codec.service` | `src/condensateops/telemetry_codec/decisions.py` `src/condensateops/telemetry_codec/contracts.py` | `tests/test_telemetry_codec.py` |
| M4 reading_freshness | 过滤不满足现场流量复测阈值的支路 | `reading_freshness.service` | `src/condensateops/reading_freshness/decisions.py` `src/condensateops/reading_freshness/contracts.py` | `tests/test_reading_freshness.py` |
| M5 water_priority | 将近期开关波动和回收流量转成巡检紧迫度 | `water_priority.service` | `src/condensateops/water_priority/decisions.py` `src/condensateops/water_priority/contracts.py` | `tests/test_water_priority.py` |
| M6 access_windows | 按人员进出许可窗口过滤巡检点 | `access_windows.service` | `src/condensateops/access_windows/decisions.py` `src/condensateops/access_windows/contracts.py` | `tests/test_access_windows.py` |
| M7 walksheet_export | 按交付门槛生成业务动作，附参考数据和诊断。 | `walksheet_export.service` | `src/condensateops/walksheet_export/publication.py` `src/condensateops/walksheet_export/contracts.py` | `tests/test_walksheet_export.py` |

## 边界回归

| 编号 | 业务边界 | 处理位置 | 测试 |
|---|---|---|---|
| TRAP-54 | 更新词条后下一次检索使用新展开。 | `src/condensateops/return_pipe_terms/rewrite.py` | `tests/test_return_pipe_terms.py::TestBusinessRules::test_replacement_drops_previous_expansion` |
| TRAP-50 | 两个召回通道用名次合并，重复候选未重复占位。 | `src/condensateops/branch_inventory/retrieval.py` | `tests/test_branch_inventory.py::TestBusinessRules::test_reciprocal_ranking` |
| TRAP-42 | 未来版本及撤回记录被排除。 | `src/condensateops/branch_inventory/retrieval.py` | `tests/test_branch_inventory.py::TestBusinessRules::test_visibility_clock` |
| TRAP-43 | 没有可交付候选时给出空动作和原因。 | `src/condensateops/walksheet_export/publication.py` | `tests/test_walksheet_export.py::TestBusinessRules::test_empty_decision` |
| TRAP-53 | 同条业务记录重放时其他写请求不会改写结果；重排在预期版本中确定。 | `src/condensateops/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_request_does_not_inherit_previous_candidates` |
| TRAP-26 | 两个调用方不能用同一旧版本各自推进发布。 | `src/condensateops/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_stale_revision_does_not_publish` |
| TRAP-14 | 同一批内重复业务键被一并隔离。 | `src/condensateops/return_pipe_terms/service.py` | `tests/test_return_pipe_terms.py::TestBusinessRules::test_reject_duplicate_references` |
| TRAP-44 | 未知主版本回落并输出来源，不用未映射的高置信字段。 | `src/condensateops/telemetry_codec/decisions.py` | `tests/test_telemetry_codec.py::TestBusinessRules::test_unmapped_reading_has_fallback` |
| TRAP-36 | 封顶等于下限时计算有效余量，禁止除零。 | `src/condensateops/reading_freshness/decisions.py` | `tests/test_reading_freshness.py::TestBusinessRules::test_degenerate_capacity_range` |
| TRAP-31 | 极端 logit 转换为有限的概率。 | `src/condensateops/water_priority/decisions.py` | `tests/test_water_priority.py::TestBusinessRules::test_extreme_logit` |
| TRAP-23 | 档期结束端点不能排入新任务。 | `src/condensateops/access_windows/decisions.py` | `tests/test_access_windows.py::TestBusinessRules::test_exclusive_end` |

## 换表双表排单回归

入口不变：`CondensateDesk.lookup`（CLI `order-walk` 与 `POST /api/order-walk`）。双表对账核心在 `src/condensateops/telemetry_codec/reconcile.py`，接入点在 `telemetry_codec/decisions.py::evaluate_telemetry`，随单指引在 `walksheet_export/publication.py::meter_guidance` / `validate_proof`，台账字段契约在 `branch_inventory/contracts.py::meter_pair_sample`。样本见 `sample_data/condensate_meter_register.json` 的 `swap-*` / `urgent-reliable` 行与 `sample_data/swap_request.json`。

| 业务边界 | 处理位置 | 回归测试 |
|---|---|---|
| 舍入一致的新旧表，紧迫度与同读数单表逐位相同（score、calibrated_priority）。 | `telemetry_codec/reconcile.py::_representative` | `tests/test_meter_swap.py::TestUrgencyParityAndRanking::test_rounding_pair_has_identical_urgency_to_single_meter` |
| 两表实质分歧时排位取保守低值，虚高误报不得挤掉可靠急点；真异常支路仍入单。 | `telemetry_codec/reconcile.py::reconcile_meters` | `tests/test_meter_swap.py::TestUrgencyParityAndRanking::test_false_high_swap_does_not_crowd_reliable_urgent_point` |
| 分歧支路入单并附带到场复测指引（双值、差值、中文指引、`recheck_meter`）。 | `walksheet_export/publication.py::meter_guidance` | `tests/test_meter_swap.py::TestUrgencyParityAndRanking::test_divergent_branch_enters_sheet_with_recheck_guidance` |
| 观测截止后的未来遥测标记 `future` 并被排除，排位与仅保留有效低值的单表一致。 | `telemetry_codec/reconcile.py::resolve_observation` | `tests/test_meter_swap.py::TestReconciliationCore::test_future_report_after_cutoff_is_invisible`、`TestUrgencyParityAndRanking::test_future_high_does_not_change_rank_vs_low_single` |
| 双表载荷经既有发布入口归一化、往返、进倒排；畸形载荷登记原因码。 | `branch_inventory/contracts.py::meter_pair_sample` | `tests/test_meter_swap.py::TestInventoryContractRoundTrip` |
| 端到端：`seed` 后用 `sample_data/swap_request.json` 排单，顺序、指引与上下文汇总成立且重复查询确定。 | `desk.py` 全链路 | `tests/test_meter_swap.py::TestDeskOrderWalkEntry` |
