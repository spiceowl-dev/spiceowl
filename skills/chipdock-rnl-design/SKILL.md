---
name: chipdock-rnl-design
description: End-to-end ChipDock + SpiceOwl circuit design loop SOP: confirm PDK/specs, author clean symmetrical @RNL schematics (never settling for cramped generic solver rows on small analog blocks), verify 0-error RNL compilation via render_receipt, run 1-call remote simulation with proper closed-loop TRAN / open-loop AC testbenches, archive a fast HTML report, and load waveforms + DC back-annotation back onto the schematic.
---

# ChipDock RNL 原理图从零设计 → 仿真 → 波形闭环 SOP

当用户要求在 ChipDock 中**新建项目、从零搭建电路、改型优化或验证仿真波形**时，遵循本 4 步极速闭环流程。

## Step 1：确认工艺 PDK、规格与窗口边界（绝不编造私密 PDK / Corner / 验收指标）
- 先读取消息头 `[ChipDock 工作台上下文]` 与 `[SPICEOWL_CTX]`，确认当前电路、设计变量、**当前窗口开关态**、可用 EDA 主机与仿真器（`spectre` / `ngspice`）。
- **PDK 真实性铁律**：严禁把通用理想模型（如 `mos1`）当成真实代工厂 PDK！若用户要按具体工艺设计，先用 `spiceowl_library_browse` 或向用户确认远端主机上的目标 PDK、工艺角（`tt/ff/ss`）与模型文件；若用户仅要求快速拓扑原型或教学演示，须明确告知当前使用的是通用教学模型（非流片 PDK）。
- 若用户工作台一开始处于极简态（例如仅打开 `ai`，`schematic` / `simulation` / `waveforms` 均关闭），遵循 **`chipdock-window-orchestration`** 在各阶段通过 `chipdock_workbench(operation="manage_panels", ...)` 渐进开关窗口（画图开原理图 → 仿真开仿真 → 复盘开原理图+波形并收起仿真）；若用户原本 4 窗全开，则不擅自替用户关窗。

## Step 2：绘制教科书级对称 `@RNL` 原理图，并用 `render_receipt` 自检画布
- **从零新建中小规模模拟电路（≤30 器件，优先手写对称 `@RNL` 坐标）**：
  - 调用 `chipdock_workbench(operation="new_project", arguments={"project_name": "<project>", "cell_name": "<cell>", "file_name": "<cell>.scs", "simulator": "spectre" | "ngspice", "netlist_text": "..."})`。
  - **重要美观铁律**：前端 RNL WASM Solver（`lines`/`rows`/`tree`）是通用图排布器，不理解模拟电路镜像对称，容易把器件排成难看的单行横排！因此凡是从零新建 OTA、LDO、BGR、比较器、反相器、电流镜等常见模拟模块，**务必在网表中附带完整的 `// @RNL(type="header") { @VERSION("0.3") }` 与 `// @RNL { ... }` 对称坐标块**（详见下方附录模板）；ChipDock 检测到完整 `@RNL` 坐标后会原样呈现 Virtuoso 级对称原理图，绝不让 Solver 覆盖。
  - 仅在导入大型外部纯网表（>30 器件）或快速空白起步（`"template": "blank" | "rc" | "inverter" | "diffpair"`）时才依赖 WASM Solver。
- **已有电路改尺寸/参数（保留全部 `@RNL` 坐标）**：
  - 修改 `.param` / `parameters` / 器件尺寸变量时，用 1 次 `chipdock_workbench(operation="edit_design_vars", arguments={"edits": [{"name": "W1", "value": "16u"}]})`（会自动同步回后端并保持完整视图）。
  - 修改拓扑或分析语句时，用 `chipdock_workbench(operation="load_rnl", arguments={"netlist_edits": [{"find": "...", "replace": "..."}]})` 局部精确更新，避免整份重写。
- **强制自检 `render_receipt`（零报错才进入仿真）**：
  - 检查返回结果中的 `render_receipt`（若 `render_verified` 为 `false`，补调 1 次 `chipdock_workbench(operation="read_state", arguments={})` 读取 `schematic_status`）：
    1. 确认 `status == "ready"` 且 `error_count == 0`；
    2. 确认 `stats.unplaced_instances == 0` 且 `stats.placed_instances == stats.instances`；
    3. 若自写 `@RNL` 坐标，确认 `layout_mode == "authored"`（未被降级回 Solver）；
    4. 若 `diagnostics` 中存在错误行，立即依据行号调用 `load_rnl(netlist_edits=...)` 修正并复检，**绝不把有语法错的网表直接推去跑仿真**。

