---
name: chipdock-rnl-design
description: Design and verify referenced RNL Cells in AInalog from electrical drafts through simulation and canvas delivery.
---

# AInalog 电路设计与交付

## Step 1　确认当前设计

用 `chipdock_workbench` 的 `read_state` 核对当前画布。受管设计用 `workspace_status`、`read_design` 确认工作树根与整套依赖。按实例路径核对电气行实际 master、端序、数量和模型声明，区分原生器件、子 Cell、Verilog-A、PDK 和标准单元。实例名前缀、符号外观、RNL 注释和模型声明均不能证明主机绑定。

## Step 2　迭代看电气，交付看图

- 新建独立草稿用 `new_project`，以无布局走线的仿真网表迭代。可以在注释里用 `@TEXT` 注明职责、`@AS` 标识差分对与电流镜，无需逐轮绘图。已有电路保留人工坐标与走线，勿为简化上下文删除源记录。
- 只在第一次需要核实写法且当前上下文没有参考时调用 `spiceowl_direct_read(operation="skill", arguments={"name":"rnl-syntax"})`。同一会话复用，不随每次编辑、仿真或交付重读。
- 读取原文用 `read_source`，依赖清单传 `{"view":"manifest"}`。每个受管电路文件只定义一个 Cell，父层用相对路径 include 直接依赖。禁止把共享定义内嵌到父级。按 `file`、`cell` 或 `instance_path` 读原文，修改时传同一目标和原文的 `sha256`、`design_sha256`。按 `next_offset` 和 `sha256` 续读。改变量用 `edit_design_vars` 并核对命中项，改拓扑用 `load_rnl` 的 `netlist_edits`。修正语法错误。草稿无位置的提示不阻止电气迭代。
- **交付电路前**，在最终电气版本上补全每层符号、坐标、朝向及走线。用 `load_rnl` 同步，检查 `check_delivery`、实际导出文件和画布。要求版本匹配、无编译错误、无遗漏实例、走线完整，检查镜像对称、标签遮挡及端序。保留电气行。没有画布或验证不全时如实标注，不能把自动预览或纯网表当作已验收的电路图。

受管编辑先定位共享定义，再用活动 `read_source` 的原文双哈希写入。多文件 `apply_changes` 使用库身份与规范路径。核对磁盘回读、`impact`、所有受影响层级的端子与走线。报告实际写入文件和未验证项。

## Step 3：按规范配置测试台并一键提交仿真
- **模拟电路测试台铁律（避免“假波形”）**：
  - **运放/OTA 瞬态阶跃（TRAN）必须接闭环负反馈（如单位增益跟随器）**，并设置合理 `maxstep`（例如 `tranSim tran stop=120n maxstep=0.2n`），才能观测真实大信号压摆（SR）与闭环建立过冲；**严禁对高增益开环运放施加窄脉冲当作瞬态阶跃**（开环时间常数 $\tau_{\text{OL}}=1/(2\pi f_{-3\text{dB}})$ 极大，只会走出锯齿积分斜坡）。
  - **同一原理图兼顾闭环 DC/TRAN 与开环稳定度（Cadence Spectre 黄金标准 `stb` + `iprobe`）**：在单位增益负反馈环路串入 `IP0 (vout vinn) iprobe`，同时跑 `dcOp dc`、`dcOpInfo info what=oppoint where=rawfile`、`tranSim tran stop=120n maxstep=0.2n` 与 `stbSim stb probe=IP0 start=10 stop=1G dec=40`（一次给出精确闭环偏置、真实压摆/建立阶跃波形与完整开环环路增益 $A_0$/UGBW/PM；如需闭环频响可再加 `acSim ac start=10 stop=1G dec=40`）。ngspice 下则可用双实例测试台（开环 AC + 闭环 TRAN）或 `Rfb ... ac=1T`。
  - **一次带齐分析语句**：Spectre 建议同时包含 `dcOp dc`、`dcOpInfo info what=oppoint where=rawfile`、`acSim ac start=10 stop=1G dec=40`、`tranSim tran stop=120n maxstep=0.2n`。
- 获授权后按 `spiceowl-sim-submit` 提交。受管 TB 先核实最新 `workspace_ref` 与活动根一致。使用活动投影 `design_sha256`，省略文本、依赖与临时替换参数，让 Connector 核对并冻结磁盘输入。

## Step 4：更新迭代大节点 + 自动出可点开 HTML 报告 + 波形加载 + 开启 DC 工作点回标
- 仿真完成并采集结果后：
  1. 记录 `run_id` 与对应的冻结设计、工况和实测指标。受管 CI 按 `spiceowl-circuit-vcs-ci` 用 `run_tb_ci` 关联证据。`log_milestone` 只记录进度。
  2. 按 `spiceowl-sim-report-fast` 调 1 次 `spiceowl_direct_control(operation="render_fast_report", ...)`（多角对比用 `render_fast_scope_report`）归档自包含交互式 HTML 报告，**并在最终回复中贴出工具返回的 `markdown_link`**（如还写了额外专项报告，一律输出为自包含 `.html` 并附上 Markdown 链接，确保网页端一键点开预览）；
  3. 调用 `chipdock_workbench(operation="open_waveforms", arguments={"run_id": "<run_id>"})` 在工作台波形面板加载实测 TRAN/AC 曲线；
  4. 确认完整依赖、几何和端子映射与运行版本一致后，若含 `dcOp`/`dcOpInfo` 结果，调用 `chipdock_workbench(operation="set_dc_annotation", arguments={"enabled": true, "preset": "compact"})` 在原理图上点亮 Virtuoso 风格 DC 节点电压与晶体管工作区标注。
