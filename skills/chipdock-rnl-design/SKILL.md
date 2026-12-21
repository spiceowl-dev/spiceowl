---
name: chipdock-rnl-design
description: Design and verify an analog circuit in AInalog, from lightweight semantic netlists through simulation to readable RNL delivery.
---

# AInalog 电路设计与交付

## Step 1　确认当前设计

先用已有工作台摘要，缺失时调用 `chipdock_workbench(operation="read_state", arguments={})`。主机快照仅在部分入口出现。按照实际授权确认 PDK、模型、工艺角和验收指标。通用教学模型不能代替真实工艺。

## Step 2　迭代看电气，交付看图

- 新建项目用 `new_project`，以无布局走线的仿真网表迭代。可以在注释里用 `@TEXT` 注明职责、`@AS` 标识差分对与电流镜，无需逐轮绘图。已有电路保留人工坐标与走线，勿为简化上下文删除源记录。
- 只在第一次需要核实写法且当前上下文没有参考时调用 `spiceowl_direct_read(operation="skill", arguments={"name":"rnl-syntax"})`。同一会话复用，不随每次编辑、仿真或交付重读。
- 读取原文用 `read_source`，依赖清单传 `{"view":"manifest"}`。按 `next_offset` 和 `sha256` 续读。改变量用 `edit_design_vars` 并核对命中项，改拓扑用 `load_rnl` 的 `netlist_edits`。修正语法错误。草稿无位置的提示不阻止电气迭代。
- **交付电路前**，在最终电气版本上补全每层符号、坐标、朝向及走线。用 `load_rnl` 同步，检查 `check_delivery`、实际导出文件和画布。要求版本匹配、无编译错误、无遗漏实例、走线完整，检查镜像对称、标签遮挡及端序。保留电气行。没有画布或验证不全时如实标注，不能把自动预览或纯网表当作已验收的电路图。
- **统一符号风格铁律（默认 5T-OTA 外观）**：手写模拟原理图必须使用默认 5T-OTA 参考图那套自定义符号——NMOS 用 `%nmos_r` / `%nmos_l`，PMOS 用 `%pmos_r` / `%pmos_l`，电流源/电容/电源用 `%isrc` / `%cap` / `%vsrc_rail`。做法：把**附录 A** 的 `@DEFINE_SYMBOL` 定义原样放进 `// @RNL { ... }` 块开头，再对每个器件写 `@SET-SYMBOL %nmos_r` 等绑定。**不要用 RNL 标准库的 `$NMOS_4TERM` / `$PMOS_4TERM` / `$NMOS` / `$PMOS` 画手写模拟电路**，只有用户明确要求标准库符号或导入大型外部纯网表时才使用标准库符号。

## Step 3：按规范配置测试台并一键提交仿真
- **模拟电路测试台铁律（避免“假波形”）**：
  - **运放/OTA 瞬态阶跃（TRAN）必须接闭环负反馈（如单位增益跟随器）**，并设置合理 `maxstep`（例如 `tranSim tran stop=120n maxstep=0.2n`），才能观测真实大信号压摆（SR）与闭环建立过冲；**严禁对高增益开环运放施加窄脉冲当作瞬态阶跃**（开环时间常数 $\tau_{\text{OL}}=1/(2\pi f_{-3\text{dB}})$ 极大，只会走出锯齿积分斜坡）。
  - **同一原理图兼顾闭环 DC/TRAN 与开环稳定度（Cadence Spectre 黄金标准 `stb` + `iprobe`）**：在单位增益负反馈环路串入 `IP0 (vout vinn) iprobe`，同时跑 `dcOp dc`、`dcOpInfo info what=oppoint where=rawfile`、`tranSim tran stop=120n maxstep=0.2n` 与 `stbSim stb probe=IP0 start=10 stop=1G dec=40`（一次给出精确闭环偏置、真实压摆/建立阶跃波形与完整开环环路增益 $A_0$/UGBW/PM；如需闭环频响可再加 `acSim ac start=10 stop=1G dec=40`）。ngspice 下则可用双实例测试台（开环 AC + 闭环 TRAN）或 `Rfb ... ac=1T`。
  - **一次带齐分析语句**：Spectre 建议同时包含 `dcOp dc`、`dcOpInfo info what=oppoint where=rawfile`、`acSim ac start=10 stop=1G dec=40`、`tranSim tran stop=120n maxstep=0.2n`。
- 确认电气网表、环境与授权后，先调用 1 次 `chipdock_workbench(operation="log_milestone", arguments={"version": "v1", "title": "<本轮版本主题>", "status": "in_progress", "reason_unmet": "<若为迭代：上一版未达标指标及原因>", "circuit_changes": "<本轮新建或修改的拓扑/器件尺寸>", "steps": ["确认网表编译零错误", "提交仿真"]})` 登记当前大节点，再调用 `spiceowl_direct_control(operation="submit", arguments={"host_id": "<host_id>", "simulator": "spectre" | "ngspice", "cpus": 2, "memory_gib": 4, "output_format": "psfbin"})`（省略 `netlist_text` 会自动复用 Step 2 最新网表与 Project/TB 归档元数据）。

## Step 4：更新迭代大节点 + 自动出可点开 HTML 报告 + 波形加载 + 开启 DC 工作点回标
- 仿真完成并采集结果后：
  1. 调 1 次 `chipdock_workbench(operation="log_milestone", arguments={"version": "v1", "title": "<本轮版本主题>", "status": "pass" | "fail", "reason_unmet": "<未达标项及原因，全部达标可写全项达标>", "circuit_changes": "<本版电路要点>", "metrics": {"Gain": "...", "UGBW": "...", "PM": "..."}, "run_id": "<run_id>"})` 写回本轮实测验收结果；若需下一轮改版则按 `v2` / `v3` 继续登记；
  2. 按 `spiceowl-sim-report-fast` 调 1 次 `spiceowl_direct_control(operation="render_fast_report", ...)`（多角对比用 `render_fast_scope_report`）归档自包含交互式 HTML 报告，**并在最终回复中贴出工具返回的 `markdown_link`**（如还写了额外专项报告，一律输出为自包含 `.html` 并附上 Markdown 链接，确保网页端一键点开预览）；
  3. 调用 `chipdock_workbench(operation="open_waveforms", arguments={"run_id": "<run_id>"})` 在工作台波形面板加载实测 TRAN/AC 曲线；
  4. 若含 `dcOp`/`dcOpInfo` 结果，调用 `chipdock_workbench(operation="set_dc_annotation", arguments={"enabled": true, "preset": "compact"})` 在原理图上点亮 Virtuoso 风格 DC 节点电压与晶体管工作区标注。

---

## 附录 A：默认 5T-OTA 风格符号定义（原样写入 `// @RNL {` 块开头）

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