## Step 3：按规范配置测试台并一键提交仿真
- **模拟电路测试台铁律（避免“假波形”）**：
  - **运放/OTA 瞬态阶跃（TRAN）必须接闭环负反馈（如单位增益跟随器）**，并设置合理 `maxstep`（例如 `tranSim tran stop=120n maxstep=0.2n`），才能观测真实大信号压摆（SR）与闭环建立过冲；**严禁对高增益开环运放施加窄脉冲当作瞬态阶跃**（开环时间常数 $\tau_{\text{OL}}=1/(2\pi f_{-3\text{dB}})$ 极大，只会走出锯齿积分斜坡）。
  - **同一原理图兼顾闭环 DC/TRAN 与开环稳定度（Cadence Spectre 黄金标准 `stb` + `iprobe`）**：在单位增益负反馈环路串入 `IP0 (vout vinn) iprobe`，同时跑 `dcOp dc`、`dcOpInfo info what=oppoint where=rawfile`、`tranSim tran stop=120n maxstep=0.2n` 与 `stbSim stb probe=IP0 start=10 stop=1G dec=40`（一次给出精确闭环偏置、真实压摆/建立阶跃波形与完整开环环路增益 $A_0$/UGBW/PM；如需闭环频响可再加 `acSim ac start=10 stop=1G dec=40`）。ngspice 下则可用双实例测试台（开环 AC + 闭环 TRAN）或 `Rfb ... ac=1T`。
  - **一次带齐分析语句**：Spectre 建议同时包含 `dcOp dc`、`dcOpInfo info what=oppoint where=rawfile`、`acSim ac start=10 stop=1G dec=40`、`tranSim tran stop=120n maxstep=0.2n`。
- 确认渲染无误后，先调用 1 次 `chipdock_workbench(operation="log_milestone", arguments={"version": "v1", "title": "<本轮版本主题>", "status": "in_progress", "reason_unmet": "<若为迭代：上一版未达标指标及原因>", "circuit_changes": "<本轮新建或修改的拓扑/器件尺寸>", "steps": ["确认网表编译零错误", "提交仿真"]})` 登记当前大节点，再调用 `spiceowl_direct_control(operation="submit", arguments={"host_id": "<host_id>", "simulator": "spectre" | "ngspice", "cpus": 2, "memory_gib": 4, "output_format": "psfbin"})`（省略 `netlist_text` 会自动复用 Step 2 最新网表与 Project/TB 归档元数据）。

## Step 4：更新迭代大节点 + 自动出可点开 HTML 报告 + 波形加载 + 开启 DC 工作点回标
- 仿真完成并采集结果后：
  1. 调 1 次 `chipdock_workbench(operation="log_milestone", arguments={"version": "v1", "title": "<本轮版本主题>", "status": "pass" | "fail", "reason_unmet": "<未达标项及原因，全部达标可写全项达标>", "circuit_changes": "<本版电路要点>", "metrics": {"Gain": "...", "UGBW": "...", "PM": "..."}, "run_id": "<run_id>"})` 写回本轮实测验收结果；若需下一轮改版则按 `v2` / `v3` 继续登记；
  2. 按 `spiceowl-sim-report-fast` 调 1 次 `spiceowl_direct_control(operation="render_fast_report", ...)`（多角对比用 `render_fast_scope_report`）归档自包含交互式 HTML 报告，**并在最终回复中贴出工具返回的 `markdown_link`**（如还写了额外专项报告，一律输出为自包含 `.html` 并附上 Markdown 链接，确保网页端一键点开预览）；
  3. 调用 `chipdock_workbench(operation="open_waveforms", arguments={"run_id": "<run_id>"})` 在工作台波形面板加载实测 TRAN/AC 曲线；
  4. 若含 `dcOp`/`dcOpInfo` 结果，调用 `chipdock_workbench(operation="set_dc_annotation", arguments={"enabled": true, "preset": "compact"})` 在原理图上点亮 Virtuoso 风格 DC 节点电压与晶体管工作区标注。

