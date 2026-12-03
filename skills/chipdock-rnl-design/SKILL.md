---
name: chipdock-rnl-design
description: End-to-end ChipDock + SpiceOwl circuit design loop SOP: create a clean new project from scratch (new_project) or edit an existing RNL/Spectre schematic, verify 0-error RNL compilation & WASM auto-layout via render_receipt, run 1-call remote simulation, archive a fast HTML report, and load waveforms + DC back-annotation back onto the schematic.
---

# ChipDock RNL 原理图从零设计 → 仿真 → 波形闭环 SOP

当用户要求在 ChipDock 中**新建项目、从零搭建电路、改型优化或验证仿真波形**时，遵循本 4 步极速闭环流程。

## Step 1：确认规格与边界（绝不编造私密 PDK / Corner / 验收指标）
- 先读取消息头 `[ChipDock 工作台上下文]` 与 `[SPICEOWL_CTX]`，确认当前电路、设计变量、**当前窗口开关态**、可用 EDA 主机与仿真器（`spectre` / `ngspice`）。
- 若用户工作台一开始处于极简态（例如仅打开 `ai`，`schematic` / `simulation` / `waveforms` 均关闭），遵循 **`chipdock-window-orchestration`** 在各阶段通过 `chipdock_workbench(operation="manage_panels", ...)` 渐进开关窗口（画图开原理图 → 仿真开仿真 → 复盘开原理图+波形并收起仿真）；若用户原本 4 窗全开，则不擅自替用户关窗。
- 仅使用真实给定的供电、器件模型、负载与 Spec；缺失的私密 PDK 路径、Corner 或目标阈值明确向用户确认，严禁凭空猜测（若用户只要教学/通用工艺演示，可明确说明使用内置 `mos1` / BSIM 通用模型）。

## Step 2：干净新建项目或局部更新原理图，并用 `render_receipt` 自检画布
- **从零新建项目（优先用 `new_project`）**：
  - 调用 `chipdock_workbench(operation="new_project", arguments={"project_name": "<project>", "cell_name": "<cell>", "file_name": "<cell>.scs", "simulator": "spectre" | "ngspice", "netlist_text": "..."})`。
  - `new_project` 会**彻底清空**上一个电路的缓存依赖（`support_files` / `ssh_target` / `maestro_config` / 旧 `rnl_applied`），纯网表自动走前端内置 RNL 0.5.7 WASM Solver 自动布局布线，画布秒出完整原理图！
  - 若只想先建起步空白/范例工程，可省略 `netlist_text` 并传 `"template": "blank" | "rc" | "inverter" | "diffpair"`。
- **已有电路改尺寸/参数（保留全部 `@RNL` 坐标）**：
  - 修改 `.param` / `parameters` / 器件尺寸变量时，用 1 次 `chipdock_workbench(operation="edit_design_vars", arguments={"edits": [{"name": "W1", "value": "16u"}]})`。
  - 修改拓扑或分析语句时，用 `chipdock_workbench(operation="load_rnl", arguments={"netlist_edits": [{"find": "...", "replace": "..."}]})` 局部精确更新，避免整份重写。
- **强制自检 `render_receipt`（零报错才进入仿真）**：
  - 检查返回结果中的 `render_receipt`（若 `render_verified` 为 `false`，可补调 1 次 `chipdock_workbench(operation="read_state", arguments={})` 读取 `schematic_status`）：
    1. 确认 `status == "ready"` 且 `error_count == 0`；
    2. 确认 `stats.unplaced_instances == 0` 且 `stats.placed_instances == stats.instances`；
    3. 若 `diagnostics` 中存在错误行或 `auto_layout_error` 非空，直接依据行号和报错信息调用 `load_rnl(netlist_edits=...)` 修正并复检，**绝不把有语法错的网表直接推去跑仿真**。

## Step 3：一键提交仿真（复用已同步的新项目网表与元数据）
- 仅在用户要求运行仿真时，调用 `spiceowl_direct_control(operation="submit", arguments={"host_id": "<host_id>", "simulator": "spectre" | "ngspice", "cpus": 2, "memory_gib": 8, "output_format": "psfbin"})`（省略 `netlist_text` 会自动复用 Step 2 新建并已渲染的最新网表与 Project/TB 归档元数据）。
- 提交后不要循环轮询，等待后台自动采集完成与 `[SpiceOwl 仿真完成自动汇报 · <run_id>]` 推送。

## Step 4：自动出快报 + 波形加载到 ChipDock + 开启 DC 工作点回标
- 仿真完成并采集结果后：
  1. 按 `spiceowl-sim-report-fast` 调 1 次 `spiceowl_direct_control(operation="render_fast_report", ...)` 归档交互式快报；
  2. 调用 `chipdock_workbench(operation="open_waveforms", arguments={"run_id": "<run_id>"})` 直接在 ChipDock 波形面板加载实测曲线；
  3. 若含直流工作点结果，调用 `chipdock_workbench(operation="set_dc_annotation", arguments={"enabled": true, "preset": "compact"})` 在原理图上点亮 Virtuoso 风格 DC 节点电压与晶体管工作区标注。

---

## 附录：RNL 0.5.7 兼容网表编写速查（保证 0 报错 + 自动布局一次成功）

1. **优先写标准 Spectre 格式（`.scs`）**：
   - 第 1 行放 `// <电路说明>` 注释，第 2 行写 `simulator lang=spectre`（避免任何 SPICE 首行标题卡误判）。
   - 用 `parameters VDD=1.8 W1=10u L1=180n ...` 集中声明所有可调参数，后续可用 `edit_design_vars` 无损调参。
2. **标准器件与 4 端 MOSFET 写法**：
   - 电源/无源：`Vdd (vdd 0) vsource dc=VDD`、`Ib (vdd nbias) isource dc=30u`、`R1 (a b) resistor r=1k`、`C1 (out 0) capacitor c=1p`、`L1 (a b) inductor l=1n`。
   - 4 端 MOSFET（端序 `d g s b`）：`M1 (vout vinp tail 0) nch w=W1 l=L1`、`M3 (n_mir n_mir vdd vdd) pch w=W3 l=L3`。
   - 自定义 PDK 模型命名提示：RNL 自动布局器按模型名自动匹配 NMOS/PMOS/电容/电阻/电感符号——含 `nch`/`nmos`/`nfet` 自动画 NMOS，含 `pch`/`pmos`/`pfet` 自动画 PMOS，含 `mimcap`/`cmom`/`cfmom` 自动画电容，含 `rppoly`/`rnpoly` 自动画电阻。
3. **公共地与供电节点约定**：
   - 地节点统一使用 `0`（或 `gnd`），避免同一电路混用 `0`、`gnd`、`VSS` 且未互连导致悬空。
4. **不要手写残缺 `@RNL` 注释块**：
   - 从零搭新电路时**直接写干净纯网表**（不手写 `@PLACE` / `@WIRE`），交给前端 RNL 0.5.7 WASM Solver 自动布局布线；只有用户明确要求精修版面或从 Virtuoso 导出时，才保留/编辑完整 `@RNL` 坐标块。
5. **一次带齐分析语句，确保波形与 DC 回标开箱可用**：
   - Spectre 示例：`dcOp dc`、`dcOpInfo info what=oppoint where=rawfile`、`acSim ac start=10 stop=1G dec=40`、`tranSim tran stop=200n`；
   - ngspice 示例：`.op`、`.ac dec 40 10 1e9`、`.tran 100p 200n`、`.end`。
