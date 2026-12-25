---
name: spiceowl-analog-design-loop
description: Iterate analog IC designs on referenced library Cells, verify frozen TB runs and deliver traceable results.
---

# 模拟电路设计与验证

受管 PDK / 标准单元先按 chipdock-rnl-design 的流程，用 find_symbol、inspect_symbol 核实指定 OA 库的身份、端序与几何，register_model_symbols 显式登记。首次布局前逐个 .scs 入口 sync_pdk_symbols，检查回执并回读源文件，按 bounding_box、引脚 xy 和朝向走线。不要推测映射或覆盖现有布局。

先区分受管工作树、独立工程和历史运行。确认用户授权的修改范围、仿真预算和目标，按需加载对应技能。

## 阶段一：环境与 PDK 1 步摸底（目标 ≤ 30 秒，≤ 2 次调用）

1. 有工作台或仿真快照时先复用，否则查 `read_state` 和 `spiceowl_list_hosts`。
2. 在有授权且具备相应文件工具时使用 `spiceowl-pdk-profile-cache`。否则通过已注册工具核对可用模型，记录缺失项。
   - 可复用本机私有画像卡筛选候选，按目标主机核验实际绑定。核对每个实例的电气 master 和端序。
   - 未命中时用 `spiceowl_library_browse` 或 **1 条简洁 SSH 命令**探清 `cds.lib`、model `include` 路径、合法 `section=` 名与器件参数/bin 边界并缓存（易空命令加 `|| true` 防止误报失败）。
3. **标准化模板 + 原生波形工具（`spiceowl-analog-measure-templates`）**：
   - OTA/Bandgap/LDO/Comparator/ADC 前端优先按模板打包分析，读取仿真结果优先调用零审批 `spiceowl_direct_read`（`waveform_index` / `waveform_query` / `waveform_measure`）与 `spiceowl_adctools`；PSF Binary 与 PSF ASCII（含 `tran`/`ac`/`stb`/`noise`/`dc`/`dcOp`/`dcOpInfo`）均已原生支持，无需手写正则解析器，也不要用缺包的系统裸 `python3` 盲测 `import spiceowl`。

## 阶段二：一版多测、实时波形同步与精准迭代（R1 → R_final）

1. 受管工程先用 `read_state`、`workspace_status` 和 `read_design` 确认根与共享子 Cell。每层直接 include 独立定义。新建独立草稿才用 `new_project`。保留已有布局，交付时逐层检查 `check_delivery` 和可读性。
2. **单次网表打包全套分析（避免拆多次跑）**：在同一份测试台网表中按需一次性放齐 `dcOp` + `dcOpInfo` + `stb`（或 `ac`）+ `noise` + `tran`，每次仿真 1 趟拿齐全部指标。
3. **优先使用 `output_format="psfbin"`**：体积更小、传输与索引更快，且天然覆盖全部分析域；无需为了对比格式再额外重跑一次相同网表。
4. **排查什么就同步展示什么波形（`chipdock-live-waveform-story`）**：
   - 每轮仿真拿到瓶颈后，调用 1 次零审批 `chipdock_workbench(operation="open_waveforms", arguments={"mode": "debug", ...})` 把**当下正在排查的波形**实时推给用户（例如 PM 不足推 `stbSim.stb` 的 `db20(loopGain)`/`phase(loopGain)` 并标出 `PM`；噪声高推 `noiseSim.noise` 双对数谱；过冲/建立慢推局部放大 `tranSim.tran.tran`），让用户与 Agent 所见完全同步！
5. **工作树、验证与版本**（`spiceowl-circuit-vcs-ci`）
   - 用活动 `read_source` 原文双哈希和目标执行 `edit_design_vars` 或 `load_rnl`。跨文件修改用 `apply_changes` 和磁盘哈希。核对共享定义、全体父层和 `impact` 列出的待验证 TB。
   - 按 `spiceowl-sim-submit` 核对当前 TB 的 `workspace_ref`，获授权后运行磁盘草稿。按 `run_id` 核实冻结输入、量测定义与工况，调用 `run_tb_ci` 关联有效证据。不要沿用历史分数。
   - 按需 `log_milestone` 记录进度。仅按授权 `commit_preview` 后 `commit`，再按需 `submit_pr` 评审。回档先 `restore_preview`，核对影响后 `restore` 到工作树。编辑、提交和创建本地评审都不自动启动仿真。

