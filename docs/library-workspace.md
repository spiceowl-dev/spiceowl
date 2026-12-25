# Working-tree libraries

AInalog sends requests over the existing paired Connector. The machine-readable operation list is in [library-workspace.v1.json](contracts/library-workspace.v1.json). The public UI has no repository or PDK credentials.

## Open and edit

POST /api/library/read with {"operation":"read_design","args":{"library_id":"analog","cell_id":"tb","view_id":"schematic"}}. Default source_mode is working. A commit read requires a full commit object ID. A run read requires a run_id created with a matching workspace. These two modes are read-only. A new empty repository has a zero base_commit until the first explicit commit.

Keep the returned workspace_id, workspace_revision, branch, base_commit, root fields and design_sha256 together as workspace_ref. The revision is a content digest of branch, base and library paths and bytes. It is opaque, not a sequence number. Agent read_source on a managed canvas and library read_source with library_id and cell_id use canonical source paths and design identity. The optional electrical view returns filtered text and its own sha256 alongside source_sha256. Only simulation rebases the entry to input.scs.

POST /api/library/execute with operation, args and a unique idempotency_key. For apply_changes spread workspace_ref into args and include changes and hashes keyed by exact paths. A new include also requires the old hash of its target. Use allow_invalid only in the raw source editor. Check valid and issues before proceeding. To repair a broken reference, read_file still accepts the registered owner and path. Checkpoints are local to the Connector and refuse to overwrite subsequent edits. Interrupted writes are replayed backwards if every file still matches either side of the journal.

Monitor workspace_changed UI patches. The optional watchfiles package adds native notifications to periodic reconciliation. Without it the Connector polls. After external edits obtain a fresh revision and merge any unsaved text manually.

## Git and review

Agent sessions use workspace_info, check_library, impact, review and restore_design. Use native Git for status, changes, branches and authorized commits. Use git push and gh pr only with explicit publication authorization.

For the Agent, `impact` accepts paths or a library_id and cell_id. Use direction upstream, downstream or both. For index analysis only staged content contributes to the comparison. A local `review` with action create takes an ancestor base_commit, target_commit and title. Use action list to see recent records and action get with review_id for the saved comparison. Existing GitHub PR URLs may be recorded in url.

Use `restore_design` with library_id, cell_id, target_commit and scope cell or design to preview a restore. Inspect dirty_files, conflicts, shared_cells and affected_designs. Repeat with apply=true and the same preview_id only after authorization. A checkpoint restores the previous draft if affected files and the Git baseline still match.

### Browser compatibility API

The following commands serve the graphical version panel. Use workspace_status, impact and diff. For staged changes choose versions[path] equal to working or index. Call commit_preview with paths, then commit with the same arguments plus preview_id and message. Check error.details.related_paths before including any suggested files. A commit advances the current branch only. Branch switches require a clean repository or explicit stash=true. A restore_preview takes target, library_id, cell_id, view_id and scope cell or design. Submit restore with matching preview_id. Keep the checkpoint to undo the write.

A local submit_pr records the exact base_commit_for_review and current base_commit as target. Explicit publish=true and base_branch invoke git push and gh pr create using the operator's configured remote. An interrupted remote operation can leave the branch pushed. Check GitHub before retrying. No push is part of a local review.

## Simulation and evidence

For direct prepare/submit pass run_key, workspace_ref and host selection. For PVT/MC pass workspace_ref in place of the template. The Connector reads the registered sources again and stores original files, projection, configuration and model bindings alongside the immutable plan. Archive the whole run directory. A managed design with a declared external model requires private verification on the selected host.

Public library.json model_bindings are keyed by exact master. Each entry describes kind, library, section, port_count and fingerprint. A null fingerprint leaves the choice to a verified host receipt. The private state file model-bindings/<host_id>.json maps each master to its audited declaration, verified flag, fingerprint and absolute simulator include path. For indexed entries set lut_scope to the exact server_identity, roots, required_masters and content_fingerprint from discovery, plus candidate_id on the receipt. The configured LUT must yield a unique matching candidate. Receipts are operator-maintained. Re-audit if the installation changes. The Connector cannot independently detect changed remote bytes between audits.

Use a measurement object containing specs with name, signal, metric, min or max, and unit. It may be part of the root simulation view JSON or explicit in the request. The managed evaluator uses locally collected exact waveform measurements. Submit run_tb_ci with the same workspace reference fields and run_id to associate a result. An explicit submit_sim=true, unique run_key and selected host_id request a new run when direct execution is enabled. After collection, associate the run again. Passing manual scores is rejected. Git commits alone do not change the electrical identity. A standalone run is never managed evidence.

The current implementation supports single-definition RNL and Spectre hierarchy, explicit include and package paths, selected local Verilog-A sources and direct-run waveform specs. Simulation configuration is frozen with the netlist. Analysis statements and stimulus must be present in the executable deck. This version does not compile arbitrary simulator setup JSON, select alternate views from configuration, or infer missing PDK bindings.

## Static checks

Run `spiceowl check` from the repository or pass `--workspace PATH`. Select `--staged`, `--ref HEAD` or `--run ID` to check a fixed input. Optional `--library ID --cell ID` restricts checks to a design. Use `--json` for diagnostics. Exit codes are 0 for no detected errors, 1 for diagnostic errors and 2 for unavailable inputs. Check coverage before signoff. Static RNL checks cover record balance, version and reference checks. Canvas compilation, geometry and licensed host bindings need separate verification.

The equivalent library read is `check_library` with `source_mode` set to `working`, `index`, `commit` (full SHA in `commit`) or `run` (`run_id`). The Git index is read independently of disk edits. Git hooks can pass an alternate index through the CLI environment.
