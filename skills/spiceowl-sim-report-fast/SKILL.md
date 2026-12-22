---
name: spiceowl-sim-report-fast
description: High-craft fast simulation & design report SOP: assemble publication-grade, spec-complete, offline HTML+SVG reports with Spec Compliance Matrix, Design Iteration Journey, clean Bode/Noise/Step plots, engineering tables, honest 5D status, and 1-round quality self-check & refinement.
---

# SpiceOwl 高质量快速仿真与设计报告 SOP（Fast Mode · 精炼完整版）

按 `run_id` 核对冻结根和完整依赖、配置、模型与量测。`base_commit` 只是基线，标明未提交改动。汇总区分设计版本，历史结果不能证明当前工作树已通过 CI。

本技能是 SpiceOwl / AInalog 默认的**快速高质量仿真与电路设计报告流程**，覆盖 **单次仿真（Single Run）**、**多轮迭代电路设计交付**、**Testbench / Corner 汇总（Testbench Rollup）** 与 **项目汇总（Project Rollup）**。

SpiceOwl 内置确定性 SVG 绘图引擎（原生支持线性/对数频率轴、`db20(X)` / `phase(X)` / `mag(X)` / `A - B` / `(A + B)/2` / `A / B` 表达式、自定义实测曲线 `series`、参考线与交越点标注）以及出版级零外链 HTML 模板。**Agent 的核心价值是做好电路工程归纳、指标逐项核对、清晰选图与一次快速自检精修**，而非把时间耗在手写 CSS 上。

## 1. 质量红线与合理自由度

1. **逐项回应用户全部指标（零遗漏）**：
   - 用户提出过的每一项硬指标与关注点（如增益、带宽/UGBW、相位裕度、功耗/电流、噪声、建立时间/过冲、工艺角 TT/SS/FF、管子饱和区等），**都必须进入 `spec_table`（指标核对表）与 `kpis`（带 `spec` 和 `margin`）**。
   - 若某项用户指标尚未仿真或超出当前测试台范围，必须明确列出并标注 `未测 / N/A` 及原因，绝不回避或默默略过。
2. **波形图由 Agent 自主判断精选（绝不写死，按物理意义分组，上限 ≤ 10 张）**：
   - **选图自由度与数量预算**：最终报告放哪些波形、放几张图，**完全由 Agent 根据当前电路类型、用户指标与实际排查重点自主决定（不套固定模板）**——一般小/中型电路精选 **3～5 张**最关键的证据图即可，复杂多域/全 PVT 签核最多不超过 **10 张**（超出 10 张将被自动截断）。
   - **禁止把恒定偏置/电源轨（如 `vbias`、`vdd`、`vcm`）与小信号瞬态阶跃（如 `vinp`/`vout`）混在同一张图里**，避免纵轴被拉宽、压扁过冲与建立细节。
   - **禁止把全部图位浪费在内部偏置节点而忽略最核心的分析域**：例如运放/放大器/滤波器设计，优先展示 **对数频率轴波特图**（`db20(loopGain)` + `phase(loopGain)` 或 `db20(vout / vinp)`，引擎自动标注 `0 dB` 与 `UGBW`）、**局部放大后的瞬态阶跃建立图**（善用 `x_min` / `x_max` 放大上升/下降沿），以及 **噪声频谱 / PVT 多角叠加图（直接传 `plots[].runs` 数组自动叠画）**。
   - **自由补充非索引曲线与派生图**：若某关键数据需特殊派生（如 FFT 频谱、蒙特卡洛分布、跨迭代自定义指标曲线等），**鼓励**通过 `plots[].series` 直接传入真实数值数组绘制高清交互 SVG（支持 `x_scale: "log"` / `y_scale: "log"`），或在有 Python 权限时用轻量脚本计算/绘制高分图并通过 `images`（`data:image/png;base64,...`）嵌入。
3. **凡经历多轮迭代优化，必须讲清中间迭代历程（`iterations`）**：
   - 使用 `iterations` 清晰呈现 `v1 → v2 → ... → 最终签核`：每一轮说明**未达标指标/瓶颈（`bottleneck`）→ 电路拓扑或器件尺寸修改（`changes`）→ 实测指标变化（`metrics`）→ 结论/是否采纳**（含对失败或剔除 run 的诚实说明）。
   - 配合 `tables` 附上 **器件尺寸表**、**MOS 直流工作点与饱和裕度表**、**多工艺角（TT/SS/FF）对比表**等关键工程表格。
