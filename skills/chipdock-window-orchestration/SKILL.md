---
name: chipdock-window-orchestration
description: Stage-aware Dockview window orchestration SOP for ChipDock Agents: inspect open/closed panels, dynamically open/close/focus/maximize/restore/reset workspace windows (schematic, simulation, waveforms, veriloga, versions, ai) as the design workflow progresses, while respecting users who already keep all panels open.
---

# ChipDock 工作台动态窗口调度指南（Window Orchestration SOP）

当用户在 **ChipDock 网页工作台**协作设计电路，且工作台一开始并非全开（例如初始只留着 `ai` 面板，原理图/仿真/波形面板都关闭），或者用户明确要求整理/开关/切换工作台窗口布局时，严格通过 **1 次零审批调用** `chipdock_workbench(operation="manage_panels", arguments={...})` 按工作流阶段灵活调度窗口。

## 1. 先判当前窗口态（0 次额外调用）

- 直接读取消息头 `[ChipDock 工作台上下文]` 中的 **`当前窗口状态：已打开 [...]；已关闭核心窗口 [...]`**（需要途中复查时再调 `chipdock_workbench(operation="read_state", arguments={})` 查看 `panels`）。
- 可调度的停靠窗口 ID：`schematic`（原理图）、`simulation`（仿真）、`waveforms`（波形）、`ai`（AI 对话）、`veriloga`（Verilog-A 源码）、`versions`（版本管理）；另可弹出 `library_manager` / `import_local` / `import_ssh`。

## 2. 两条黄金调度原则

1. **原则 A — 尊重全开/自定义布局，不打扰**：
   - 若核心窗口（`schematic`、`simulation`、`waveforms`、`ai`）**原本就全都开着**，推进流程时**不要擅自替用户关闭**任何已打开窗口（除非用户明确要求关闭、精简或切某个预设布局），只需正常执行任务或聚焦目标窗口即可。
2. **原则 B — 极简起点按阶段渐进调度（空白项目黄金编排）**：
   - 若一开始只有部分窗口打开（典型如只开了 `ai`，`schematic` / `simulation` / `waveforms` 均关闭），或用户要求精简界面按阶段自动开关窗，则**每一阶段只展示当前决策真正需要的窗口，切换阶段时主动关闭上一阶段不再需要的窗口**，让有效画面始终最大化：

| 当前工作流阶段 | 建议调用（1 次零审批） | 界面效果（Dockview 自动就近停靠） |
|---|---|---|
| **阶段 0：纯方案讨论 / 规格澄清 / PDK 检索** | 无需打开额外窗口（若需收拢一切回到纯对话起点：`"preset": "chat_only"`） | 仅保留宽屏 `ai` 对话与协同轨迹，绝不提前弹出空白原理图、空仿真或空波形 |
| **阶段 1：新建空白项目 / 搭对称原理图 / 调尺寸** | `new_project` 自动展开原理图，或显式 `{"preset": "schematic"}`（即 `open: ["schematic"]`, `focus: "schematic"`） | `schematic` 在 `ai` 左侧自动占满 ~73% 全高画布，直到 `render_receipt` 确认 `error_count == 0` 前不打开仿真/波形 |
| **阶段 2：选机 / 提交仿真 / 多轮 DC 迭代调优** | `{"preset": "simulate", "spiceowl_page": "direct"}`（查服务器池用 `"hosts"`，查汇总用 `"overview"`） | `simulation` 自动停靠在 `ai` 上方右侧列跟踪实跑任务；左侧保持全高原理图，配合 DC 工作点回标一目了然发现 `LIN/SUB` 管子并快速迭代 |
| **阶段 3：仿真收敛验收 / 看 TRAN & STB 波形与全饱和 DC 卡片** | `{"preset": "analyze"}`（等同 `open: ["schematic", "waveforms"]`, `close: ["simulation"]`, `focus: "waveforms"`），随后调用 `open_waveforms` + `set_dc_annotation` | **主动关掉已完成的仿真列表**，左侧 60%/40% 上下呈现「原理图 + 波形」联动探针，右侧留满高 `ai` |
| **阶段 3b：全屏细看波形 / 大图检查** | `{"preset": "waveforms"}` 或 `{"maximize": "waveforms"}` / `{"maximize": "schematic"}`；看毕用 `{"restore": true}` 还原 | 聚焦单一大图检查，随后一键还原 |
| **阶段 4：查阅 Verilog-A 源码或版本历史** | 打开 `{"open": ["veriloga"], "focus": "veriloga"}` 或 `{"open": ["versions"], "focus": "versions"}`；看完后 `{"close": ["veriloga"]}` 收起 | 自动与原理图/仿真合并为标签页，用完即关 |
| **一键恢复经典 4 窗默认布局** | `{"reset_layout": true}` 或 `{"preset": "full"}` | 恢复 `schematic` + `waveforms` + `simulation` + `ai` 标准 2×2 平衡布局 |

## 3. 参数速查（`chipdock_workbench(operation="manage_panels", ...)`）

所有字段均为可选（至少传 1 项），可在 **单次调用中组合**，避免连续多次调用引起画面闪烁：

```json
{
  "operation": "manage_panels",
  "arguments": {
    "preset": "chat_only | schematic | simulate | analyze | waveforms | full",
    "open": ["schematic", "waveforms"],
    "close": ["simulation"],
    "focus": "waveforms",
    "spiceowl_page": "connect | hosts | direct | overview",
    "maximize": "schematic",
    "restore": true,
    "reset_layout": false
  }
}
```

- **`spiceowl_page` 合法枚举**：仅支持 `"connect"`、`"hosts"`（服务器资源池）、`"direct"`（仿真任务/历史列表，提交和追踪任务首选）、`"overview"`（总览与报告）。严禁传入非法别名（如 `"runs"`）。
- **核对回执**：调用后检查返回结果里的 `panels`（`open` / `visible` / `closed` / `active`），确认窗口切换已在真实浏览器工作台生效。

## 4. 安全与体验铁律

1. **绝不擅自关闭 `ai` 窗口**：用户正通过 AI 面板与你对话，服务端默认拒绝关闭 `ai`；**只有**当用户明确要求“把 AI 窗口也关掉/隐藏”时，才可显式传 `"close": ["ai"], "allow_close_ai": true`。
2. **多窗编排合并为 1 次调用**：同时打开 A、关闭 B、聚焦 C 时，必须在同一次 `manage_panels` 调用里给出，严禁拆成多次工具调用。
3. **配合业务操作减少冗余**：`new_project` / `load_rnl` 会自动显示原理图、`open_waveforms` 会自动显示波形；但当需要**关闭不再需要的旧窗口**（例如仿真完毕关闭 `simulation` 切入 `analyze`）、**提前收拢为 `chat_only`**、**最大化/还原**或**恢复默认布局**时，主动调用 `manage_panels`。
4. **严禁用 Shell 操控窗口**：浏览器 Dockview 状态只能由 `chipdock_workbench` 实时控制。
