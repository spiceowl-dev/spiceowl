---
name: spiceowl-sim-submit
description: Fast, standardized Virtuoso-free simulation submission SOP for SpiceOwl Agents (1-call submit, surgical netlist_edits, Project/TB archiving, and post-run waveform/ADC skills).
---

## Managed library working trees

Use chipdock_workbench with workspace_status before operating on a managed library. The disk tree includes untracked cells, edits and deletions. For read_design pass library_id, cell_id and view_id. Use source_mode=commit with a full commit ID or source_mode=run with run_id only for read-only inspection.

Use read_source with instance_path on the active design. Pass the returned design_sha256 and sha256 to load_rnl or edit_design_vars. Those commands apply to disk. For multi-file changes use apply_changes with canonical paths, hashes and the library read_design identity. Read the result back through the library and confirm check_delivery matches the canvas. Report saved paths, pending tests, external-model status and commit IDs separately.

Use impact and diff to select a coherent set of paths. Commit only with explicit authority and a fresh commit_preview. A local submit_pr needs base_commit_for_review and title. Publish to GitHub only when expressly requested. Never launch simulation as a side effect of edits or commits. Use run_tb_ci with a real run_id and matching measurement definition. A prior score, standalone deck, dry run or equivalent netlist is insufficient evidence. Restore with restore_preview and restore to the working tree.

## Standalone and general operations


# SpiceOwl 标准化仿真提交 SOP（Virtuoso-Free）

本技能定义 SpiceOwl Agent 从电路定位、外科手术式网表修改到一键远端提交的极速标准化作业流程。

## 1. 核心原则：完全脱离 Virtuoso 的仿真架构

- **仿真提交与执行 100% 脱离 Virtuoso**：`submit` / `prepare` / `stage` / `stage_and_launch` / `launch` / `status` / `collect` 全程仅运行无界面 `spectre` 或 `ngspice` 及对应 FlexLM 仿真器 License，**绝不启动 Virtuoso GUI、绝不占用 ADE 交互 License**。
- **仅首次导入 OA 原理图时按需无界面导出一次**：只有当用户目标为 Virtuoso OpenAccess `schematic`（`sch.oa`）时，`spiceowl_library_open(mode="schematic", include_maestro=True)` 才会调用一次无界面 `si -batch -command nl` 导出 `input.scs`，并用纯 Python 解析 `maestro` XML（模型、变量、Corner、分析语句）且保留 RNL 注释。导出完成后，所有修改与仿真提交均 100% 脱离 Virtuoso。

## 2. 5 步极速标准化提交流程

### Step 1　复用现有上下文
有 `[SPICEOWL_CTX]` 时先复用。缺失时用 `chipdock_workbench` 的 `read_state`、`read_source` 与 `spiceowl_list_hosts` 核对工程和主机。仿真迭代不要求图形坐标，交付电路时须补全布局走线。
- 当 `[SPICEOWL_CTX]` 已提供实时主机 CPU/内存与 FlexLM License 时，**严禁重复调用**审批型工具 `spiceowl_probe_host` 或 `spiceowl_scan_resources`（除非用户明确要求重新探测或刷新）。
- 若需在多台主机间评估资源余量，调用零审批只读工具 `spiceowl_list_hosts` / `spiceowl_recommend_hosts`。

### Step 2：只读查找并载入目标电路（零审批弹窗）
- 若工作台尚未载入目标电路：
  1. 调用 `spiceowl_library_browse(operation="find", host_id="eda-node-01", query="analog_lib tb_amp")` 检索远端 `cds.lib` 库、原理图与网表；
  2. 调用 `spiceowl_library_open(host_id="eda-node-01", mode="schematic", remote_path="<found_path>", include_maestro=True)` 将原理图/Maestro 导出并载入网页工作台（已有独立网表则用 `mode="netlist"`）。
- 以上操作均为只读、零审批弹窗；打开后 `netlist_text`、`support_files` 与 `project_name`/`library_name`/`cell_name`/`view_name` 会自动缓存到工作台上下文。

### Step 3：外科手术式改网表（`netlist_edits`）
- 需要调整参数、分析语句（`tran`/`ac`/`dc`/`stb`）或激励时，**优先使用 `netlist_edits`** 局部精确替换，保留全部 RNL 注释与子电路，**严禁复写几十 KB 整份网表**：
  ```json
  {
    "netlist_edits": [
      {"find": "tran tran stop=1u", "replace": "tran tran stop=5u errpreset=conservative"},
      {"find": "parameters vdd=1.2", "replace": "parameters vdd=1.08"}
    ]
  }
  ```
