---
name: chipdock-rnl-design
description: Design and verify referenced RNL Cells in AInalog from electrical drafts through simulation and canvas delivery.
---

# AInalog 电路设计与交付

## 受管 PDK 与标准单元，先同步再布局

1. 首次登记模型时，用 `chipdock_workbench` 的 `find_symbol` 指定已登记 `host_id`、远端 `cds_lib`、OA `library` 和名称片段 `query`。选择候选后以 `cell` 代替 `query` 调用 `inspect_symbol`。比对 OA 身份、CDF 和真实电气端序，名称相同或引脚数相同都不足以证明对应关系。不要猜测。
2. 用最新 `workspace_status` 的 workspace_id、branch、base_commit、workspace_revision 和 library_id 调用 `register_model_symbols`。在 model_bindings 每个模型内填写 `symbol:{library,cell,view:"symbol"}`。新模型同时给出 kind、仿真 library、port_count 和实际 section。CDF 缺失时仅在已核实端序后补 symbol.terminal_order。映射不明就报告缺失。
3. 完成电气草稿、**首次放置和走线之前**，逐个目标网表用工作树 `read_design` 刷新版本，把上述基线、library_id、cell_id、view_id、design_sha256、host_id、cds_lib 平铺传给 `sync_pdk_symbols`。仅处理当前 .scs 入口，不递归。检查 status 和 errors，blocked 时修正声明，禁止用方框冒充同步成功。
4. 重新读取磁盘原文和哈希，保留生成块，在块外布局。用 inspect_symbol 的 RNL 局部 bounding_box、terminals[].xy 和实际端序，按实例朝向变换后放置、正交布线并检查端点。已有布局禁止直接替换。交付时核对实际符号和连线，不在交付阶段重新同步。符号不证明仿真绑定。

## Step 1　确认当前设计

用 `chipdock_workbench` 的 `read_state` 核对当前画布。受管设计用 `workspace_status`、`read_design` 确认工作树根与整套依赖。按实例路径核对电气行实际 master、端序、数量和模型声明，区分原生器件、子 Cell、Verilog-A、PDK 和标准单元。实例名前缀、符号外观、RNL 注释和模型声明均不能证明主机绑定。

## Step 2　迭代看电气，交付看图

- 新建独立草稿用 `new_project`，以无布局走线的仿真网表迭代。可以在注释里用 `@TEXT` 注明职责、`@AS` 标识差分对与电流镜，无需逐轮绘图。已有电路保留人工坐标与走线，勿为简化上下文删除源记录。
- 只在第一次需要核实写法且当前上下文没有参考时调用 `spiceowl_direct_read(operation="skill", arguments={"name":"rnl-syntax"})`。同一会话复用，不随每次编辑、仿真或交付重读。
- 读取原文用 `read_source`，依赖清单传 `{"view":"manifest"}`。每个受管电路文件只定义一个 Cell，父层用相对路径 include 直接依赖。禁止把共享定义内嵌到父级。按 `file`、`cell` 或 `instance_path` 读原文，修改时传同一目标和原文的 `sha256`、`design_sha256`。按 `next_offset` 和 `sha256` 续读。改变量用 `edit_design_vars` 并核对命中项，改拓扑用 `load_rnl` 的 `netlist_edits`。修正语法错误。草稿无位置的提示不阻止电气迭代。
- **交付电路前**，在最终电气版本上补全每层符号、坐标、朝向及走线。用 `load_rnl` 同步，检查 `check_delivery`、实际导出文件和画布。要求版本匹配、无编译错误、无遗漏实例、走线完整，检查镜像对称、标签遮挡及端序。保留电气行。没有画布或验证不全时如实标注，不能把自动预览或纯网表当作已验收的电路图。
- 未绑定 OA 的通用器件可参照附录 A。已有 OA 符号优先，勿用通用模板覆盖。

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

---

## 附录 A：通用 5T-OTA 风格符号参考（按文件版本适配后写入 `// @RNL {` 块开头）

把下面整段（保留每行开头的 `// ` 前缀）原样放进 `// @RNL { ... }` 的开头，然后按下方「绑定示例」写 `@SET-SYMBOL %nmos_r` 等绑定。`%isrc` / `%cap` / `%vsrc_rail` 里的静态文字（`30 uA` / `1 pF` / `1.8 V`）是参考值，按当前电路改成对应显示值或删掉该 `@TEXT` 行。