4. **五维验证状态必须如实填写（告别一排 `unknown`）**：
   - 主动填写 `dimensions`（`execution` / `measurement` / `performance` / `operating` / `dependencies`），每项给出准确状态与一句简明依据；确实未开展的验证项（如 SOA、Monte Carlo、版图寄生）写清 `未测（范围外）` 与边界说明。
5. **赋予 Agent 自检与精修自由度（推荐 1 次快速复检，不做浏览器截屏）**：
   - **默认复用内置模板引擎**（免手写大段 HTML/CSS/JS），也**不启动浏览器/Playwright 截屏**；
   - 但在调用 `render_fast_report` / `render_fast_scope_report` 后，**务必检查工具返回的 `plot_manifest`、`sections_included` 与 `warnings`**（必要时可回读 `markdown` 或检查曲线范围）：
     - 核对：用户关心的所有指标是否都已回应？有没有某张图提取失败、信号量级不匹配或时间窗未放大？有没有漏掉波特图/噪声图/迭代历程/器件表？
     - 若发现任何不满意之处，**允许自由调整参数（重新分组 `plots`、设置 `x_min`/`x_max` 放大边沿、补充 `series`/`images`、完善 `spec_table`/`iterations`/`tables`/`dimensions`）后再次覆盖调用（1~2 次精修即可）**；
     - 若用户明确需要高度自由的多栏定制排版或交互组件，可直接切入 `spiceowl-sim-report` 深度创作模式并用 `save_ai_report` / `save_scope_report` 落盘。
6. **数据真实性铁律永不放松**：
   - 一切数值、曲线、工作区、工艺角结论必须来自真实仿真/测量输出，严禁编造或脑补。
7. **后半段极速收尾纪律（目标 ≤ 45 秒出稿）**：
   - 直接在工具参数中组装 dict 调用 `render_fast_report` / `render_fast_scope_report`：**禁止**先落盘 `report_payload.json` / `build_report.py` 再 `ls`/打印，**禁止** `rg`/`sed` 读 SpiceOwl 源码，**禁止**手写 Python 拼静态原理图 `<svg>`，**禁止**额外重跑「二进制 vs ASCII 交叉校验」脚本，也**禁止**在用户未要求时写 `README.md` / 打 `.zip` / `scp` 上传。
   - 现 PSF Binary 与 PSF ASCII 均原生支持 `stb`（`db20(loopGain)`/`phase(loopGain)`）与 `noise`（`in`/`out`/`M1:fn` 等），可直接通过 `plots[].dataset` 绘制，无需自己写正则提取曲线。

## 2. 标准 3 步高质量出稿流程

### 第 1 步：汇总真实证据与用户需求清单（0~2 次只读调用）
- 列出用户提出的所有指标要求与验证维度，核对真实仿真结果、波形索引（`waveform_index`）及迭代/Corner 实测指标。
- 规划由 Agent 自主决定的精选图表（小电路推荐 **3～5 张**，复杂签核最多 **≤ 10 张**，每张图只放同物理量、同量级信号）。

