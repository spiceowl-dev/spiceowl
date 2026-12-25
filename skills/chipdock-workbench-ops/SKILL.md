---
name: chipdock-workbench-ops
description: Use chipdock_workbench to inspect managed roots, edit referenced Cells with the right hashes, and control panels and waveforms.
---

## 受管工作树

- `read_state` 核对 `active_circuit.workspace_ref`，`workspace_status` 查分支与变更。按 `library_id`、`cell_id`、`view_id` 调用 `read_design` 读取完整磁盘草稿。读取不会切换画布。画布未绑定目标时，用规范库入口打开并重新核对，或直接执行库操作。
- 活动画布用 `read_source`，省略 `library_id`。用 `view=manifest` 查依赖，`view=summary` 按完整实例路径下钻，再用同一目标读取 `view=raw`。摘要的哈希只适用于摘要。将原文返回的 `file`、`sha256` 和 `design_sha256` 与修改参数一起传给 `load_rnl` 或 `edit_design_vars`。禁止用 `clean` 重建受管层级。
- 带 `library_id` 和 `cell_id` 的 `read_source` 读取规范库文件，配合 `read_design` 的库身份执行 `apply_changes`。画布入口投影会重定位 include，不能混用两套哈希。修改共享定义只写一次，核对 `written_to_disk` 或事务回执、磁盘回读、`impact` 和最新画布。冲突时先刷新并合并。
- 每次应用保存到磁盘。提交、评审、CI 和恢复见 `spiceowl-circuit-vcs-ci`。仅获授权后执行。`new_project` 是独立草稿。

# 工作台操作

受管 PDK / 标准单元先按 chipdock-rnl-design 的流程，用 find_symbol、inspect_symbol 核实指定 OA 库的身份、端序与几何，register_model_symbols 显式登记。首次布局前逐个 .scs 入口 sync_pdk_symbols，检查回执并回读源文件，按 bounding_box、引脚 xy 和朝向走线。不要推测映射或覆盖现有布局。

使用 `chipdock_workbench`，始终传入 `operation` 和 `arguments`。缺少参数信息时用 `{"operation":"help","arguments":{"name":"load_rnl"}}`。工作台名称也可能显示为 ChipDock。

|目的|操作与 arguments 示例|
|---|---|
|核对工程和窗口|`read_state` 加 `{}`，查看摘要、当前哈希、诊断、窗口和可选项目|
|查当前源码|`read_source` 加 `{}`。`{"view":"manifest"}` 列依赖和父层，`{"view":"summary","instance_path":["XA","XC"]}` 查本层。按 `file`、`cell` 或 `instance_path` 读取原文，修改时带同一目标及原文的 `sha256`、`design_sha256`，`{"file":"models/a.va","find":"module"}` 定位，`{"view":"maestro"}` 读已同步配置。续页传上页的 sha256 和 next_offset 对应的 offset|
|新建独立工程|`new_project` 加 `{"project_name":"demo","cell_name":"rc","template":"rc"}`，可用 netlist_text 代替模板|
|切换项目|`switch_project` 加 `{"project":"5t-ota"}` 或 `{"library_id":"basics","cell_id":"five-t-ota"}`。打开远程设计用 spiceowl_library_browse 和 spiceowl_library_open|
|改尺寸|`edit_design_vars` 的修改部分为 `{"edits":[{"name":"W1","value":"16u"}]}`，受管或引用设计加目标和原文双哈希。未命中时重新定位|
|改网表|`load_rnl` 的修改部分为 `{"netlist_edits":[{"find":"r=1k","replace":"r=2k"}]}`，受管或引用设计加目标和原文双哈希。查找内容须唯一。`sync_to_sim` 仅同步仿真面板|
|打开或聚焦窗口|`manage_panels` 加 `{"open":["schematic"],"focus":"schematic"}`，或 `focus_panel` 加 `{"panel":"simulation","spiceowl_page":"direct"}`。尊重已有布局|
|波形与工作点|`open_waveforms` 加 `{"run_id":"实际运行编号"}`，`set_dc_annotation` 加 `{"enabled":true,"preset":"compact"}`|

新设计迭代不要求坐标，可写 RNL 语义标记。保持已有人工布局。交付前补齐源文件布局走线，调用 `check_delivery` 加 `{}` 并检查可读性。生疏语法仅首次按需读 `rnl-syntax`。界面同步请求不证明编译通过，检查最新画布回执与源版本。版本历史按需参考 `spiceowl-circuit-vcs-ci`。
