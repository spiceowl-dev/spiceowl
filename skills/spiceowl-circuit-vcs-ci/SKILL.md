---
name: spiceowl-circuit-vcs-ci
description: Manage circuit library drafts, explicit Git commits, local reviews, verified testbench evidence and recovery.
---

# 受管库版本与验证

使用 `chipdock_workbench` 的 `operation` 和 `arguments`。参数细节查 `help`，例如 `{"operation":"help","arguments":{"name":"check_library"}}`。

## 确定版本

1. `read_state` 的 `active_circuit.workspace_ref` 标识绑定的工作树和根 View。无绑定时不要把同名画布当成目标库。`workspace_info` 返回可访问的工作区路径、分支和基线。用 git status 查改动，check_library 查登记问题，impact 查受影响 TB。
2. 用 `read_design` 指定 `library_id`、`cell_id`、`view_id`。默认 `source_mode=working` 读取磁盘，包含未提交的新增、修改和删除。缺失或解析失败时先修复，禁止回退 HEAD。`source_mode=commit` 加完整 `commit`，或 `source_mode=run` 加 `run_id`，只读历史提交或冻结输入。
3. 将返回的 `root` 三项展开，加上 `workspace_id`、`branch`、`base_commit`、`workspace_revision`、`design_sha256`，组成库引用。工作台写入时将字段平铺到 `arguments`。修订值是不可推算的摘要。变更、分支切换或冲突后重读。遇到结果不明的写入先核对回执和磁盘，保留原 `idempotency_key`。

## 修改与影响

- 优先使用原生文件工具。多文件 `apply_changes` 使用库引用与规范路径映射 `changes`、`hashes`，分别为完整新文本和旧文件 SHA-256。新引用目标也需旧哈希。跨层修改端序要同步父实例。已登记的配置文件走 `file_edit:true`。若工具无法读取原文件和旧哈希，使用库源码编辑器，禁止猜测哈希或覆盖内容。仅明确保存未完成源码时用 `allow_invalid:true`，检查 `valid` 和 `issues`。
- 一个 Cell 独立维护，沿直接相对 include 查找共享定义。`impact` 接受 `paths` 数组，使用完整 `lib/...` 路径。检查所有父级和待验证 TB。编辑与提交均不启动仿真。
- 新建 Cell 后检查源文件与视图归属，直接修改 library.json。必要时同步 catalog.json。

## 正式 Git

- 用原生 git status、git diff、git log、git switch 管理真实库。保留他人暂存内容和草稿。改名时同步文件、定义、实例、相对引用和清单。
- 先用 `check_library` 检查 working。获得提交授权后仅暂存相关文件，核对 git diff --cached，再用 `check_library` 传 `source_mode=index` 或运行 `spiceowl check --staged`。检查诊断、覆盖范围和 impact。纠正遗漏后重新检查，确保暂存树与检查的 tree_id 一致，再用 git commit。静态检查不证明几何合格或远端模型已验证。
- `impact` 可指定 library_id 和 cell_id，direction 取 upstream、downstream 或 both。对暂存区传 source_mode=index。
- `log_milestone` 仅记进度。用 `review` 和 action=create、完整 base_commit、target_commit、title 创建本地评审。用 action=list 查看列表，action=get 加 review_id 看详情。仅明确授权远端操作后使用 git push 和 gh pr create，中断后先核对远端。
- `restore_design` 默认预览。指定根、完整 target_commit 和 scope=cell 或 design。核对共享依赖、待覆盖草稿和冲突，获准后重传参数并加 apply:true 与 preview_id。保留 checkpoint 供 restore_checkpoint 撤销。恢复只写工作树。

## 验证与交付

`run_tb_ci` 平铺目标 TB 的最新库引用，附采集完成的 `run_id` 和对应 `measurement`。核对设计及依赖、实际配置、工况和模型绑定、量测定义、完成与测量状态。仅提交而内容一致可重新关联证据。历史分数、手填指标、独立网表及等价性比对均不能替代受管验证。仅明确获准启动新任务时用 `submit_sim:true`、`host_id` 和唯一 `run_key` 代替 `run_id`，采集后再关联。分别报告写盘路径、实际提交、评审和各 TB 的验证状态。

## 独立项目

独立项目可在版本面板查看历史快照。受管库使用 restore_design 恢复。
