---
name: chipdock-rnl-design
description: End-to-end ChipDock + SpiceOwl circuit design loop SOP: author or edit an RNL/Spectre schematic, render it live on ChipDock's Schematic canvas, run 1-call remote/local simulation, archive a fast HTML report, and load waveforms + DC back-annotation back onto the schematic.
---

# ChipDock RNL 原理图设计 → 仿真 → 波形闭环 SOP

当用户要求在 ChipDock 中**新建、改型、优化或从零设计一个模拟/混合信号电路并验证波形**时，遵循本 4 步极速闭环流程。

## Step 1：确认规格与边界（绝不编造私密 PDK / Corner / 验收指标）
- 先读取消息头 `[ChipDock 工作台上下文]` 与 `[SPICEOWL_CTX]`，确认当前电路、设计变量、可用 EDA 主机与仿真器（`spectre` / `ngspice`）。
- 仅使用真实给定的供电、器件模型、负载与 Spec；缺失的私密 PDK 路径、Corner 或目标阈值明确向用户确认，严禁凭空猜测。

## Step 2：生成或外科手术式更新 RNL / Spectre 原理图并实时推上画布
- **已有电路改尺寸/参数（优先）**：
  - 修改 `.param` / `parameters` / 器件尺寸变量时，用 1 次 `chipdock_workbench(operation="edit_design_vars", arguments={"edits": [{"name": "W1", "value": "16u"}]})` 保留全部 `@RNL` 坐标。
  - 修改拓扑或分析语句时，用 `chipdock_workbench(operation="load_rnl", arguments={"netlist_edits": [{"find": "...", "replace": "..."}]})` 局部精确更新，避免整份重写。
- **从零设计新电路**：
  - 编写完整清晰的 Spectre 或 SPICE 网表（若附带 `// @RNL(type="header") { @VERSION("0.3") }` 几何坐标则按原坐标渲染；若写纯网表，ChipDock 内置 WASM RNL Solver 会自动布局布线并绘出原理图！）。
  - 立即调用 `chipdock_workbench(operation="load_rnl", arguments={"netlist_text": "...", "file_name": "<cell>.scs", "project_name": "<project>", "cell_name": "<cell>"})`，让用户在画布上**实时看到原理图**！

## Step 3：一键提交仿真（复用已同步网表与 Project/TB 元数据）
- 仅在用户要求运行仿真时，调用 `spiceowl_direct_control(operation="submit", arguments={"host_id": "<host_id>", "simulator": "spectre" | "ngspice", "cpus": 2, "memory_gib": 8, "output_format": "psfbin"})`（省略 `netlist_text` 会自动复用 Step 2 已推上画布的最新网表与 Project/TB 归档元数据）。
- 提交后不要循环轮询，等待后台自动采集完成与 `[SpiceOwl 仿真完成自动汇报 · <run_id>]` 推送。

## Step 4：自动出快报 + 波形加载到 ChipDock + 开启 DC 工作点回标
- 仿真完成并采集结果后：
  1. 按 `spiceowl-sim-report-fast` 调 1 次 `spiceowl_direct_control(operation="render_fast_report", ...)` 归档交互式快报；
  2. 调用 `chipdock_workbench(operation="open_waveforms", arguments={"run_id": "<run_id>"})` 直接在 ChipDock 波形面板加载实测曲线；
  3. 若含直流工作点结果，调用 `chipdock_workbench(operation="set_dc_annotation", arguments={"enabled": true, "preset": "compact"})` 在原理图上点亮 Virtuoso 风格 DC 节点电压与晶体管工作区标注。