- 若目标文本命中多处，补充上下文使之唯一，或显式传 `"replace_all": true`。
- 需要同步更新网页草稿参数或编辑器内容时，调用零审批工具 `spiceowl_ui_configure`（支持 `netlist_edits`、`append_netlist`、`host_id`、`cpus`、`memory_gib`、`wall_seconds`、`output_format` 等）。

### Step 4：一键单步提交（`operation="submit"`）
- `submit` 合并准备、上传与启动。授权随通道、权限和策略变化。省略 netlist_text 时复用当前工程与依赖，显式传网表须同时带上所需 support_files。外部 MCP 通过现有 run_id 查询结果，不依赖主动通知。
  ```json
  {
    "operation": "submit",
    "arguments": {
      "host_id": "eda-node-01",
      "simulator": "spectre",
      "cpus": 2,
      "memory_gib": 8,
      "wall_seconds": 3600,
      "output_format": "psfbin",
      "netlist_edits": [
        {"find": "tran tran stop=1u", "replace": "tran tran stop=2u"}
      ]
    }
  }
  ```
- 自动复用与归档：
  - 省略 `netlist_text` 时自动复用当前工作台/刚打开或对接任务的网表、`support_files` 与 `project_name`/`library_name`/`cell_name`/`view_name` 元数据；
  - 省略 `run_key` 时自动生成同秒不冲突的唯一 `run_key`；
  - 同回合提交的多个任务自动共享同一提交组（`submission_group_id = turn:<turn_id>`），在「仿真总览」按 Project/TB 整洁归档。
- 若已有 `prepared` 状态的任务，使用 `spiceowl_direct_control(operation="stage_and_launch", arguments={"run_id": "<run_id>"})` 一键上传并启动。

### Step 5：自动监控、自动拉取与自动汇报归档（Auto-Watch → Auto-Collect → Auto-Report）
- 提交后简明汇报 `run_id`、目标主机（`host_id`）、项目/TB（`project` / `testbench`）及当前状态（`state`），并提示用户在网页「仿真总览（`overview`）」实时查看进度。
- **自动监控与自动回收**：仿真提交后，SpiceOwl 后台每数秒自动轮询远端状态，任务进入终态后自动执行 `collect` 拉取结果，并向 Agent 推送 `[SpiceOwl 仿真完成自动汇报 · <run_id>]` 通知（提交后无需手动循环轮询）。
- **自动撰写并归档交互式 HTML AI 工程报告（默认极速模式）**：收到 `[SpiceOwl 仿真完成自动汇报 · <run_id>]` 通知后，**默认优先遵循 `spiceowl-sim-report-fast`**，调用零审批工具 `spiceowl_direct_control(operation="render_fast_report", ...)`（单次仿真）或 `render_fast_scope_report`（TB/Project 汇总），由 SpiceOwl 内置模板与 SVG 绘图引擎在 **1 次调用内**自动绘出波形图并归档至总览卡片；仅当用户明确要求定制排版或特殊图表时，再按 `spiceowl-sim-report` 生成自定义 HTML 并调用 `save_ai_report` / `save_scope_report`。后续随时可通过 `spiceowl_direct_read(operation="ai_report" | "scope_reports" | "scope_report", ...)` 回读已归档报告。
- **按需后处理技能**：
  - 波形读取/周期分析/模拟指标：`spiceowl_direct_read`（`waveform_index`、`waveform_query`、`waveform_cycles`、`waveform_measure`、`report`、`ai_report`）；
  - 确定性 ADC / 频谱 / 线性度 / 时域分析：`spiceowl_adctools`（`coherent_fft`、`sine_fit4`、`histogram_linearity`、`tran_metrics`、`ac_metrics`、`dc_op_metrics` 等）；
  - PVT / Monte Carlo 批量扫描：`spiceowl_direct_control`（`batch_prepare`、`batch_dispatch`、`batch_refresh`、`batch_cancel`）与 `spiceowl_direct_read`（`batch_list`、`batch_inspect`、`batch_report`）。

## 3. 安全红线

1. **`launch_outcome_unknown` 严禁换 key 盲目重提**：提交或启动后若因断连/超时处于 `launch_outcome_unknown`，**必须先对原 `run_id` 调用 `spiceowl_direct_control(operation="status", arguments={"run_id": "<原run_id>"})`** 对账，严禁换新 `run_key` 盲目重复提交。
2. **夜间自治开启时严禁擅自修改网表或验收指标**：`OvernightAutonomyPolicy` 启用期间，只允许在授权边界内换主机、扩内存或调运行选项；严禁修改网表（含 `netlist_edits`/`append_netlist`）、激励或验收 spec，越界操作必须挂起等待人工审阅。
3. **不编造缺失科学参数**：严禁猜测私密 PDK 路径、Corner、器件尺寸、供电电压或验收阈值；参数缺失时明确说明并请用户确认。