### 第 2 步：1 次零审批调用组装完整 HTML 报告
- 单次设计/验证报告调用 `spiceowl_direct_control(operation="render_fast_report", ...)`；
- 多任务 / Corner / TB / Project 综合报告调用 `spiceowl_direct_control(operation="render_fast_scope_report", ...)`；
- 推荐完整填齐以下结构化字段（全为可选，按任务实际提供）：
  - `title`：清晰中文工程标题；
  - `summary`：2~4 句总领结论（工艺/条件、硬指标是否全部达标、关键亮点与验证边界）；
  - `highlights`：3~6 条高信息密度工程要点；
  - `kpis`：4~6 张核心指标卡片（每张带 `label`、`value`、`spec`、`margin`、`status`: `pass|warn|fail|info`）；
  - `spec_table`：**设计需求与实测核对表**（`metric`、`target`、`measured`、`margin`、`status`、`note`）——逐一回应用户提出的每个指标；
  - `plots`：由 Agent 自主精选的交互 SVG 图表（一般 3～5 张，硬上限 ≤ 10 张）：
    - 仿真数据集绘图：`{"title": "...", "dataset": "stbSim.stb", "signals": ["db20(loopGain)"], "x_scale": "log", "hlines": [...], "vlines": [...]}`；
    - 多工艺角 / PVT / 迭代直接叠加：`{"title": "PVT 五角环路增益对比", "runs": [{"run_id": "<tt>", "label": "TT"}, {"run_id": "<ss>", "label": "SS"}, {"run_id": "<ff>", "label": "FF"}], "dataset": "stbSim.stb", "signals": ["db20(loopGain)"], "x_scale": "log"}`；
    - 瞬态局部放大：`{"title": "阶跃上升沿建立细节", "dataset": "tranSim.tran.tran", "signals": ["vinp", "vout"], "x_min": 14e-9, "x_max": 22e-9}`；
    - 自定义实测曲线（如 FFT、MC 分布）：`{"title": "输入等效噪声谱 (TT)", "series": [{"name": "TT 噪声", "x": [...], "y": [...], "unit": "nV/√Hz"}], "x_label": "freq", "x_unit": "Hz", "x_scale": "log", "y_scale": "log"}`；
  - `iterations`：**设计迭代优化历程**（`version`、`title`、`run_id`、`bottleneck`、`changes`、`metrics`、`status`、`note`）；
  - `tables`：**工程明细表数组**（如器件尺寸表、MOS 直流工作点与饱和裕度表、TT/SS/FF 工艺角对比表、噪声积分表），每表格式 `{"title": "...", "subtitle": "...", "columns": [...], "rows": [...], "note": "..."}`；
  - `sections`（可选）：深度文字分析小节 `[{"title": "拓扑与折衷分析", "body": "...", "bullets": [...]}]`；
  - `dimensions`：**五维验证状态** `{"execution": {"status": "pass", "label": "正常收敛", "detail": "..."}, "measurement": {...}, "performance": {...}, "operating": {...}, "dependencies": {...}}`；
  - `notes`：验证范围边界、已知限制与下一步建议（支持字符串数组 `list[str]` 或字符串）；
  - `images`（可选）：特殊派生图 `[{"title": "...", "data_uri": "data:image/png;base64,...", "caption": "..."}]`。

### 第 3 步：检查返回自检清单并交付可点击链接
- 检查返回值中的 `plot_manifest`、`sections_included` 与 `warnings`：
  - 若某张图失败（`ok: false`）、纵轴被无关信号拉偏、或遗漏了用户要求的关键指标/迭代记录，立即微调参数重新调用覆盖生成。
- **网页端一键可打开交付铁律**：最终回复用户时，**务必贴出工具返回的 `markdown_link`**（如 `[T28 五管 OTA 最终设计验证报告](http://127.0.0.1:8765/api/direct/...)`）；若同时在项目目录另存了独立报告，也必须写成零外链自包含 `.html` 并用 `[报告名](/绝对路径/report.html)` 链接给出。

## 3. 高质量零审批 JSON 调用示例（OTA 完整设计交付）

