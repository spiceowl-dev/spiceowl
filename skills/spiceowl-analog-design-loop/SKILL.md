---
name: spiceowl-analog-design-loop
description: End-to-end accelerated analog IC design loop SOP (1-step PDK probe, single-run multi-analysis iterations, parallel PVT batch_prepare/batch_dispatch signoff, and strict <=45s 3-step delivery without back-half bloat).
---

# SpiceOwl 模拟电路全流程提速与极速收尾 SOP（Analog Design Loop）

本技能用于约束从零搭建/优化模拟电路（OTA、Bandgap、LDO、Comparator、PLL、ADC 子模块等）到多工艺角签核与最终报告交付的**全流程节奏**，消除前半段试探报错与后半段冗长收尾（目标：收尾阶段 ≤ 45 秒、≤ 4 次工具调用）。

## 阶段一：环境与 PDK 1 步摸底（目标 ≤ 30 秒，≤ 2 次调用）

1. **先读上下文，不盲扫主机**：直接从 `[SPICEOWL_CTX]` 获取可用主机、空闲 CPU/RAM 与 FlexLM License；从 `[AInalog 工作台上下文]` 获知当前电路，**不重复跑** `spiceowl_scan_resources` / `spiceowl_probe_host`。
2. **PDK 画像卡先查缓存再探路（`spiceowl-pdk-profile-cache`）**：
   - 优先检查本机状态目录 `~/.local/state/spiceowl/pdk_profiles/` 是否已有该主机与工艺的画像卡（仓外保存，严禁入 Git）；命中即可跳过 40～60 秒重复摸底。
   - 未命中时用 `spiceowl_library_browse` 或 **1 条简洁 SSH 命令**探清 `cds.lib`、model `include` 路径、合法 `section=` 名与器件参数/bin 边界并缓存（易空命令加 `|| true` 防止误报失败）。
3. **标准化模板 + 原生波形工具（`spiceowl-analog-measure-templates`）**：
   - OTA/Bandgap/LDO/Comparator/ADC 前端优先按模板打包分析，读取仿真结果优先调用零审批 `spiceowl_direct_read`（`waveform_index` / `waveform_query` / `waveform_measure`）与 `spiceowl_adctools`；PSF Binary 与 PSF ASCII（含 `tran`/`ac`/`stb`/`noise`/`dc`/`dcOp`/`dcOpInfo`）均已原生支持，无需手写正则解析器，也不要用缺包的系统裸 `python3` 盲测 `import spiceowl`。

## 阶段二：一版多测、实时波形同步与精准迭代（R1 → R_final）

1. **独立新项目先 1 次 `new_project`**：需要从零建库/建电路时调用 `chipdock_workbench(operation="new_project")`，立刻核对 `render_receipt`（`error_count == 0` 且 `unplaced_instances == 0`），有语法错误立即修完再仿真。
2. **单次网表打包全套分析（避免拆多次跑）**：在同一份测试台网表中按需一次性放齐 `dcOp` + `dcOpInfo` + `stb`（或 `ac`）+ `noise` + `tran`，每次仿真 1 趟拿齐全部指标。
3. **优先使用 `output_format="psfbin"`**：体积更小、传输与索引更快，且天然覆盖全部分析域；无需为了对比格式再额外重跑一次相同网表。
4. **排查什么就同步展示什么波形（`chipdock-live-waveform-story`）**：
   - 每轮仿真拿到瓶颈后，调用 1 次零审批 `chipdock_workbench(operation="open_waveforms", arguments={"mode": "debug", ...})` 把**当下正在排查的波形**实时推给用户（例如 PM 不足推 `stbSim.stb` 的 `db20(loopGain)`/`phase(loopGain)` 并标出 `PM`；噪声高推 `noiseSim.noise` 双对数谱；过冲/建立慢推局部放大 `tranSim.tran.tran`），让用户与 Agent 所见完全同步！
5. **TB 写成 CI + 每版改电路自动提 PR + 退化可控回档（`spiceowl-circuit-vcs-ci`）**：
   - 首版 TB 与目标规格确定后，调用 1 次 `chipdock_workbench(operation="save_tb_ci", ...)` 将 TB 与硬指标固化为可执行 **Testbench CI**（自动生成 GitHub Actions YAML）；
   - 参数微调优先 `edit_design_vars`（保留 `@RNL` 布局坐标）；**每轮电路改动与仿真验收后，调用 `log_milestone(..., submit_pr=true)` 或 `submit_pr`**，复用大节点版本与描述提交 1 条带红绿 Diff 与自动 CI 验收结果的 Pull Request；
   - 若某轮修改导致指标严重退化或用户要求回退，直接调用 `chipdock_workbench(operation="rollback_version", arguments={"target": "v1"})` 瞬间非破坏性回档至最佳基线版本！

