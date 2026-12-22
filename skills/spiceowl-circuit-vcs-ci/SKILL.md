---
name: spiceowl-circuit-vcs-ci
description: Manage circuit library drafts, explicit Git commits, local reviews, verified testbench evidence and recovery.
---

# 受管库版本与验证

使用 `chipdock_workbench` 的 `operation` 和 `arguments`。参数细节查 `help`，例如 `{"operation":"help","arguments":{"name":"commit_preview"}}`。

## 确定版本

1. `read_state` 的 `active_circuit.workspace_ref` 标识绑定的工作树和根 View。无绑定时不要把同名画布当成目标库。`workspace_status` 返回工作区、分支、基线、改动、待登记目录和受影响 TB。
2. 用 `read_design` 指定 `library_id`、`cell_id`、`view_id`。默认 `source_mode=working` 读取磁盘，包含未提交的新增、修改和删除。缺失或解析失败时先修复，禁止回退 HEAD。`source_mode=commit` 加完整 `commit`，或 `source_mode=run` 加 `run_id`，只读历史提交或冻结输入。
3. 将返回的 `root` 三项展开，加上 `workspace_id`、`branch`、`base_commit`、`workspace_revision`、`design_sha256`，组成库引用。工作台写入时将字段平铺到 `arguments`。修订值是不可推算的摘要。变更、分支切换或冲突后重读。遇到结果不明的写入先核对回执和磁盘，保留原 `idempotency_key`。

## 修改与影响

- 画布编辑使用活动 `read_source` 原文的双哈希。多文件 `apply_changes` 使用库引用与规范路径映射 `changes`、`hashes`，分别为完整新文本和旧文件 SHA-256。新引用目标也需旧哈希。跨层修改端序要同步父实例。已登记的配置文件走 `file_edit:true`。若工具无法读取原文件和旧哈希，使用库源码编辑器，禁止猜测哈希或覆盖内容。仅明确保存未完成源码时用 `allow_invalid:true`，检查 `valid` 和 `issues`。
- 一个 Cell 独立维护，沿直接相对 include 查找共享定义。`impact` 和 `diff` 接受 `paths` 数组，使用完整 `lib/...` 路径。检查所有父级和待验证 TB。编辑与提交均不启动仿真。
- 新目录先查 `preview_unregistered`，核实归属与文件后按明确要求 `register_cell`。改名用 `rename_cell`。写盘后经库入口重读，检查变更与画布，保留 `checkpoint` 供 `restore_checkpoint` 使用。

## 正式 Git

- 仅获授权时提交。`commit_preview` 带工作区四项基线和所选 `paths`。暂存和工作树内容不同时，明确选择 `versions[path]` 为 `index` 或 `working`。候选树缺依赖时检查 `related_paths` 及登记文件，确认范围后重新预览。`commit` 原样传入相同参数并增加 `preview_id` 和 `message`。
- `history` 或受管 `list_versions` 查实际库 Git。`create_branch` 创建并切换分支，保留修改。`switch_branch` 需要干净工作树，明确授权后才能传 `stash:true`（含未跟踪文件）。
- `log_milestone` 仅记进度。`submit_pr` 用当前 `base_commit` 作目标，指定不同的完整 `base_commit_for_review` 和 `title`，默认本地评审。只有明确授权远端发布才传 `publish:true` 和 `base_branch`，会推送并创建 GitHub PR。中断后先核对远端。
- 恢复先 `restore_preview`，指定根、完整 `target` 提交和 `scope=cell` 或 `design`。核对共享依赖影响后，`restore` 重传参数并加 `preview_id`。恢复写入草稿，分支指针保持不变。

## 验证与交付

`run_tb_ci` 平铺目标 TB 的最新库引用，附采集完成的 `run_id` 和对应 `measurement`。核对设计及依赖、实际配置、工况和模型绑定、量测定义、完成与测量状态。仅提交而内容一致可重新关联证据。历史分数、手填指标、独立网表及等价性比对均不能替代受管验证。仅明确获准启动新任务时用 `submit_sim:true`、`host_id` 和唯一 `run_key` 代替 `run_id`，采集后再关联。分别报告写盘路径、实际提交、评审和各 TB 的验证状态。

## 独立项目

仅独立快照使用 `save_tb_ci` 和 `rollback_version`。优先指定明确的 `rev_id` 或完整 `design_sha256`。旧 `source_sha256` 有多个候选时核对依赖，禁止默认挑最新记录。独立项目的本地 PR 与正式库 Git 分开。
