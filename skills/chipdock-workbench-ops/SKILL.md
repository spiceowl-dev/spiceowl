---
name: chipdock-workbench-ops
description: 1-call fast-path operations for controlling the live ChipDock web workbench (switch built-in or remote Virtuoso/SSH projects, render RNL schematics on canvas, edit design variables preserving @RNL layout, open waveforms, toggle Virtuoso DC back-annotation, focus panels) without ever spiraling into shell commands.
---

# ChipDock 工作台极速操作指南（1 步直达 · 零 Shell 探测）

当用户在 **ChipDock 网页工作台**中提出基础操作需求（切换项目、把远端 Virtuoso/SSH 原理图切到画布、改设计变量、画/更新原理图、切波形、开关 DC 工作点标注、同步仿真或打开面板）时，严格使用以下 **1 次零审批工具调用**，**严禁调用本地 Shell (`commandExecution`) 去翻磁盘或猜测浏览器页面状态**！

## 1. ChipDock 高频基础操作 1 步速查表

| 用户需求 | 唯一推荐工具调用（零审批 · 实时生效） | 严禁做的耗时/错误动作 |
|---|---|---|
| **切换内置/公开库项目**（如回到 `5T-OTA`、打开 `1G 12-bit ADC`、`RC` 或任意 Library Manager 单元） | `chipdock_workbench(operation="switch_project", arguments={"project": "5t-ota" \| "1g-adc" \| "rc-smoke"})` 或 `{"library_id": "...", "cell_id": "..."}` | 严禁跑 shell 查找 ChipDock 文件或让用户手动去点菜单 |
| **打开远端 Virtuoso 原理图 / SSH 网表并切到 ChipDock 画布** | 1 次 `spiceowl_library_browse(operation="find", query="...")` → 1 次 `spiceowl_library_open(mode="schematic" \| "netlist", remote_path="<matches[0].path>", include_maestro=true, preserve_rnl=true)`（调用后自动实时切换 ChipDock 原理图画布！） | 严禁在 `find` 已有明确 `matches[0]` 后重复搜索；打开后无需再用 shell 同步 |
| **把刚才已打开/缓存的远端电路切到 ChipDock 画布** | `chipdock_workbench(operation="switch_project", arguments={"project": "<cell_name>", "use_cached_remote": true})` 或 `chipdock_workbench(operation="load_rnl", arguments={})` | 严禁执行任何 `commandExecution` 去寻找浏览器状态 |
| **把新写或修改后的 RNL / Spectre 网表渲染到 ChipDock 画布** | `chipdock_workbench(operation="load_rnl", arguments={"netlist_text": "...", "file_name": "my_amp.scs", "project_name": "...", "cell_name": "..."})`（局部改动直接传 `netlist_edits: [{"find": "...", "replace": "..."}]`） | 严禁只把网表打印在聊天框里而不调用 `load_rnl` |
| **修改当前原理图设计变量（保留全部 `@RNL` 布局坐标）** | `chipdock_workbench(operation="edit_design_vars", arguments={"edits": [{"name": "W1", "value": "16u"}, {"name": "VDD", "value": "1.2"}]})` | 严禁重写整份网表破坏原有坐标 |
| **同步当前画布原理图到仿真面板** | `chipdock_workbench(operation="sync_to_sim", arguments={})` | 无需重新导出或运行 shell |
| **在 ChipDock 波形面板打开指定仿真运行或参考波形视图** | `chipdock_workbench(operation="open_waveforms", arguments={"run_id": "<run_id>"})` 或 `{"view_id": "ac" \| "tran" \| "dc" \| "cmrr" \| "noise" \| "dc_op", "compare_prev": true}` | 严禁让用户自己去切标签页或手写脚本画基础图 |
| **开/关 Virtuoso 风格原理图 DC 工作点回标** | `chipdock_workbench(operation="set_dc_annotation", arguments={"enabled": true, "preset": "compact" \| "nodes" \| "full" \| "off"})` | 无需重新仿真即可即时切换显示层级 |
| **显示/聚焦工作台指定面板或导入窗口** | `chipdock_workbench(operation="focus_panel", arguments={"panel": "schematic" \| "simulation" \| "waveforms" \| "ai" \| "veriloga" \| "library_manager" \| "import_ssh", "spiceowl_page": "overview"})` | — |
| **查看当前 ChipDock 打开的电路与可用项目** | 先直接读消息附带的 `[ChipDock 工作台上下文]`（**0 次调用**）；缺少详情时调 1 次 `chipdock_workbench(operation="read_state", arguments={})` | 严禁用 `ls` / `find` / `grep` 在磁盘里找网页状态 |

## 2. 铁律

1. **绝不用 Shell 操控网页 UI**：ChipDock 运行在用户浏览器中，任何文件系统探索（`commandExecution`）都无法改变浏览器画布；所有画布、项目、参数、波形与标注切换**只能**通过 `chipdock_workbench`、`spiceowl_library_open` 或 `spiceowl_ui_configure` 实时推送。
2. **1~2 步完成、立刻简明确认**：匹配上表任意场景后，立即调用对应零审批工具；拿到 `synced_to_ui: true` / `loaded_in_ui: true` 后用 1~2 句中文向用户确认即可。
3. **保护未保存人工修改**：当用户画布存在未保存编辑时，ChipDock 会自动弹出「应用 AI 修改 / 忽略」确认条，不会覆盖人类修改；无需额外担心冲突。
