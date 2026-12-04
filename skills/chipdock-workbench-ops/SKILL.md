---
name: chipdock-workbench-ops
description: 1-call fast-path operations for controlling the live ChipDock web workbench (create clean brand-new projects, switch built-in or remote Virtuoso/SSH projects, render RNL schematics on canvas with automatic compile/layout receipt, edit design variables preserving @RNL layout, open waveforms, toggle Virtuoso DC back-annotation, orchestrate opening/closing/preset Dockview windows, focus panels) without ever spiraling into shell commands.
---

# ChipDock 工作台极速操作指南（1 步直达 · 零 Shell 探测）

当用户在 **ChipDock 网页工作台**中提出基础操作需求（**从零新建电路项目**、切换项目、把远端 Virtuoso/SSH 原理图切到画布、改设计变量、画/更新原理图、查看编译报错、切波形、开关 DC 工作点标注、同步仿真或打开面板）时，严格使用以下 **1 次零审批工具调用**，**严禁调用本地 Shell (`commandExecution`) 去翻磁盘或猜测浏览器页面状态**！

## 1. ChipDock 高频基础操作 1 步速查表

| 用户需求 | 唯一推荐工具调用（零审批 · 实时生效） | 严禁做的耗时/错误动作 |
|---|---|---|
| **从零新建一个干净的电路项目**（不串入上一项目的 SSH 路径、依赖文件、Maestro 或旧 `@RNL` 标志） | `chipdock_workbench(operation="new_project", arguments={"project_name": "my_ldo", "cell_name": "ldo_top", "netlist_text": "...", "simulator": "spectre" \| "ngspice"})`（也可不传 `netlist_text`，传 `template: "blank" \| "rc" \| "inverter" \| "diffpair"` 快速生成起步电路） | 严禁直接修改 5T-OTA 或复写旧 Virtuoso 缓存而不清零旧元数据 |
| **切换内置/公开库项目**（如回到 `5T-OTA`、打开 `1G 12-bit ADC`、`RC` 或任意 Library Manager 单元） | `chipdock_workbench(operation="switch_project", arguments={"project": "5t-ota" \| "1g-adc" \| "rc-smoke"})` 或 `{"library_id": "...", "cell_id": "..."}` | 严禁跑 shell 查找 ChipDock 文件或让用户手动去点菜单 |
| **打开远端 Virtuoso 原理图 / SSH 网表并切到 ChipDock 画布** | 1 次 `spiceowl_library_browse(operation="find", query="...")` → 1 次 `spiceowl_library_open(mode="schematic" \| "netlist", remote_path="<matches[0].path>", include_maestro=true, preserve_rnl=true)`（调用后自动实时切换 ChipDock 原理图画布！） | 严禁在 `find` 已有明确 `matches[0]` 后重复搜索；打开后无需再用 shell 同步 |
| **把刚才已打开/缓存的远端电路切到 ChipDock 画布** | `chipdock_workbench(operation="switch_project", arguments={"project": "<cell_name>", "use_cached_remote": true})` 或 `chipdock_workbench(operation="load_rnl", arguments={})` | 严禁执行任何 `commandExecution` 去寻找浏览器状态 |
| **局部修改或重新推送当前 RNL / Spectre 网表到画布** | `chipdock_workbench(operation="load_rnl", arguments={"netlist_edits": [{"find": "...", "replace": "..."}]})`；整份替换新电路时传 `netlist_text`（换新 cell/file 或传 `"clean": true` 会自动隔离旧缓存并触发 WASM 自动布局） | 严禁只把网表打印在聊天框里而不调用 `new_project` / `load_rnl` |
| **修改当前原理图设计变量（保留全部 `@RNL` 布局坐标）** | `chipdock_workbench(operation="edit_design_vars", arguments={"edits": [{"name": "W1", "value": "16u"}, {"name": "VDD", "value": "1.2"}]})` | 严禁重写整份网表破坏原有坐标 |
| **同步当前画布原理图到仿真面板** | `chipdock_workbench(operation="sync_to_sim", arguments={})` | 无需重新导出或运行 shell |
| **在 ChipDock 波形面板打开指定仿真运行或参考波形视图** | `chipdock_workbench(operation="open_waveforms", arguments={"run_id": "<run_id>"})` 或 `{"view_id": "ac" \| "tran" \| "dc" \| "cmrr" \| "noise" \| "dc_op", "compare_prev": true}` | 严禁让用户自己去切标签页或手写脚本画基础图 |
| **开/关 Virtuoso 风格原理图 DC 工作点回标** | `chipdock_workbench(operation="set_dc_annotation", arguments={"enabled": true, "preset": "compact" \| "nodes" \| "full" \| "off"})` | 无需重新仿真即可即时切换显示层级 |
| **按阶段动态打开/关闭/最大化/还原/重置工作台窗口**（详见 `chipdock-window-orchestration`） | `chipdock_workbench(operation="manage_panels", arguments={"open": ["schematic"], "close": ["waveforms"], "focus": "schematic"})` 或阶段预设 `{"preset": "chat_only" \| "schematic" \| "simulate" \| "analyze" \| "waveforms" \| "full"}` / `{"maximize": "waveforms"}` / `{"restore": true}` / `{"reset_layout": true}` | 严禁在用户原本全开窗口时擅自关窗，也严禁在未获明确要求时关闭 `ai` 面板 |
| **记录版本迭代大节点到顶部动态与列车式协同轨迹** | `chipdock_workbench(operation="log_milestone", arguments={"version": "v2", "title": "增大输入对与尾电流提带宽", "status": "iterating" \| "pass" \| "fail" \| "done", "reason_unmet": "v1 实测 UGBW=210 MHz 低于 300 MHz 目标", "circuit_changes": "W1: 40u->80u, W5: 48u->96u", "metrics": {"Gain": "43.5 dB", "UGBW": "360.8 MHz", "PM": "62.1°"}, "run_id": "<run_id>", "steps": ["调整尺寸", "提交 TT 仿真"], "submit_pr": true})` | 严禁靠反复刷仿真状态充当进度；每改一版电路或验收一次仿真必须汇报 1 条清晰大节点（传 `"submit_pr": true` 可一键同步提交同名 PR） |
| **将当前 Testbench + 指标规格写成可执行 Testbench CI**（详见 `spiceowl-circuit-vcs-ci`） | `chipdock_workbench(operation="save_tb_ci", arguments={"name": "...", "simulator": "spectre" \| "ngspice", "analyses": ["dcOp", "stb", "tran"], "corners": ["TT", "SS", "FF"], "specs": [{"metric": "UGBW", "op": ">=", "target": 300, "unit": "MHz"}]})` | 严禁把 TB 验收标准只写在聊天文字里而不注册 CI 门禁 |
| **执行 Testbench CI 并记录 PASS/FAIL 验收结果到 PR** | `chipdock_workbench(operation="run_tb_ci", arguments={"run_id": "<run_id>", "metrics": {"A0": "43.5 dB", "UGBW": "360.8 MHz"}, "pr_number": 2})` | 严禁编造指标；支持 `submit_sim=true` 触发远端实跑 |
| **按大节点标签提交电路 Pull Request（含自动 Diff 与快照）** | `chipdock_workbench(operation="submit_pr", arguments={"version": "v2", "title": "<复用大节点标题>", "labels": ["v2", "pass"], "reason_unmet": "...", "circuit_changes": "...", "metrics": {...}, "run_id": "<run_id>"})` | 严禁只口头总结不存可回档版本快照 |
| **查看历史版本/PR 列表或瞬间控制画布回档到历史版本** | `chipdock_workbench(operation="list_versions", arguments={})` / `chipdock_workbench(operation="rollback_version", arguments={"target": "v1" \| "pr#2" \| "rev-1", "reason": "..."})` | 严禁手写网表凭记忆“倒推旧版”，直接调用 `rollback_version` 无损还原画布 |
| **显示/聚焦工作台指定面板或导入窗口** | `chipdock_workbench(operation="focus_panel", arguments={"panel": "schematic" \| "simulation" \| "waveforms" \| "ai" \| "veriloga" \| "library_manager" \| "import_ssh", "spiceowl_page": "overview"})` | — |
| **查看当前 ChipDock 打开的电路、窗口开关态、编译诊断与器件摆放数** | 先直接读消息附带的 `[ChipDock 工作台上下文]`（**0 次调用**）；需要详情或查看 `schematic_status` / `panels` 时调 1 次 `chipdock_workbench(operation="read_state", arguments={})` | 严禁用 `ls` / `find` / `grep` 在磁盘里找网页状态 |

