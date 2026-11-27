# 可复核的模型和处置边界

分类 AI/ML / 传统ML。

## 功能模块

| 模块 | 业务步骤 | 输出 | 核心实现 | 独立契约与边界测试 |
|---|---|---|---|---|
| M1 | 领用流水 | UsageTicket处理证据 | `src/clinicstock/usage_receipts/contracts.py` `src/clinicstock/usage_receipts/algorithm.py` `src/clinicstock/usage_receipts/service.py` `src/clinicstock/usage_receipts/movement_ledger.py` | `tests/test_usage_receipts.py` `tests/test_movement_ledger.py` |
| M2 | 可售修复 | DailyShelf处理证据 | `src/clinicstock/outage_today/contracts.py` `src/clinicstock/outage_today/algorithm.py` `src/clinicstock/outage_today/service.py` `src/clinicstock/outage_today/stockout_review.py` | `tests/test_outage_today.py` `tests/test_stockout_review.py` |
| M3 | 用量建模 | DemandDay处理证据 | `src/clinicstock/demand_smoothing/contracts.py` `src/clinicstock/demand_smoothing/algorithm.py` `src/clinicstock/demand_smoothing/service.py` | `tests/test_demand_smoothing.py` |
| M4 | 残差区间 | ValidationDemand处理证据 | `src/clinicstock/reorder_bands/contracts.py` `src/clinicstock/reorder_bands/algorithm.py` `src/clinicstock/reorder_bands/service.py` | `tests/test_reorder_bands.py` |
| M5 | 整箱分配 | PurchaseRequest处理证据 | `src/clinicstock/carton_budget/contracts.py` `src/clinicstock/carton_budget/algorithm.py` `src/clinicstock/carton_budget/service.py` `src/clinicstock/carton_budget/purchase_portfolio.py` | `tests/test_carton_budget.py` `tests/test_purchase_portfolio.py` |
| M6 | 消耗复盘 | ConsumptionClose处理证据 | `src/clinicstock/consumption_review/contracts.py` `src/clinicstock/consumption_review/algorithm.py` `src/clinicstock/consumption_review/service.py` `src/clinicstock/consumption_review/holdout_comparison.py` | `tests/test_consumption_review.py` `tests/test_holdout_comparison.py` |
| M7 | 送货验收 | DeliveryNote/GoodsReceipt处理证据 | `src/clinicstock/goods_receipt/contracts.py` `src/clinicstock/goods_receipt/algorithm.py` `src/clinicstock/goods_receipt/service.py` `src/clinicstock/goods_receipt/acceptance_ledger.py` | `tests/test_goods_receipt.py` `tests/test_goods_receipt_pipeline.py` |

## 边界登记

| 陷阱 | 业务输入 | 处理位置 | 验证锚点 |
|---|---|---|---|
| TRAP-14 | 同一凭证同修订的领用和退回冲突单独留证 | `src/clinicstock/usage_receipts/algorithm.py` | `tests/test_usage_receipts.py::test_returns_and_issues_cannot_share_a_revision` |
| TRAP-19 | 优先保障紧缺目录，输入反转后分配不变 | `src/clinicstock/carton_budget/algorithm.py` | `tests/test_carton_budget.py::test_critical_supply_receives_tie_break_even_if_later_identifier` |
| TRAP-26 | 晚到旧记账修订不会覆盖新流水 | `src/clinicstock/usage_receipts/algorithm.py` | `tests/test_usage_receipts.py::test_revision_supersedes_original_amount_without_order_dependence` |
| TRAP-33 | 验证窗口非整除尾段和中间断供不计入完整训练窗口 | `src/clinicstock/reorder_bands/algorithm.py` | `tests/test_reorder_bands.py::test_nonoverlap_validation_blocks_drop_incomplete_intervals` |
| TRAP-42 | 未来正常用量不能修复早期被截尾需求 | `src/clinicstock/outage_today/algorithm.py` | `tests/test_outage_today.py::test_later_day_never_corrects_earlier_censored_demand` |
| TRAP-43 | 没有已核完整窗口时覆盖率留空 | `src/clinicstock/reorder_bands/algorithm.py` | `tests/test_reorder_bands.py::test_group_without_enough_closed_windows_leaves_buffer_unknown` |
| TRAP-53 | 另一个诊室的预测批次不会改变原诊室预测 | `src/clinicstock/demand_smoothing/algorithm.py` | `tests/test_demand_smoothing.py::test_different_store_does_not_change_forecast` |
| TRAP-54 | 模型平滑系数变化时拟合标识改变 | `src/clinicstock/demand_smoothing/algorithm.py` | `tests/test_demand_smoothing.py::test_different_smoothing_parameter_invalidates_fingerprint` |
| TRAP-61 | 未到货不能当已定库存，只有验收合格件数转现货，欠交留在原送货单 | `src/clinicstock/goods_receipt/algorithm.py` | `tests/test_goods_receipt.py::test_only_accepted_pieces_become_stock_and_shortage_stays_as_backorder` |
| TRAP-62 | 整箱散件混送要跨验收凭证识别，但件数守恒不被打乱 | `src/clinicstock/goods_receipt/algorithm.py` | `tests/test_goods_receipt.py::test_case_and_piece_mixed_delivery_is_flagged_but_pieces_conserve` |
| TRAP-63 | 入库与门诊领用分账，验收不产出临床消耗，避免下周期虚高用量多买 | `src/clinicstock/goods_receipt/acceptance_ledger.py` | `tests/test_goods_receipt.py::test_goods_receipt_never_feeds_clinical_consumption_ledger` |
| TRAP-64 | 同验收凭证重试幂等，不重复入库；修订冲突挂起 | `src/clinicstock/goods_receipt/algorithm.py` | `tests/test_goods_receipt.py::test_duplicate_retry_of_same_acceptance_posts_only_once` |
| TRAP-65 | 晚到验收标记晚到并只重算原补货单，不产生重复单据行 | `src/clinicstock/goods_receipt/algorithm.py` | `tests/test_goods_receipt.py::test_late_note_recomputes_same_order_without_creating_a_second_line` |
| TRAP-66 | 欠交等待还是转新单取决于现货 runway 能否撑到补送，转新单须剔除在途避免重复占用 | `src/clinicstock/goods_receipt/algorithm.py` | `tests/test_goods_receipt.py::test_reorder_new_backorder_is_excluded_from_inbound_to_avoid_double_occupation` |