## 阶段三：PVT / 工艺角并发批量签核（`spiceowl-pvt-mc-signoff`）

当 TT 尺寸已定型、需要验证多工艺角（如 TT/SS/FF/SF/FS）或电压/温度矩阵时，**优先使用 SpiceOwl 内置并发批量引擎**，避免串行逐个 `submit` 等待：

1. **1 次准备并发矩阵**（`spiceowl_direct_control(operation="batch_prepare", ...)`）：
   ```json
   {
     "operation": "batch_prepare",
     "arguments": {
       "batch_id": "ota5t-pvt-r6",
       "netlist_template": "<带占位符或基础网表>",
       "kind": "pvt",
       "process_corners": ["tt", "ss", "ff", "sf", "fs"],
       "voltages": [0.9],
       "temperatures": [27],
       "max_concurrency": 4,
       "host_id": "<空闲主机>",
       "simulator": "spectre",
       "output_format": "psfbin"
     }
   }
   ```
2. **并发派发并汇总**：调 `batch_dispatch(batch_id="...", limit=5)` 并发启动，待自动回收或 `batch_refresh` 完成后，用 `spiceowl_direct_read(operation="batch_report", arguments={"batch_id": "..."})` 一次拿齐全部角结果。
3. **立刻推送 PVT 多角叠加波形**：用 `chipdock_workbench(operation="open_waveforms", arguments={"mode": "debug", "title": "PVT 多角验证", "runs": [...], "dataset": "stbSim.stb", "signals": ["db20(loopGain)", "phase(loopGain)"]})` 将多角曲线叠加到波形窗让用户直观查看最差角余量！
4. 若个别场景采用单次 `submit(netlist_edits=...)` 替换 Corner：一旦报错，直接读报错信息回显的 `Current include/section lines` 修正，不要盲目重试同一字符串。

## 阶段四：后半段 3 步极速收尾与交付（硬预算 ≤ 45 秒 / ≤ 4 次调用）

最终版设计与全部工艺角验收通过后，**立即停止探索，严格按以下 3 步交付**：

1. **工作台终版精选波形与 DC 标注就位（1～2 次调用）**：
   - 保持当前最终原理图已在画布上（**严禁**来回 `switch_project` / `new_project` / `load_rnl` 折腾）；
   - 调用 1 次 `chipdock_workbench(operation="open_waveforms", arguments={"mode": "gallery", "run_id": "<final_run_id>", "title": "...", "specs": [...], "views": [...]})` 由 Agent 自主策展最终展示的波形集（**不写死，普通小电路一般 3～5 组，硬上限 ≤ 10 组**）；按需调用 1 次 `set_dc_annotation(enabled=true, preset="compact", run_id="<final_run_id>")`。
2. **1 次零审批生成高质量 HTML 报告**：
   - 直接调用 `spiceowl_direct_control(operation="render_fast_report", ...)`（或 `render_fast_scope_report`），在内存直接组装参数并填齐 `spec_table`、`kpis`、`iterations`、`tables`、`dimensions` 与由 Agent 自主精选的 `plots`（一般 3～5 张，最多 ≤ 10 张；原生支持 `stb`/`noise`/`tran` 与多角 `runs` 叠加）；
   - 检查返回的 `plot_manifest` / `sections_included` / `warnings`，仅在确有曲线缺失或显示不佳时最多精修 1 次。
3. **记录终站并给出简洁中文交付**：
   - 调用 1 次 `chipdock_workbench(operation="log_milestone", ...)` 记录最终签核站；
   - 回复用户：简洁指标表 + 迭代亮点 + 验证边界 + 工具返回的 **`markdown_link`**（网页 1 键可点开）。

### 后半段五大严禁（直接省掉 4～6 分钟无用功！）

- **严禁阅读工具源码**：禁止用 `rg` / `sed` / `cat` 去读 SpiceOwl 或 AInalog 的源码文件查函数签名——所有接口均已在工具 schema 与 Skill 文档中给出。
- **严禁多余的二进制 vs ASCII 交叉重跑校验**：不要在主仿真已通过后，再手写脚本把同一电路分别按 ASCII 和 Binary 逐点比对一遍。
- **严禁手写 Python 绘制静态原理图 `<svg>`**：AInalog 画布已经渲染了可交互的真实 RNL 原理图，无需再用 Python 拼数百行静态 SVG 原理图。
- **严禁「先落盘 JSON 再 `ls` 再打印」的仪式步骤**：直接把结构化 dict 传给 `render_fast_report` 即可，不要先写 `report_payload.json` / `build_report.py` 再反复 `ls` 和 `print`。
- **严禁未经要求做额外打包上传**：除非用户明确要求，不要额外撰写 `README.md` / `report_skill.md`、打 `.zip` 校验包或 `scp` 上传备份到远端服务器。
