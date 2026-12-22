---
name: chipdock-live-waveform-story
description: Real-time live waveform synchronization & final gallery curation SOP: dynamically push the exact waveform currently being debugged (STB PM, Noise PSD, zoomed TRAN step, PVT multi-corner overlay) onto AInalog's Waveforms panel during iterations, and curate 3-5 (hard max <=10, never hardcoded) final deliverable views at signoff.
---

# AInalog / ChipDock 实时调试波形同步与终版选图 SOP（Live Waveform Story）

按 `run_id` 对齐冻结设计与完整依赖、几何、端子和实例路径。共享 Cell 改动后重新核对。版本不匹配仍可查看历史波形，但不可用于当前探针、工作点回标或 CI 验收。

**核心理念：让用户在波形窗口实时看到 Agent 正在排查的真实物理波形，而不是只能干瞪眼看固定不变的几张旧图或纯文字总结！**

`chipdock_workbench(operation="open_waveforms", ...)` 是**零审批、毫秒级**的实时画布推送工具。它支持两种工作模式：
1. **调试聚焦模式（`mode="debug"`）**：设计迭代过程中，每次分析仿真问题或验证工艺角时，把**当下正在排查的那张波形**（带精确参考线与指标标注点）实时推到波形窗口；
2. **终版精选集模式（`mode="gallery"`）**：设计定型签核时，由 **Agent 自主判断哪些波形最重要（绝不写死固定套路）**，挂出最终精选的波形标签页，并与最终报告 `render_fast_report` 的选图遥相呼应。

---

## 1. 调试过程中：排查什么问题，就立刻展示什么波形（`mode="debug"`）

每当拿到一轮新的仿真结果并开始排查/评估时，**立刻调用 1 次 `open_waveforms(mode="debug", ...)`**，写清 `title` 与 `focus_reason`（会实时显示在波形窗口顶部状态条上）：

| 当前正在排查的问题 | 应该推到波形窗口的视图 | 关键参数与标注要点 |
|---|---|---|
| **相位裕度 PM 不够 / 带宽 UGBW 偏低 / 稳定性** | `stbSim.stb`（或 `acSim.ac`）环路波特图 | `signals: ["db20(loopGain)", "phase(loopGain)"]`（自动拆成上下/左右两轨！且默认自动标出 `A0`、`UGBW`、`PM` 与 `0 dB` 线）；可手动加 `ref_lines: [{"y": 60, "label": "60° 目标"}]` 和问题标注点 `markers` |
| **过冲 / 振铃 / 压摆率 SR / 建立时间慢** | `tranSim.tran.tran` 局部放大阶跃图 | **只放同量级信号**（如 `["vinp", "vout"]`，严禁混入 `vbias`/`vdd`），用 `x_min` / `x_max` 放大上升/下降沿，加 `v_lines` / `markers` 标出 `t_settle` 或过冲峰值 |
| **1/f 噪声或热噪底偏高** | `noiseSim.noise` 输入等效噪声谱 | `signals: ["in"]`、`x_scale: "log"`、`y_scale: "log"`（双对数），加 `v_lines`（如 `1 MHz`）与 `markers`（如 `2.76 nV/√Hz @1MHz`） |
| **直流工作点 / 饱和裕度 / ICMR 扫幅** | `dcSweep` 传输曲线 + 原理图 DC 标注 | 推送 `dcSweep` 曲线，同时调用 1 次 `set_dc_annotation(enabled=true, preset="compact", run_id=...)` 把各管 `Id/gm/Vdsat/ΔV` 标回原理图 |
| **正在检验 PVT / 多工艺角 / 版本对比** | **多 Run 叠加对比图（`runs: [...]`）** | 把 TT/SS/FF/SF/FS 或 R1 vs R6 的 `run_id` 放进 `runs`，后端自动拉取并同图叠画！ |
| **ADC 频谱 / FFT / 蒙特卡洛统计** | 自定义实测数组（`series: [...]`） | 直接传真实 `x`/`y` 数组（如 FFT dBc 频谱），配合 `markers` 标出基波与最大杂散 SFDR |

### 1.1 调试示例 A：PM 偏低，实时推 STB 波特图（自动或手动标出 PM）
```json
{
  "operation": "open_waveforms",
  "arguments": {
    "mode": "debug",
    "run_id": "ota5t-174810",
    "title": "R2 稳定性排查：PM 偏低 (59.6°)",
    "focus_reason": "R2 实测相位裕度 59.6° < 60° 目标，正在检查 STB 环路极点位置并缩短镜像管 L",
    "dataset": "stbSim.stb",
    "x_scale": "log",
    "strips": [
      {
        "title": "环路增益幅度 (dB)",
        "signals": ["db20(loopGain)"],
        "ref_lines": [{"y": 0, "label": "0 dB", "color": "#64748b"}],
        "v_lines": [{"x": 5.45e8, "label": "UGBW 545 MHz", "color": "#0f7a54"}],
        "markers": [{"x": 5.45e8, "y": 0, "label": "UGBW = 545 MHz", "color": "#0f7a54"}]
      },
      {
        "title": "环路相位 (°)",
        "signals": ["phase(loopGain)"],
        "ref_lines": [{"y": 60, "label": "PM 60° 目标", "color": "#b45309"}],
        "markers": [{"x": 5.45e8, "y": 59.6, "label": "PM = 59.6° (偏低)", "color": "#dc2626"}]
      }
    ]
  }
}
```
> **极简速写**：若赶时间，直接传 `{"mode": "debug", "run_id": "ota5t-174810", "title": "R2 PM 排查", "focus_reason": "...", "dataset": "stbSim.stb", "signals": ["db20(loopGain)", "phase(loopGain)"]}`，后端会**自动拆成幅频 + 相频双轨**并**自动从实测曲线计算标注 `A0`、`UGBW` 与 `PM`**！

