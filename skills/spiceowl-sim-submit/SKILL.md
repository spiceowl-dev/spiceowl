---
name: spiceowl-sim-submit
description: Submit authorized simulations from managed working trees or standalone netlists, freeze dependencies and reconcile run identity.
---

## 受管电路库优先

1. 在 `chipdock_workbench` 调用 `read_state`、`workspace_status`，按目标 TB 的 `library_id`、`cell_id`、`view_id` 执行 `read_design`。工作树允许未提交改动。等待应用写盘，指出尚未应用的输入。检查直接 include、完整依赖、仿真配置、模型声明与主机验证状态。缺失绑定时停止，保留原始诊断。
2. 按 `instance_path` 读取目标定义。活动 `read_source` 原文的 `sha256` 和 `design_sha256` 用于 `edit_design_vars` 或 `load_rnl`。多文件改动走 `apply_changes` 的规范路径与库哈希。核对磁盘回读和 `impact`。`spiceowl_ui_configure` 仅调整 UI 草稿。
3. 单次 `prepare` 或 `submit` 前刷新 `read_state`。核对 `active_circuit.workspace_ref` 与目标 TB 的最新库身份一致，传 `host_id`、唯一 `run_key` 和 `active_circuit.design_sha256`（活动投影哈希）。省略 `netlist_text`、`support_files`、`netlist_edits` 和 `append_netlist`。没有对应活动绑定时，先打开目标或按授权用 `run_tb_ci` 的显式启动路径。禁止用当前其他画布代替。
4. PVT/MC 的 `batch_prepare` 显式传目标根的 `workspace_ref`，省略模板与依赖覆盖。先确认授权与预算。冻结后用原 `run_id` 或 `batch_id` 跟踪，工作树后续改动不改变运行输入。关联 CI 按 `spiceowl-circuit-vcs-ci` 核对完整证据。`base_commit` 仅标识基线。
5. 下面的远端打开、网表覆盖和提交示例只用于独立项目。独立运行不自动成为正式库验收证据。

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

### Step 5　核对任务状态、采集和报告
- 提交后简明汇报 `run_id`、目标主机（`host_id`）、项目/TB（`project` / `testbench`）及当前状态（`state`），并提示用户在网页「仿真总览（`overview`）」实时查看进度。
- 按实际值守和回收配置检查任务。外部 MCP 不接收主动通知，通过原 `run_id` 核对状态、采集和量测。
- **自动撰写并归档交互式 HTML AI 工程报告（默认极速模式）**：收到 `[SpiceOwl 仿真完成自动汇报 · <run_id>]` 通知后，**默认优先遵循 `spiceowl-sim-report-fast`**，调用零审批工具 `spiceowl_direct_control(operation="render_fast_report", ...)`（单次仿真）或 `render_fast_scope_report`（TB/Project 汇总），由 SpiceOwl 内置模板与 SVG 绘图引擎在 **1 次调用内**自动绘出波形图并归档至总览卡片；仅当用户明确要求定制排版或特殊图表时，再按 `spiceowl-sim-report` 生成自定义 HTML 并调用 `save_ai_report` / `save_scope_report`。后续随时可通过 `spiceowl_direct_read(operation="ai_report" | "scope_reports" | "scope_report", ...)` 回读已归档报告。
- **按需后处理技能**：
  - 波形读取/周期分析/模拟指标：`spiceowl_direct_read`（`waveform_index`、`waveform_query`、`waveform_cycles`、`waveform_measure`、`report`、`ai_report`）；
  - 确定性 ADC / 频谱 / 线性度 / 时域分析：`spiceowl_adctools`（`coherent_fft`、`sine_fit4`、`histogram_linearity`、`tran_metrics`、`ac_metrics`、`dc_op_metrics` 等）；
  - PVT / Monte Carlo 批量扫描：`spiceowl_direct_control`（`batch_prepare`、`batch_dispatch`、`batch_refresh`、`batch_cancel`）与 `spiceowl_direct_read`（`batch_list`、`batch_inspect`、`batch_report`）。

## 3. 安全红线

1. **`launch_outcome_unknown` 严禁换 key 盲目重提**：提交或启动后若因断连/超时处于 `launch_outcome_unknown`，**必须先对原 `run_id` 调用 `spiceowl_direct_control(operation="status", arguments={"run_id": "<原run_id>"})`** 对账，严禁换新 `run_key` 盲目重复提交。
2. **夜间自治开启时严禁擅自修改网表或验收指标**：`OvernightAutonomyPolicy` 启用期间，只允许在授权边界内换主机、扩内存或调运行选项；严禁修改网表（含 `netlist_edits`/`append_netlist`）、激励或验收 spec，越界操作必须挂起等待人工审阅。
3. **不编造缺失科学参数**：严禁猜测私密 PDK 路径、Corner、器件尺寸、供电电压或验收阈值；参数缺失时明确说明并请用户确认。
