---
name: spiceowl-analog-design-loop
description: End-to-end accelerated analog IC design loop SOP (1-step PDK probe, single-run multi-analysis iterations, parallel PVT batch_prepare/batch_dispatch signoff, and strict <=45s 3-step delivery without back-half bloat).
---

# SpiceOwl 模拟电路全流程提速与极速收尾 SOP（Analog Design Loop）

本技能用于约束从零搭建/优化模拟电路（OTA、Bandgap、LDO、Comparator、PLL、ADC 子模块等）到多工艺角签核与最终报告交付的**全流程节奏**，消除前半段试探报错与后半段冗长收尾（目标：收尾阶段 ≤ 45 秒、≤ 4 次工具调用）。

## 阶段一：环境与 PDK 1 步摸底（目标 ≤ 30 秒，≤ 2 次调用）

1. **先读上下文，不盲扫主机**：直接从 `[SPICEOWL_CTX]` 获取可用主机、空闲 CPU/RAM 与 FlexLM License；从 `[AInalog 工作台上下文]` 获知当前电路，**不重复跑** `spiceowl_scan_resources` / `spiceowl_probe_host`。
2. **PDK 路径与模型签名 1 次探清**：
   - 优先使用 `spiceowl_library_browse` 或 **1 条简洁 SSH 命令**查清 `cds.lib`、model `include` 路径、合法 `section=` 名与器件 `subckt` 端口/参数（`w`/`l`/`nf`/`m`）。
   - 避免在单行 SSH 里拼多层转义引号或用 `;` 串联可能失败的探路命令（若某探路子命令可能无输出，加 `|| true` 防止误报失败）。
3. **本地读波形优先用内置工具**：读取仿真结果优先调用零审批 `spiceowl_direct_read`（`waveform_index` / `waveform_query` / `waveform_measure`）与 `spiceowl_adctools`；PSF Binary 与 PSF ASCII（含 `tran`/`ac`/`stb`/`noise`/`dc`/`dcOp`/`dcOpInfo`）均已原生支持，无需手写正则解析器，也不要用缺包的系统裸 `python3` 盲测 `import spiceowl`。

## 阶段二：一版多测与精准迭代（R1 → R_final）

1. **独立新项目先 1 次 `new_project`**：需要从零建库/建电路时调用 `chipdock_workbench(operation="new_project")`，立刻核对 `render_receipt`（`error_count == 0` 且 `unplaced_instances == 0`），有语法错误立即修完再仿真。
2. **单次网表打包全套分析（避免拆多次跑）**：在同一份测试台网表中按需一次性放齐 `dcOp` + `dcOpInfo` + `stb`（或 `ac`）+ `noise` + `tran`，每次仿真 1 趟拿齐全部指标。
3. **优先使用 `output_format="psfbin"`**：体积更小、传输与索引更快，且天然覆盖全部分析域；无需为了对比格式再额外重跑一次相同网表。
4. **参数微调优先 `edit_design_vars`**：不改拓扑只调尺寸/偏置时调用 `chipdock_workbench(operation="edit_design_vars")`，保留原理图 `@RNL` 布局坐标并自动同步到仿真器；每轮迭代完成后调 1 次 `log_milestone` 记录大节点（写明未达标原因、修改内容与实测指标）。

## 阶段三：PVT / 工艺角并发批量签核（严禁串行干等！）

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
3. 若个别场景采用单次 `submit(netlist_edits=...)` 替换 Corner：一旦报错，直接读报错信息回显的 `Current include/section lines` 修正，不要盲目重试同一字符串。

## 阶段四：后半段 3 步极速收尾与交付（硬预算 ≤ 45 秒 / ≤ 4 次调用）

最终版设计与全部工艺角验收通过后，**立即停止探索，严格按以下 3 步交付**：

1. **工作台最终视图就位（0～2 次调用）**：
   - 保持当前最终原理图已在画布上（**严禁**来回 `switch_project` / `new_project` / `load_rnl` 折腾）；
   - 按需调用 1 次 `chipdock_workbench(operation="open_waveforms", arguments={"run_id": "<final_run_id>"})` 与 1 次 `set_dc_annotation(enabled=true, preset="compact", run_id="<final_run_id>")`。
2. **1 次零审批生成高质量 HTML 报告**：
   - 直接调用 `spiceowl_direct_control(operation="render_fast_report", ...)`（或 `render_fast_scope_report`），在内存直接组装参数并填齐 `spec_table`、`kpis`、`iterations`、`tables`、`dimensions` 与 2~5 张精选 `plots`（如 `stbSim.stb` 的 `db20(loopGain)`/`phase(loopGain)`、`noiseSim.noise` 的 `in` 对数噪声谱、局部放大的 `tranSim.tran.tran` 阶跃响应）；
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