### 1.2 调试示例 B：检验 PVT，实时推五工艺角叠加图
```json
{
  "operation": "open_waveforms",
  "arguments": {
    "mode": "debug",
    "title": "R6 PVT 五角验证：环路增益与相位",
    "focus_reason": "正在横向对比 TT/SS/FF/SF/FS 五工艺角带宽与相位裕度余量",
    "dataset": "stbSim.stb",
    "x_scale": "log",
    "runs": [
      {"run_id": "ota5t-tt", "label": "TT (27°C)"},
      {"run_id": "ota5t-ss", "label": "SS (27°C)"},
      {"run_id": "ota5t-ff", "label": "FF (27°C)"},
      {"run_id": "ota5t-sf", "label": "SF (27°C)"},
      {"run_id": "ota5t-fs", "label": "FS (27°C)"}
    ],
    "strips": [
      {"title": "PVT 环路增益 (dB)", "signals": ["db20(loopGain)"], "ref_lines": [{"y": 0, "label": "0 dB"}]},
      {"title": "PVT 环路相位 (°)", "signals": ["phase(loopGain)"], "ref_lines": [{"y": 60, "label": "60° 目标"}]}
    ]
  }
}
```

---

## 2. 终版签核：由 Agent 自主策展最终波形集（绝不写死，硬上限 ≤ 10）

最终设计和验证收口时，**波形窗口的最终视图与 HTML 报告的选图都由 Agent 按当前电路实际指标自主决定，绝不套死固定模板**：

1. **数量预算铁律**：
   - **普通小/中型模块**（如 5T-OTA、Bandgap、LDO、Comparator）：推荐 **3～5 组**最核心、最能证明达标与余量的视图；
   - **复杂多域/全 PVT 签核项目**：最多可放至 **6～10 组**；
   - **严格上限 ≤ 10 组**（`open_waveforms(mode="gallery")` 与 `render_fast_report(plots=...)` 均强制截断在 10 组以内，避免信息过载）。
2. **选图原则（由电路目标驱动，不凑数）**：
   - 只放与用户需求、关键折衷或 PVT 边界直接相关的波形；
   - 严禁把无意义的恒定电源/偏置节点单独占满版面；
   - 同类视图合并在一张多轨或多角叠加图里（例如把 5 个角的 STB 叠在同一视图，而不是占 5 个重复标签页）。
3. **1 次调用挂出终版精选集（`mode="gallery"`）**：
   ```json
   {
     "operation": "open_waveforms",
     "arguments": {
       "mode": "gallery",
       "run_id": "<final_tt_run_id>",
       "title": "T28 五管 OTA 终版精选波形（R6 · 5 组）",
       "focus_reason": "硬指标与五工艺角全部签核通过，精选稳定性、PVT、噪声与阶跃建立关键证据",
       "specs": [
         {"label": "A0", "value": "42.8 dB", "target": "> 10 dB", "pass": true},
         {"label": "UGBW", "value": "452 MHz", "target": "> 100 MHz", "pass": true},
         {"label": "PM", "value": "61.0°", "target": "≥ 60°", "pass": true},
         {"label": "Itotal", "value": "0.70 mA", "target": "< 1.0 mA", "pass": true}
       ],
       "views": [
         {"id": "stb_bode", "label": "STB 稳定性", "dataset": "stbSim.stb", "signals": ["db20(loopGain)", "phase(loopGain)"]},
         {"id": "pvt_bode", "label": "PVT 五角对比", "dataset": "stbSim.stb", "runs": [{"run_id": "<tt>", "label": "TT"}, {"run_id": "<ss>", "label": "SS"}, {"run_id": "<ff>", "label": "FF"}], "signals": ["db20(loopGain)", "phase(loopGain)"]},
         {"id": "noise_psd", "label": "输入噪声谱", "dataset": "noiseSim.noise", "signals": ["in"], "x_scale": "log", "y_scale": "log"},
         {"id": "tran_edge", "label": "阶跃建立细节", "dataset": "tranSim.tran.tran", "signals": ["vinp", "vout"], "x_min": 14e-9, "x_max": 24e-9}
       ]
     }
   }
   ```
4. **随时兼容原始信号探索**：用户在波形窗口顶部点击「全部原始信号」即可随时切回该 `run_id` 的完整原始信号目录与原理图点击探针，亦可一键返回 AI 聚焦视图。

---

## 3. 丝滑体验 checklist

- **节制高频刷屏**：每轮迭代或切换排查焦点时推送 1 次即可（不要在同一秒连续推 5 次无变化的波形）。
- **字段容错**：`ref_lines`/`hlines`、`v_lines`/`vlines`、`markers`/`annotations` 均互为别名兼容。
- **不编造标注坐标**：所有 `markers` / `v_lines` / `specs` 数值必须来自当轮真实仿真测量值。