---

## 附录：RNL 0.5.7 教科书级对称模拟原理图编写速查

1. **顶层网表头部（纯 ASCII 注释，避免非 ASCII 警告）**：
   - 第 1 行：`// <project> / <cell> - <short description>`
   - 第 2 行：`// @RNL(type="header") { @VERSION("0.3") }`
   - 第 3–4 行：`simulator lang=spectre`、`global 0`、`parameters VDD=1.8 ...`
2. **模拟电路标准分层网格（坐标单位：栅格，Y 轴向上为正）**：
   - **VDD 顶轨**：`y = +16`，水平贯通；
   - **PMOS 有源负载 / 电流镜上排**：`y = +10`，左右镜像摆放（如 `M3` `@PLACE(-8,10)` 用 `%pmos_r` 栅向右、`M4` `@PLACE(8,10)` 用 `%pmos_l` 栅向左）；
   - **差分输入对中排**：`y = 0`，左右镜像摆放（如 `M1` `@PLACE(-12,0)` 用 `%nmos_r` 栅向左接 `vinp`、`M2` `@PLACE(12,0)` 用 `%nmos_l` 栅向右接 `vinn`）；
   - **尾电流源与偏置镜下排**：`y = -12`，`Mb` `@PLACE(-22,-12)`、`M5` `@PLACE(-2,-12)`，偏置源 `IB` `@PLACE(-24,4)`；
   - **输出负载与反馈**：负载电容 `CL` 放在右侧 `@PLACE(24,-6)`；输入源/电源置于最左/最右侧避免穿线；
   - **GND (0) 底轨**：`y = -16`，水平贯通并画三横线接地符号。
3. **4 端 MOSFET 引脚端序与镜像符号约定（`d g s b` = `1 2 3 4`）**：
   - `%nmos_r`（栅在左 `-4,0`、D 在上 `2,4`、S 在下 `2,-4`、B 在 `2,0`）；`%nmos_l` 水平翻转（栅在右 `4,0`、D 在 `-2,4`、S 在 `-2,-4`、B 在 `-2,0`）。
   - `%pmos_r`（栅在右 `4,0`、S 在上 `-2,4`、D 在下 `-2,-4`、B 在 `-2,0`）；`%pmos_l` 水平翻转（栅在左 `-4,0`、S 在 `2,4`、D 在 `2,-4`、B 在 `2,0`）。
   - 走线一律用正交 `@WIRE(mode="straight") { #"M3":1 #"M1":1 }`，并确保每个实例都在 `@RNL` 块中同时完成 `@SET-SYMBOL` 与 `@PLACE`，留足间距以便叠放 DC 工作点卡片不互相遮挡。
4. **零诊断抛光要点**：
   - 所有注释、符号文字与节点标签均使用纯 ASCII（避免 `→`/`·` 触发非 ASCII info 诊断），且第 1 行标题注释中不要出现字面 `@RNL`（`@RNL(type="header")` 固定放在第 2 行）；
   - 器件符号的 `@PIN` 坐标与实例 `@PLACE` 坐标全部取整数栅格，确保 `diagnostics == []`（0 error / 0 warning / 0 info）；
   - 使用真实代工厂 PDK 仿真后，第一时间检查 `dcOpInfo` 中所有晶体管工作区（`SAT`/`LIN`/`SUB`）与过驱动余量，若存在 `LIN` 或非预期 `SUB`，迭代尺寸直至目标管子全部进入 `SAT` 再切入最终波形验收。
   - 完成全部仿真迭代后，遵循 `spiceowl-sim-report-fast` 规范交付最终 HTML 报告：务必通过 `spec_table` 逐项回应用户提出的全部指标、通过 `iterations` 完整呈现从首轮到最终签核的迭代瓶颈与尺寸改动、通过 `tables` 附上器件尺寸 / DC 工作点 / Corner 表、用对数频率波特图（`db20`/`phase`）与干净的瞬态阶跃图（不混入无关直流偏置）及必要噪声/派生图展示波形，填实 `dimensions` 五维结论并对照 `plot_manifest` / `warnings` 做一次快速复检精修后再交付 `markdown_link`。
