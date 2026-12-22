---
name: spiceowl-pvt-mc-signoff
description: Fast two-stage PVT & Monte Carlo signoff SOP: converge rapidly at TT first, then dispatch parallel PVT/MC corners via batch_prepare/batch_dispatch, push live multi-corner overlay waveforms to AInalog, and summarize worst-case corner margins.
---

# SpiceOwl 并发 PVT / 工艺角与 Monte Carlo 签核 SOP（PVT & MC Signoff）

本技能确保 Agent 在模拟电路设计中**先快后全**：既不在拓扑未收敛时浪费大量 Corner 仿真，也不在签核阶段串行一个个干等工艺角，而是**并发派发 + 实时叠加 PVT 波形 + 输出最差角余量矩阵**。

## 1. 两阶段节奏：TT 先收敛，再并发 PVT

1. **阶段 A（TT 快速迭代，单 run 打包全分析）**：
   - 拓扑调通、饱和裕度、带宽、增益、相位裕度、噪声先在标称 TT 条件下收口，并预留工艺角缓冲余量（建议：UGBW 留 +15%~25%、PM ≥ 60°、SAT 裕度 `|Vds|-|Vdsat| ≥ 40 mV`）。
   - **禁止**在 R1/R2 还没调通时就跑 5～27 个 PVT 角！
2. **阶段 B（并发 PVT / MC 签核）**：
   - TT 达标后，一次性用内置并发批量引擎跑齐目标角矩阵：
     - 快速 5 工艺角：`["tt", "ss", "ff", "sf", "fs"]` @ 标称 VDD & 27°C；
     - 完整 PVT：`process_corners` × `voltages`（如 `[0.9*VDD, VDD, 1.1*VDD]`）× `temperatures`（如 `[-40, 27, 125]`）；
     - 失配/良率：`kind="mc"`（按用户要求样本数）。

## 2. 3 步并发执行标准调用

### Step 1　准备批量矩阵（`batch_prepare`）

先核实授权、工况和并发预算。受管设计用 `read_state`、`workspace_status` 和目标 TB 的 `read_design` 检查磁盘版本。显式传入匹配的 `workspace_ref` 对象（根三项、工作区、分支、基线、修订和库设计哈希）。省略 `netlist_template` 与 `support_files`，确保活动 TB 与目标一致。核对各子任务冻结的依赖、配置与模型。批量报告不能直接代替受管 CI 证据。

以下模板示例仅用于独立项目。
```json
{
  "operation": "batch_prepare",
  "arguments": {
    "batch_id": "ota5t-pvt-r6",
    "netlist_template": "<最终 TT 网表（含 section=tt 或占位符）>",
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
> 仅独立项目若只需补跑少数独立角且直接用 `submit(netlist_edits=...)`：一旦 `find` 报错，立刻读错误回显的 `Current include/section lines` 精准修正，**绝不盲目重试同一错误字符串**。

### Step 2：并发派发与自动回收（`batch_dispatch` + `batch_report`）
- 调用 `spiceowl_direct_control(operation="batch_dispatch", arguments={"batch_id": "ota5t-pvt-r6", "limit": 5})` 一次并发启动（根据主机空闲核数与 License 余量控制并发度，避免打爆 License）。
- 等待任务完成并自动回收（必要时调用 `batch_refresh`），再用 1 次 `spiceowl_direct_read(operation="batch_report", arguments={"batch_id": "ota5t-pvt-r6"})` 拿齐全部角状态与 `run_id`。

### Step 3：实时把 PVT 多角叠加波形推给用户看！
- 拿到各角 `run_id` 后，**立刻调用 1 次零审批 `chipdock_workbench(operation="open_waveforms", ...)`**，传入 `runs` 数组把所有工艺角叠加到 AInalog 波形窗口（让用户亲眼看到 TT/SS/FF/SF/FS 曲线族和最差角余量！）：
  ```json
  {
    "operation": "open_waveforms",
    "arguments": {
      "mode": "debug",
      "title": "R6 PVT 五工艺角稳定性对比",
      "focus_reason": "正在核验 TT/SS/FF/SF/FS 五角环路增益与相位裕度，确认最差角全部达标",
      "dataset": "stbSim.stb",
      "x_scale": "log",
      "runs": [
        {"run_id": "<tt_run>", "label": "TT"},
        {"run_id": "<ss_run>", "label": "SS"},
        {"run_id": "<ff_run>", "label": "FF"},
        {"run_id": "<sf_run>", "label": "SF"},
        {"run_id": "<fs_run>", "label": "FS"}
      ],
      "strips": [
        {"title": "PVT 环路增益 (dB)", "signals": ["db20(loopGain)"], "ref_lines": [{"y": 0, "label": "0 dB"}]},
        {"title": "PVT 环路相位 (°)", "signals": ["phase(loopGain)"], "ref_lines": [{"y": 60, "label": "60° 目标"}]}
      ]
    }
  }
  ```

## 3. 最差角余量交付规范（Worst-Case Margin Matrix）

- **最差角不达标时的回退**：若某一角（常见 SS 低温下饱和裕度不足，或 FF 高温下电流/PM 越线）未达标，明确记录在 `log_milestone` 的 `reason_unmet`，针对性微调尺寸后再跑受影响角确认，直到全角通过。
- **报告中同时给出「PVT 对比表」+「PVT 叠加图」**：
  - 在 `render_fast_report` 或 `render_fast_scope_report` 的 `tables` 中放入完整的 Corner 对比表，并高亮**最差角（Worst-Case）与安全余量**；
  - 在 `plots` 中直接使用 `runs: [...]` 一键生成多角叠加 SVG 图（免手抽数组），并诚实说明本次已验证的 PVT 范围与未覆盖项（如电压/温度/MC/寄生）。
