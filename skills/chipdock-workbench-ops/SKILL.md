---
name: chipdock-workbench-ops
description: Use chipdock_workbench to inspect managed roots, edit referenced Cells with the right hashes, and control panels and waveforms.
---

## 受管工作树

- `read_state` 核对 `active_circuit.workspace_ref`，`workspace_info` 定位本地工作树和分支，用 git status 查变更，改动后用 check_library 检查。按 `library_id`、`cell_id`、`view_id` 调用 `read_design` 读取完整磁盘草稿。读取不会切换画布。画布未绑定目标时，用规范库入口打开并重新核对，或直接执行库操作。
- 迭代时用 read_source 加 {"view":"electrical"} 只读当前文件，保留文件头、开发笔记、功能和匹配标注，省略图形、布局和走线。支持实例路径和库根定位。find、offset、sha256 对应过滤文本，source_sha256 对应原文。切勿将过滤结果写回，修改前读取原文。
- 用 read_source 的 view=summary 和 instance_path 定位共享定义。省略 view 读取工作树原文。
- 优先用原生工具编辑磁盘文件。无法直接访问工作树时，对已登记文件使用 apply_changes 和规范库哈希。
- 每次应用保存到磁盘。提交、评审、CI 和恢复见 `spiceowl-circuit-vcs-ci`。仅获授权后执行。

# 工作台操作

受管 PDK / 标准单元先按 chipdock-rnl-design 的流程，用 find_symbol、inspect_symbol 核实指定 OA 库的身份、端序与几何，直接编辑 library.json 中的 model_bindings 显式登记。首次布局前逐个 .scs 入口 sync_pdk_symbols，检查回执并回读源文件，按 bounding_box、引脚 xy 和朝向走线。不要推测映射或覆盖现有布局。

使用 `chipdock_workbench`，始终传入 `operation` 和 `arguments`。缺少参数信息时用 `{"operation":"help","arguments":{"name":"read_source"}}`。工作台名称也可能显示为 ChipDock。

|目的|操作与 arguments 示例|
|---|---|
|核对工程和窗口|`read_state` 加 `{}`，查看摘要、当前哈希、诊断、窗口和可选项目|
|查当前源码|`read_source` 加 `{}`。`{"view":"manifest"}` 列依赖和父层，`{"view":"summary","instance_path":["XA","XC"]}` 查本层。按 `file`、`cell` 或 `instance_path` 读取原文，修改时带同一目标及原文的 `sha256`、`design_sha256`，`{"file":"models/a.va","find":"module"}` 定位，`{"view":"maestro"}` 读已同步配置。续页传上页的 sha256 和 next_offset 对应的 offset|
|新建电路|创建源文件并更新 library.json 和必要的目录登记|
|切换项目|`switch_project` 加 `{"project":"5t-ota"}` 或 `{"library_id":"basics","cell_id":"five-t-ota"}`。打开远程设计用 spiceowl_library_browse 和 spiceowl_library_open|
|改尺寸|在原文精确修改参数表达式，回读并检查 diff|
|改网表|直接修改规范文件，检查 impact。sync_to_sim 仅同步仿真面板|
|打开或聚焦窗口|`manage_panels` 加 `{"open":["schematic"],"focus":"schematic"}`，或 `focus_panel` 加 `{"panel":"simulation","spiceowl_page":"direct"}`。尊重已有布局|
|波形与工作点|`open_waveforms` 加 `{"run_id":"实际运行编号"}`，`set_dc_annotation` 加 `{"enabled":true,"preset":"compact"}`|

新设计迭代不要求坐标，可写 RNL 语义标记。保持已有人工布局。交付前补齐源文件布局走线，调用 `check_delivery` 加 `{}` 并检查可读性。生疏语法仅首次按需读 `rnl-syntax`。界面同步请求不证明编译通过，检查最新画布回执与源版本。版本历史按需参考 `spiceowl-circuit-vcs-ci`。
