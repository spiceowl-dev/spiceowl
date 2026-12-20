---
name: spiceowl-circuit-vcs-ci
description: Circuit Version Control, Testbench-as-CI, Milestone Pull Request, and Instant Agent Rollback SOP for AInalog/ChipDock + SpiceOwl (turn every TB & spec sheet into executable Testbench CI, submit a milestone-labeled PR on every circuit revision, run CI gates per iteration, and support instant non-destructive rollback by human or Agent).
---

# AInalog / SpiceOwl 电路版本管理、Testbench CI 与一键回档 SOP

本技能将 **Testbench CI（把测试台写成自动化验收 CI）**、**按 AI 协同大节点自动提交 Pull Request** 与 **人类 / Agent 双向可控版本回档** 固化为模拟/混合信号电路设计中的标准工程流程，彻底告别“改着改着找不到上一版好电路、指标退化回不去、TB 无法自动化门禁验收”的痛点。

## 1. 标准设计闭环中的 4 个必做节点（全部零审批，1 步直达）

### 节点 A：首版 Testbench 搭完立刻写成 Testbench CI（`save_tb_ci`）
只要确定了设计规格（如 `A0 >= 45 dB`、`UGBW >= 300 MHz`、`PM >= 60°`、`Itotal <= 1 mA`）并完成首版测试台网表，**立刻调 1 次 `save_tb_ci`** 将该 TB 固化为当前单元的可执行 Testbench CI（同时自动生成可落库 GitHub 的 `.github/workflows/testbench-ci-<cell>.yml`）：

```json
{
  "operation": "save_tb_ci",
  "arguments": {
    "name": "T28 5T-OTA 稳定性与带宽回归 CI",
    "enabled": true,
    "simulator": "spectre",
    "analyses": ["dcOp", "stb", "noise", "tran"],
    "corners": ["TT", "SS", "FF"],
    "specs": [
      {"metric": "A0", "label": "低频环路增益", "op": ">=", "target": 40, "unit": "dB"},
      {"metric": "UGBW", "label": "单位增益带宽", "op": ">=", "target": 300, "unit": "MHz"},
      {"metric": "PM", "label": "相位裕度", "op": ">=", "target": 60, "unit": "deg"},
      {"metric": "Itotal", "label": "总电源电流", "op": "<=", "target": 1.0, "unit": "mA"}
    ]
  }
}
```
- 省略 `tb_netlist` 时自动捕获当前工作台已同步的完整 TB 网表；需要独立 TB 网表时可显式传 `tb_netlist` / `tb_cell` / `tb_file`。

### 节点 B：每次修改电路并验收，必须提交 1 次与大节点同名的 Pull Request（`submit_pr`）
每完成一版电路改动（`v1`、`v2`、`v3`…），**直接复用 `log_milestone` 的大节点版本号、标题、未达标原因、修改内容与实测指标**提交 1 条真实可 diff、可回档的 Pull Request（亦可在 `log_milestone` 中直接传 `"submit_pr": true` 一键联动）：

```json
{
  "operation": "submit_pr",
  "arguments": {
    "version": "v2",
    "title": "增大输入对与尾电流提升带宽与相位裕度",
    "labels": ["v2", "pass", "sizing"],
    "reason_unmet": "v1 实测 UGBW=210 MHz 低于 300 MHz 目标",
    "circuit_changes": "W1: 40u->80u, W5: 48u->96u, WB: 6u->12u",
    "metrics": {"A0": "43.5 dB", "UGBW": "360.8 MHz", "PM": "62.1°", "Itotal": "0.527 mA"},
    "run_id": "<run_id>"
  }
}
```
- `submit_pr` 会自动保存当前完整网表 + `@RNL` 原理图坐标快照、计算与上一版的红绿 Unified Diff、自动触发本单元 Testbench CI 逐项验收并在版本管理「提交 / PR」页实时亮出 `CI PASS / CI FAIL` 徽标。

### 节点 C：每轮仿真完成跑 1 次 Testbench CI 门禁验收（`run_tb_ci`）
当某轮仿真或 PVT 角跑完后，如未在 `submit_pr` 时一并验收，调用 1 次 `run_tb_ci` 把真实测量结果写入 CI 记录并更新对应 PR 状态：

```json
{
  "operation": "run_tb_ci",
  "arguments": {
    "run_id": "<run_id>",
    "corner": "TT",
    "metrics": {"A0": "43.5 dB", "UGBW": "360.8 MHz", "PM": "62.1°", "Itotal": "0.527 mA"},
    "pr_number": 2
  }
}
```
- 新仿真通过 `spiceowl_direct_control` 显式提交，采集后再用同一 run_id 验收。`submit_pr` 保存本地版本和 PR 记录，不能据此宣称远程 PR 已发布。

### 节点 D：指标退化或用户要求回退时，直接控制版本回档（`list_versions` + `rollback_version`）
- **场景 1（用户显式要求）**：用户说“回档到 v1”、“退回上一版”、“恢复到 PR #2 的电路”时，先按需调 `list_versions` 确认版本号，再 1 次调用 `rollback_version`：
  ```json
  {
    "operation": "rollback_version",
    "arguments": {
      "target": "v1",
      "reason": "按用户要求回档至 v1 基准尺寸"
    }
  }
  ```
- **场景 2（Agent 自主防退化回档）**：当某一轮拓扑/尺寸改动导致相位裕度崩溃、器件大面积退出饱和区或关键指标明显恶化且不如上一版时，**主动回档到上一个最佳版本（`v_best`）再换方向探索**，不要在坏拓扑上盲目叠补丁！
- **非破坏性回档**：每次 `rollback_version` 会自动把目标快照还原到 AInalog 实时原理图画布与 SpiceOwl 工作区，并在历史记录中追加一条 `rb-<version>` 记录，**不会删除任何旧版本**，随时可再次前进或切换。

## 2. 纪律红线

1. **大节点与 PR 标题/标签保持一致**：`submit_pr` 的 `version` 与 `title` 必须直接复用同一轮 `log_milestone` 的大节点描述，保证「悬浮列车轨迹」与「版本管理 → 提交 / PR」一一对应、可读性极强。
2. **绝不伪造 CI 指标**：传给 `save_tb_ci` / `run_tb_ci` / `submit_pr` 的 `metrics` 必须 100% 来自真实仿真测量输出，未测指标留空让 CI 如实标为 `missing`。
3. **回档后务必确认 `render_receipt`**：调用 `rollback_version` 后检查返回结果里的 `restored_version` 与 `render_receipt`，确认画布已完成还原再继续下一步仿真或汇报用户。
