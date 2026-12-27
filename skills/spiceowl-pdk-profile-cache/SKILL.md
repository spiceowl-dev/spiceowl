---
name: spiceowl-pdk-profile-cache
description: Reuse private PDK discovery profiles, distinguishing versioned model declarations from verified host bindings.
---

# SpiceOwl 本地 PDK 画像卡缓存 SOP（PDK Profile Cache）

受管 PDK / 标准单元先按 chipdock-rnl-design 的流程，用 find_symbol、inspect_symbol 核实指定 OA 库的身份、端序与几何，直接编辑 library.json 中的 model_bindings 显式登记。首次布局前逐个 .scs 入口 sync_pdk_symbols，检查回执并回读源文件，按 bounding_box、引脚 xy 和朝向走线。不要推测映射或覆盖现有布局。

在多轮或跨电路的模拟 IC 设计任务中，重复通过 SSH `find` / `ls` / `grep` 翻找同一台服务器上的 PDK 模型库、Corner 名称与 MOS 尺寸 bin 边界，往往会消耗 40～60 秒甚至触发报错。本技能定义一套**零提交、纯本机状态目录**的 PDK 画像卡复用流程。

受管库的 `library.json` 可版本化 `model_bindings` 逻辑声明，按实际 master 核对类型、库、section、端口数及指纹。检查 `read_design` 的 `model_status` 和目标主机私有绑定回执。画像卡用于查找候选。声明未验证、缺失或歧义时不得声称已绑定或自行改用理想器件。主机路径、受许可文件和私有回执只留本机私密环境。

## 1. 隐私与仓外存储铁律

- **严禁将私密 PDK 路径、模型文件或工艺参数写入任何 Git 仓库**（包括项目代码、README、提交记录）。
- 所有画像卡只允许保存在本机私密状态目录：
  `~/.local/state/spiceowl/pdk_profiles/<host_id>__<pdk_slug>.json`
- 画像卡仅作为**实测加速索引**，绝不允许凭空编造未观测过的路径、Corner 或器件名。

## 2. 1 步先查缓存，命中即省 60 秒

仅在具备相应文件和主机权限时执行下述步骤。safe 模式只使用已提供的 PDK 查询和库工具，缺少来源则标记未知。

在启动新电路前，先读取目标设计的实际网表与依赖。`[SPICEOWL_CTX]` 中的入口片段可能省略子层模型。

1. **先查本机画像卡**（若有本机读文件权限，只需 1 秒）：
   - 检查 `~/.local/state/spiceowl/pdk_profiles/` 下是否存在当前 `host_id` + 目标工艺关键字（如 `t28`、`n40`、`gf22`、`sky130`）对应的 `.json`；
   - 若命中且 `verified_at` 较新，可复用其候选模型与参数范围。按目标主机及工况核对声明和私有验证回执，不能用缓存替代绑定验证。
2. **未命中时：1 条简洁命令探清全部信息并落盘**：
   - 使用 `spiceowl_library_browse` 或 **1 条无多层嵌套转义的 SSH 探测命令**，一次性收集：
     - `include` 模型入口路径与常用 `section=`（如 `tt` / `ss` / `ff` / `sf` / `fs`）；
     - 核心器件名（标准/低/高 Vt NMOS/PMOS、电阻、电容、`*_mac` 子电路）；
     - 器件参数签名（`w` / `l` / `nf` / `m`、单指宽度 `wf` 上下限与最小 `l`）；
     - 典型电源电压 `nominal_vdd` 与参考仿真环境脚本。
   - 探测完立刻将**真实观测到的字段**写入 `~/.local/state/spiceowl/pdk_profiles/<host_id>__<pdk_slug>.json` 供后续电路直接秒用。

## 3. 画像卡推荐 JSON 结构（精简紧凑）

```json
{
  "schema": "spiceowl.pdk-profile.v1",
  "host_id": "eda-node-01",
  "pdk_name": "t28_hpc_plus_ull",
  "verified_at": "2026-12-04T02:00:00Z",
  "nominal_vdd": 0.9,
  "model_includes": [
    {"path": "/observed/path/to/toplevel.scs", "sections": ["tt", "ss", "ff", "sf", "fs"]}
  ],
  "devices": {
    "nmos_lvt": {"model": "nch_lvt_mac", "params": ["w", "l", "nf", "m"], "wf_min_um": 0.1, "wf_max_um": 2.0, "l_min_um": 0.03},
    "pmos_lvt": {"model": "pch_lvt_mac", "params": ["w", "l", "nf", "m"], "wf_min_um": 0.1, "wf_max_um": 2.0, "l_min_um": 0.03},
    "nmos_svt": {"model": "nch_mac", "params": ["w", "l", "nf", "m"], "wf_min_um": 0.1, "wf_max_um": 2.0, "l_min_um": 0.03}
  },
  "notes": "Single-finger width above 2um triggers model bin error; split via nf."
}
```

## 4. 失效与纠错规则

- 若仿真报 `Cannot open include file`、`Unknown section` 或 `model bin out of range`：
  - 先核实运行冻结输入和目标主机，按授权修复绑定或源码，重新核验后才更新私有画像卡。
- 独立远端导入可核对 Maestro 与网表 include。受管库以当前工作树、目标主机验证和实际冻结输入为准。
