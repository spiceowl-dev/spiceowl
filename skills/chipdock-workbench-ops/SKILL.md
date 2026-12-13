---
name: chipdock-workbench-ops
description: Inspect or change the synced AInalog circuit, panels, variables and waveforms with chipdock_workbench.
---

## Managed library working trees

Use chipdock_workbench with workspace_status before operating on a managed library. The disk tree includes untracked cells, edits and deletions. For read_design pass library_id, cell_id and view_id. Use source_mode=commit with a full commit ID or source_mode=run with run_id only for read-only inspection.

Use read_source with instance_path on the active design. Pass the returned design_sha256 and sha256 to load_rnl or edit_design_vars. Those commands apply to disk. For multi-file changes use apply_changes with canonical paths, hashes and the library read_design identity. Read the result back through the library and confirm check_delivery matches the canvas. Report saved paths, pending tests, external-model status and commit IDs separately.

Use impact and diff to select a coherent set of paths. Commit only with explicit authority and a fresh commit_preview. A local submit_pr needs base_commit_for_review and title. Publish to GitHub only when expressly requested. Never launch simulation as a side effect of edits or commits. Use run_tb_ci with a real run_id and matching measurement definition. A prior score, standalone deck, dry run or equivalent netlist is insufficient evidence. Restore with restore_preview and restore to the working tree.

## Standalone and general operations


# 工作台操作

使用 `chipdock_workbench`，始终传入 `operation` 和 `arguments`。缺少参数信息时用 `{"operation":"help","arguments":{"name":"load_rnl"}}`。工作台名称也可能显示为 ChipDock。

|目的|操作与 arguments 示例|
|---|---|
|核对工程和窗口|`read_state` 加 `{}`，查看摘要、当前哈希、诊断、窗口和可选项目|
|查当前源码|`read_source` 加 `{}`。`{"view":"manifest"}` 列依赖和父层，`{"view":"summary","instance_path":["XA","XC"]}` 查本层。按 `file`、`cell` 或 `instance_path` 读取原文，修改时带同一目标及原文的 `sha256`、`design_sha256`，`{"file":"models/a.va","find":"module"}` 定位，`{"view":"maestro"}` 读已同步配置。续页传上页的 sha256 和 next_offset 对应的 offset|
|新建独立工程|`new_project` 加 `{"project_name":"demo","cell_name":"rc","template":"rc"}`，可用 netlist_text 代替模板|
|切换项目|`switch_project` 加 `{"project":"5t-ota"}` 或 `{"library_id":"basics","cell_id":"five-t-ota"}`。打开远程设计用 spiceowl_library_browse 和 spiceowl_library_open|
|改尺寸|`edit_design_vars` 加 `{"edits":[{"name":"W1","value":"16u"}]}`。检查 applied、changes 和 source_sha256，未命中时重新定位|
|改网表|`load_rnl` 加 `{"netlist_edits":[{"find":"r=1k","replace":"r=2k"}]}`，查找内容必须唯一。`sync_to_sim` 加 `{}` 同步仿真面板|
|打开或聚焦窗口|`manage_panels` 加 `{"open":["schematic"],"focus":"schematic"}`，或 `focus_panel` 加 `{"panel":"simulation","spiceowl_page":"direct"}`。尊重已有布局|
|波形与工作点|`open_waveforms` 加 `{"run_id":"实际运行编号"}`，`set_dc_annotation` 加 `{"enabled":true,"preset":"compact"}`|

新设计迭代不要求坐标，可写 RNL 语义标记。保持已有人工布局。交付前补齐源文件布局走线，调用 `check_delivery` 加 `{}` 并检查可读性。生疏语法仅首次按需读 `rnl-syntax`。界面同步请求不证明编译通过，检查最新画布回执与源版本。版本历史按需参考 `spiceowl-circuit-vcs-ci`。