```json
{
  "operation": "render_fast_report",
  "arguments": {
    "run_id": "<final_run_id>",
    "title": "T28 五管 OTA 设计优化与最终验证报告（R5）",
    "summary": "在 T28 0.9 V、27°C、VCM=0.65 V、CL=1 pF 条件下完成 5 轮尺寸迭代，最终版 R5 测得低频环路增益 43.45 dB、单位增益带宽 360.8 MHz、相位裕度 62.1°、总电源电流 0.527 mA，全部硬指标余量充足；TT/SS/FF 三角下 6 只 MOS 全部处于饱和区。",
    "highlights": [
      "硬指标全面达标：A0 = 43.45 dB (>10 dB)、UGBW = 360.8 MHz (>100 MHz)、Itotal = 0.527 mA (<1 mA)",
      "稳定性与噪声兼顾：相位裕度 62.10°，1 MHz 输入等效噪声 3.316 nV/√Hz，1 kHz–1 MHz 积分噪声 5.19 µVrms",
      "五轮迭代排除尾电流管线性区与 PDK finger-width 越界，最终在 TT/SS/FF 三角全部保持饱和（最小 Vds-Vdsat = 25.9 mV）"
    ],
    "kpis": [
      {"label": "单位增益带宽 UGBW", "value": "360.8 MHz", "spec": "> 100 MHz", "margin": "+260.8 MHz", "status": "pass"},
      {"label": "低频环路增益 A0", "value": "43.45 dB", "spec": "> 10 dB", "margin": "+33.45 dB", "status": "pass"},
      {"label": "总电源电流（含偏置）", "value": "0.527 mA", "spec": "< 1.0 mA", "margin": "-47.3%", "status": "pass"},
      {"label": "相位裕度 PM", "value": "62.10°", "spec": "> 60° (建议)", "margin": "+2.10°", "status": "pass"},
      {"label": "输入噪声 @1 MHz", "value": "3.316 nV/√Hz", "spec": "越低越佳", "note": "1k–1MHz 积分 5.19 µVrms", "status": "info"},
      {"label": "MOS 饱和工作区", "value": "6 / 6 SAT", "spec": "全部 SAT", "margin": "min ΔV=25.9 mV", "status": "pass"}
    ],
    "spec_table": [
      {"metric": "低频开环/环路增益 A0", "target": "> 10 dB", "measured": "43.45 dB (TT)", "margin": "+33.45 dB", "status": "pass", "note": "SS 44.32 dB / FF 42.78 dB"},
      {"metric": "单位增益带宽 UGBW", "target": "> 100 MHz", "measured": "360.8 MHz (TT)", "margin": "+260.8 MHz", "status": "pass", "note": "SS 358.6 MHz / FF 363.5 MHz"},
      {"metric": "总电源电流 Itotal", "target": "< 1.0 mA", "measured": "0.527 mA (TT)", "margin": "47.3% 余量", "status": "pass", "note": "含 M1–M5 与 Mb/IB 偏置支路"},
      {"metric": "相位裕度 PM", "target": "≥ 60°（工程目标）", "measured": "62.10° (TT)", "margin": "+2.10°", "status": "pass", "note": "三工艺角均 > 62°"},
      {"metric": "1% 闭环建立时间", "target": "快速无振铃", "measured": "2.24 / 2.30 ns", "margin": "—", "status": "pass", "note": "0.625→0.675 V 阶跃，微弱过冲"},
      {"metric": "输入等效噪声", "target": "低噪优化", "measured": "3.32 nV/√Hz @1MHz", "margin": "—", "status": "info", "note": "1 kHz 处 51.54 nV/√Hz（加大 L 降 1/f 噪声）"}
    ],
    "plots": [
      {"title": "STB 环路增益波特图 · 幅度 (dB)", "dataset": "stbSim.stb", "signals": ["db20(loopGain)"], "x_scale": "log"},
      {"title": "STB 环路增益波特图 · 相位 (°)", "dataset": "stbSim.stb", "signals": ["phase(loopGain)"], "x_scale": "log", "hlines": [{"y": 60, "label": "60° 目标线", "color": "#0f766e"}]},
      {"title": "单位增益闭环阶跃响应（上升沿局部放大）", "dataset": "tranSim.tran.tran", "signals": ["vinp", "vout"], "x_min": 14e-9, "x_max": 24e-9, "caption": "仅展示输入与输出（已剥离无关直流偏置轨），清晰呈现 2.24 ns 建立与过冲形态"},
      {"title": "全时段输入/输出瞬态验证", "dataset": "tranSim.tran.tran", "signals": ["vinp", "vout"]}
    ],
    "iterations": [
      {
        "version": "R1",
        "title": "初始基准五管 OTA",
        "run_id": "ota5t_tb-151412",
        "bottleneck": "尾电流管 M5 落入线性区（LIN），且短沟道导致 1/f 噪声与沟道调制偏高",
        "changes": "搭建对称五管核 M1–M5 + 偏置镜 Mb（IB=60 µA），初始短沟道尺寸验证闭环连通性",
        "metrics": {"A0": "33.5 dB", "UGBW": "573 MHz", "Itotal": "0.469 mA", "SAT": "5/6 (M5 LIN)"},
        "status": "fail"
      },
      {
        "version": "R3",
        "title": "拉大沟道长度 L 降噪并扩宽 M5 恢复饱和",
        "run_id": "ota5t_tb-151803",
        "bottleneck": "单指宽度超过 T28 PDK bin 上限，Spectre 报错拒跑",
        "changes": "将单指宽度拆分为合法多指（W/finger = 1.5 µm / 2.0 µm），保持总宽不变且不放宽模型检查",
        "status": "fail",
        "note": "已修复多指参数后进入 R4/R5"
      },
      {
        "version": "R5 (Final)",
        "title": "三工艺角签核版（全部 SAT + 低噪达标）",
        "run_id": "ota5t_tb-152215",
        "changes": "最终定型 M1/M2=180µ/0.54µ (120f), M3/M4=120µ/0.72µ (80f), M5=288µ/0.30µ (144f), Mb=36µ/0.30µ (18f)",
        "metrics": {"A0": "43.45 dB", "UGBW": "360.8 MHz", "PM": "62.10°", "Itotal": "0.527 mA", "Noise@1M": "3.32 nV/√Hz"},
        "status": "pass"
      }
    ],
    "tables": [
      {
        "title": "最终器件尺寸清单（R5）",
        "rows": [
          {"器件": "M1, M2", "模型": "nch_lvt_mac", "总宽 W": "180 µm", "沟长 L": "540 nm", "Fingers": 120, "单指宽": "1.5 µm"},
          {"器件": "M3, M4", "模型": "pch_lvt_mac", "总宽 W": "120 µm", "沟长 L": "720 nm", "Fingers": 80, "单指宽": "1.5 µm"},
          {"器件": "M5", "模型": "nch_mac", "总宽 W": "288 µm", "沟长 L": "300 nm", "Fingers": 144, "单指宽": "2.0 µm"},
          {"器件": "Mb", "模型": "nch_mac", "总宽 W": "36 µm", "沟长 L": "300 nm", "Fingers": 18, "单指宽": "2.0 µm"}
        ]
      },
      {
        "title": "TT / SS / FF 三工艺角验证汇总",
        "rows": [
          {"Corner": "TT (27°C)", "A0 (dB)": 43.45, "UGBW (MHz)": 360.8, "PM (°)": 62.10, "Itotal (mA)": 0.527, "Noise@1M (nV/√Hz)": 3.32, "工作区": "SAT"},
          {"Corner": "SS (27°C)", "A0 (dB)": 44.32, "UGBW (MHz)": 358.6, "PM (°)": 62.17, "Itotal (mA)": 0.526, "Noise@1M (nV/√Hz)": 3.34, "工作区": "SAT"},
          {"Corner": "FF (27°C)", "A0 (dB)": 42.78, "UGBW (MHz)": 363.5, "PM (°)": 62.06, "Itotal (mA)": 0.529, "Noise@1M (nV/√Hz)": 3.30, "工作区": "SAT"}
        ]
      }
    ],
    "dimensions": {
      "execution": {"status": "pass", "label": "正常完成", "detail": "Spectre 21.1 退出码 0，0 errors / 0 warnings"},
      "measurement": {"status": "pass", "label": "实测有效", "detail": "STB 721 点、TRAN 2062 点与 ASCII 噪声数据交叉验证一致"},
      "performance": {"status": "pass", "label": "硬指标全部通过", "detail": "A0、UGBW、Itotal、PM 在 TT/SS/FF 三角全部达标"},
      "operating": {"status": "pass", "label": "DC 全饱和（未测 SOA）", "detail": "6 只 MOS 全部 region=2，最小 Vds-Vdsat=25.9 mV；未跑瞬态 SOA"},
      "dependencies": {"status": "info", "label": "部分记录", "detail": "已记录网表 SHA-256 与观测模型文件，未做全量 PDK 审计"}
    },
    "notes": [
      "本次验证范围为 TT/SS/FF @ 0.9 V、27°C、CL=1 pF；尚未覆盖全温度/电压 PVT、蒙特卡洛失配、版图 DRC/LVS 与提取寄生。",
      "理想偏置电流源 IB=60 µA 的实际电路实现及其噪声贡献不在本测试台范围内，建议下阶段联调带隙/偏置产生电路。"
    ]
  }
}
```

## 4. 何时切换到深度创作模式（`spiceowl-sim-report`）

当用户明确要求**自定义复杂多栏交互版式、专题物理推导、多维 PVT 热力图或深度交互控件**时，切换到 `spiceowl-sim-report` 技能规范，可复用 `from spiceowl.report_builder import render_waveform_svg, wrap_editorial_html` 加速构建，并通过 `save_ai_report` / `save_scope_report` 落盘。