## 阶段三：PVT / 工艺角并发批量签核（`spiceowl-pvt-mc-signoff`）

当 TT 尺寸已定型、需要验证多工艺角（如 TT/SS/FF/SF/FS）或电压/温度矩阵时，**优先使用 SpiceOwl 内置并发批量引擎**，避免串行逐个 `submit` 等待：

1. 仅在获准的工况和预算内执行。受管 TB 在下例中以实际 `workspace_ref` 对象替换整个 `netlist_template` 字段，不传源码或依赖覆盖。以下模板仅用于独立项目。

   **准备并发矩阵**（`spiceowl_direct_control(operation="batch_prepare", ...)`）：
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
4. 工况变化后核对冻结输入与模型绑定。受管库先把修改应用到工作树，提交仿真时省略源码覆盖。

## 阶段四　结果与交付

确认库入口可读、画布与磁盘对应，分别列出写盘路径、实际提交、受影响 TB、已验证范围和待验证项。运行中的历史版本与当前工作树分开报告。

1. **工作台终版精选波形与 DC 标注就位（1～2 次调用）**：
   - 保持当前最终原理图已在画布上（**严禁**来回 `switch_project` / `new_project` / `load_rnl` 折腾）；
   - 调用 1 次 `chipdock_workbench(operation="open_waveforms", arguments={"mode": "gallery", "run_id": "<final_run_id>", "title": "...", "specs": [...], "views": [...]})` 由 Agent 自主策展最终展示的波形集（**不写死，普通小电路一般 3～5 组，硬上限 ≤ 10 组**）；按需调用 1 次 `set_dc_annotation(enabled=true, preset="compact", run_id="<final_run_id>")`。
2. **1 次零审批生成高质量 HTML 报告**：
   - 直接调用 `spiceowl_direct_control(operation="render_fast_report", ...)`（或 `render_fast_scope_report`），在内存直接组装参数并填齐 `spec_table`、`kpis`、`iterations`、`tables`、`dimensions` 与由 Agent 自主精选的 `plots`（一般 3～5 张，最多 ≤ 10 张；原生支持 `stb`/`noise`/`tran` 与多角 `runs` 叠加）；
   - 检查返回的 `plot_manifest` / `sections_included` / `warnings`，仅在确有曲线缺失或显示不佳时最多精修 1 次。
3. **记录终站并给出简洁中文交付**：
   - 按需用 `log_milestone` 记录实测结果和对应 `run_id`。里程碑不产生 Git 提交或验证证据。
   - 回复用户：简洁指标表 + 迭代亮点 + 验证边界 + 工具返回的 **`markdown_link`**（网页 1 键可点开）。

### 后半段五大严禁（直接省掉 4～6 分钟无用功！）

- **严禁阅读工具源码**：禁止用 `rg` / `sed` / `cat` 去读 SpiceOwl 或 AInalog 的源码文件查函数签名——所有接口均已在工具 schema 与 Skill 文档中给出。
- **严禁多余的二进制 vs ASCII 交叉重跑校验**：不要在主仿真已通过后，再手写脚本把同一电路分别按 ASCII 和 Binary 逐点比对一遍。
- **严禁手写 Python 绘制静态原理图 `<svg>`**：AInalog 画布已经渲染了可交互的真实 RNL 原理图，无需再用 Python 拼数百行静态 SVG 原理图。
- **严禁「先落盘 JSON 再 `ls` 再打印」的仪式步骤**：直接把结构化 dict 传给 `render_fast_report` 即可，不要先写 `report_payload.json` / `build_report.py` 再反复 `ls` 和 `print`。
- **严禁未经要求做额外打包上传**：除非用户明确要求，不要额外撰写 `README.md` / `report_skill.md`、打 `.zip` 校验包或 `scp` 上传备份到远端服务器。
