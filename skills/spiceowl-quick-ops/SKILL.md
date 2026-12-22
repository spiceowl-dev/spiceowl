---
name: spiceowl-quick-ops
description: Quick controls for resources, watches, reports and standalone drafts. Managed edits require fresh target hashes.
---

# SpiceOwl 极速微操指南（Quick Ops · 1 步直达）

设置和查询按下表操作。受管库设计修改需先核对工作树和活动绑定，不能跳过版本检查或把 UI 草稿当作已写盘源码。

## 1. 高频小操作 1 步速查表

| 用户常见小需求 | 唯一推荐工具调用（零废话、一步到位） | 严禁做的耗时动作 |
|---|---|---|
| **开/关夜间值守、改夜间内存上限/排队超时/重试次数/优先主机/默认报告模式** | `spiceowl_direct_control(operation="update_watch_config", arguments={"enabled": false, "note": "关闭夜间值守"})`（零审批，支持 `enabled`、`auto_push_to_agent`、`max_memory_gib`、`queue_timeout_seconds`、`max_resubmissions`、`license_retry_delay_seconds`、`preferred_hosts`、`auto_report_mode`） | 严禁先读完整 `watch_script`、严禁手拼 `edits`、严禁为改开关跑 `test_watch_script` Dry-Run |
| **一键恢复默认夜间值守脚本** | `spiceowl_direct_control(operation="save_watch_script", arguments={"reset": true})`（零审批） | 无需先读原脚本、无需 Dry-Run |
| **换目标服务器 / 改 CPU 核数 / 改内存 / 改时长 / 改波形格式** | `spiceowl_ui_configure(host_id="...", cpus=4, memory_gib=16, output_format="psfbin")`（零审批） | 严禁重扫主机 `spiceowl_scan_resources` |
| **受管库参数** | `workspace_status` 和活动 `read_source` 原文定位目标，带 `file`、`sha256`、`design_sha256` 执行 `edit_design_vars` 或 `load_rnl` | 核实写盘与 `impact`，按需查 `chipdock-workbench-ops` |
| **独立仿真草稿参数** | `spiceowl_ui_configure(netlist_edits=[{"find":"...","replace":"..."}])` | 仅改 UI 草稿 |
| **查哪台服务器最空闲 / 查 SPICE License 余量** | 直接读消息附带的 `[SPICEOWL_CTX]`（**0 次工具调用**）；仅在缺少时调用 1 次只读 `spiceowl_recommend_hosts` | 严禁循环调用 `spiceowl_probe_host` 或 `spiceowl_scan_resources` |
| **查单次任务状态 / 取消任务 / 拉取结果 / 删除草稿** | `spiceowl_direct_control(operation="status" \| "cancel" \| "collect" \| "delete", arguments={"run_id": "<run_id>"})` | 严禁循环轮询（后台每 4 秒已自动巡检与自动拉取） |
| **单次/TB/项目快速出报告** | `spiceowl_direct_control(operation="render_fast_report" \| "render_fast_scope_report", ...)`（零审批，支持 `spec_table`、`iterations`、`tables`、`dimensions`、对数频率波特图与 `series`/`images`） | 不手写大段 CSS、不开浏览器截屏；但应检查 `plot_manifest`/`warnings` 并允许 1 次精修 |

## 2. 极速响应原则

1. **能 1 步做完绝不拆 3 步**：匹配上表任意场景时，直接发出那 **1 次工具调用**，拿到成功结果后用 **1～2 句简洁中文**确认已完成即可。
2. **仅在真正编写新逻辑时切入完整技能**：
   - 只有需要新增/改写 `night_watch.py` 的自定义报错恢复函数 `rule_*` 时，才走 `spiceowl-night-watch` 的「读脚本 → 改规则 → Dry-Run」3 步流程；
   - 只有用户明确要求定制排版或特殊物理派生图时，才走 `spiceowl-sim-report` 深度创作模式。
3. **科学红线始终不可突破**：`update_watch_config` 与 `save_watch_script` 均不允许关闭 `protect_netlist_and_spec`，严禁擅自修改原始网表、激励或 Spec 验收标准。