## 2. 铁律

1. **绝不用 Shell 操控网页 UI**：AInalog / ChipDock 运行在用户浏览器中，任何文件系统探索（`commandExecution`）都无法改变浏览器画布；所有新建项目、画布、参数、波形与标注切换**只能**通过 `chipdock_workbench`、`spiceowl_library_open` 或 `spiceowl_ui_configure` 实时推送。
2. **推图必看 `render_receipt` 回执**：当浏览器在线时，`new_project` 与 `load_rnl` 会自动等待并返回 `render_receipt`（含 `status`、`error_count`、`stats.placed_instances / stats.instances`、`diagnostics`）。若 `error_count > 0` 或 `unplaced_instances > 0`，立即根据诊断行号用 `load_rnl(netlist_edits=...)` 当场修复，直到确认 `error_count == 0` 再汇报完成或提交仿真。
3. **保护未保存人工修改**：当用户画布存在未保存编辑时，工作台会在悬浮协同轨迹中提示「应用 AI 修改 / 忽略」，不会覆盖人类修改；无需额外担心冲突。
4. **每次改版与验收必须同步大节点（`log_milestone`）**：每完成一版电路改动并提交仿真，或仿真完成拿到实测指标后，调用 1 次 `chipdock_workbench(operation="log_milestone", ...)`，写明本轮未达标原因（`reason_unmet`）、修改了哪些拓扑/尺寸（`circuit_changes`）及最新指标（`metrics`），让顶部实时状态条与悬浮列车式轨迹始终清晰可读。
5. **报告统一输出网页可点击的自包含 HTML**：交付最终报告、工艺角对比或总结文档时，一律生成自包含 HTML（优先调 `render_fast_report` / `render_fast_scope_report` / `save_ai_report` / `save_scope_report` 并在回复中附上返回的 `markdown_link`；若额外落盘独立报告也须写为单文件 `.html` 并用 `[报告标题](/abs/path/report.html)` 给出），确保用户在 AInalog 网页端一键点开预览。
