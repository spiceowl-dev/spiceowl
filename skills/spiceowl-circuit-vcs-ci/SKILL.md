---
name: spiceowl-circuit-vcs-ci
description: Manage circuit library drafts, explicit Git commits, local reviews, verified testbench evidence and recovery.
---

## Managed library working trees

Use chipdock_workbench with workspace_status before operating on a managed library. The disk tree includes untracked cells, edits and deletions. For read_design pass library_id, cell_id and view_id. Use source_mode=commit with a full commit ID or source_mode=run with run_id only for read-only inspection.

Use read_source with instance_path on the active design. Pass the returned design_sha256 and sha256 to load_rnl or edit_design_vars. Those commands apply to disk. For multi-file changes use apply_changes with canonical paths, hashes and the library read_design identity. Read the result back through the library and confirm check_delivery matches the canvas. Report saved paths, pending tests, external-model status and commit IDs separately.

Use impact and diff to select a coherent set of paths. Commit only with explicit authority and a fresh commit_preview. A local submit_pr needs base_commit_for_review and title. Publish to GitHub only when expressly requested. Never launch simulation as a side effect of edits or commits. Use run_tb_ci with a real run_id and matching measurement definition. A prior score, standalone deck, dry run or equivalent netlist is insufficient evidence. Restore with restore_preview and restore to the working tree.

## Standalone snapshots

Only standalone projects use save_tb_ci and rollback_version. Choose an explicit revision. Historical snapshots remain separate from library Git. Never infer measurements from another PR or select an ambiguous source hash.