```text
// %nmos_r = @DEFINE-SYMBOL(box=[-4,-4,3,4]) {
//   (2,4) @PIN(terminal=1); (-4,0) @PIN(terminal=2); (2,-4) @PIN(terminal=3); (2,0) @PIN(terminal=4);
//   @LINE {(-4,0) (-1.1,0)}; @LINE {(-1.1,-2.2) (-1.1,2.2)}; @LINE {(-0.3,-2.4) (-0.3,2.4)};
//   @LINE {(2,4) (2,1.6) (-0.3,1.6)}; @LINE {(2,-4) (2,-1.6) (-0.3,-1.6)};
//   @LINE {(-0.3,0) (2,0)};
//   @LINE {(0.55,-1.1) (1.25,-1.6) (0.55,-2.1)};
//   ? @TEXT("${name}",key="name",halign="end") => @PLACE(-1.8,2.5);
//   (-1.8,-2.5) @TEXT("${w}/${l}",halign="end")
// };
// %nmos_l = @DEFINE-SYMBOL(box=[-3,-4,4,4]) {
//   (-2,4) @PIN(terminal=1); (4,0) @PIN(terminal=2); (-2,-4) @PIN(terminal=3); (-2,0) @PIN(terminal=4);
//   @LINE {(4,0) (1.1,0)}; @LINE {(1.1,-2.2) (1.1,2.2)}; @LINE {(0.3,-2.4) (0.3,2.4)};
//   @LINE {(-2,4) (-2,1.6) (0.3,1.6)}; @LINE {(-2,-4) (-2,-1.6) (0.3,-1.6)};
//   @LINE {(0.3,0) (-2,0)};
//   @LINE {(-0.55,-1.1) (-1.25,-1.6) (-0.55,-2.1)};
//   ? @TEXT("${name}",key="name") => @PLACE(1.8,2.5);
//   (1.8,-2.5) @TEXT("${w}/${l}")
// };
// %pmos_r = @DEFINE-SYMBOL(box=[-3,-4,4,4]) {
//   (-2,-4) @PIN(terminal=1); (4,0) @PIN(terminal=2); (-2,4) @PIN(terminal=3); (-2,0) @PIN(terminal=4);
//   @LINE {(4,0) (2.05,0)}; (1.55,0) @CIRCLE(radius=0.5);
//   @LINE {(1.05,-2.2) (1.05,2.2)}; @LINE {(0.3,-2.4) (0.3,2.4)};
//   @LINE {(-2,4) (-2,1.6) (0.3,1.6)}; @LINE {(-2,-4) (-2,-1.6) (0.3,-1.6)};
//   @LINE {(0.3,0) (-2,0)};
//   @LINE {(-1.1,2.1) (-0.4,1.6) (-1.1,1.1)};
//   ? @TEXT("${name}",key="name",halign="end") => @PLACE(-4.7,1.4);
//   (-4.7,-1.2) @TEXT("${w}/${l}",halign="end")
// };
// %pmos_l = @DEFINE-SYMBOL(box=[-4,-4,3,4]) {
//   (2,-4) @PIN(terminal=1); (-4,0) @PIN(terminal=2); (2,4) @PIN(terminal=3); (2,0) @PIN(terminal=4);
//   @LINE {(-4,0) (-2.05,0)}; (-1.55,0) @CIRCLE(radius=0.5);
//   @LINE {(-1.05,-2.2) (-1.05,2.2)}; @LINE {(-0.3,-2.4) (-0.3,2.4)};
//   @LINE {(2,4) (2,1.6) (-0.3,1.6)}; @LINE {(2,-4) (2,-1.6) (-0.3,-1.6)};
//   @LINE {(-0.3,0) (2,0)};
//   @LINE {(1.1,2.1) (0.4,1.6) (1.1,1.1)};
//   ? @TEXT("${name}",key="name") => @PLACE(4.7,1.4);
//   (4.7,-1.2) @TEXT("${w}/${l}")
// };
// %isrc = @DEFINE-SYMBOL(box=[-2,-4,2,4]) {
//   (0,4) @PIN(terminal=1); (0,-4) @PIN(terminal=2);
//   (0,0) @CIRCLE(radius=1.8); @LINE {(0,4) (0,1.8)}; @LINE {(0,-1.8) (0,-4)};
//   @LINE {(0,1.1) (0,-1.1)}; @LINE {(-0.55,-0.35) (0,-1.15) (0.55,-0.35)};
//   ? @TEXT("${name}",key="name",halign="end") => @PLACE(-2.5,0.9);
//   (-2.5,-0.9) @TEXT("30 uA",halign="end")
// };
// %cap = @DEFINE-SYMBOL(box=[-2,-4,2,4]) {
//   (0,4) @PIN(terminal=1); (0,-4) @PIN(terminal=2);
//   @LINE {(0,4) (0,0.4)}; @LINE {(-1.6,0.4) (1.6,0.4)};
//   @LINE {(-1.6,-0.4) (1.6,-0.4)}; @LINE {(0,-0.4) (0,-4)};
//   ? @TEXT("${name}",key="name") => @PLACE(2.3,0.9);
//   (2.3,-0.9) @TEXT("1 pF")
// };
// %vsrc_rail = @DEFINE-SYMBOL(box=[-2,-3,2,3]) {
//   (0,3) @PIN(terminal=1); (0,-3) @PIN(terminal=2);
//   (0,0) @CIRCLE(radius=1.45); @LINE {(0,3) (0,1.45)}; @LINE {(0,-1.45) (0,-3)};
//   @LINE {(-0.45,0.55) (0.45,0.55)}; @LINE {(0,0.1) (0,1.0)}; @LINE {(-0.45,-0.6) (0.45,-0.6)};
//   ? @TEXT("${name}",key="name",halign="end") => @PLACE(-2.1,0.7);
//   (-2.1,-0.7) @TEXT("1.8 V",halign="end")
// };
```

绑定示例（引脚端序 `d g s b` = `1 2 3 4`）：

```text
// #"M1" @SET-SYMBOL %nmos_r;
// #"M2" @SET-SYMBOL %nmos_l;
// #"M3" @SET-SYMBOL %pmos_r;
// #"M4" @SET-SYMBOL %pmos_l;
// #"IB" @SET-SYMBOL %isrc;
// #"CL" @SET-SYMBOL %cap;
// #"VDD" @SET-SYMBOL %vsrc_rail;
```
