# Legacy Compatibility Surfaces (Archived / Read-Only)

Saved Q&A remains readable. The first-generation transport and inference APIs have been removed. For the current MCP integration use the Connector and its ACP bridge.

## Status Matrix

| Historical Surface | Current Status | Replacement for New Users |
| :--- | :--- | :--- |
| Historical `spiceowl.mcp` Python adapter and CLI | Removed together with the optional MCP package dependency | Use the standalone Codex channel (`#agents`), CircuitGit's embedded dynamic tool bridge (`spiceowl.simulation_tools`), or `spiceowl read` for local JSON projections. |
| Legacy Q&A history (`#agents` collapsed history, `spiceowl questions`, `spiceowl agents`) | **Read-only archive** (historical queued/running/unknown snapshots are never resumed or retried) | Use `#quickstart` for onboarding, `#overview` for run history, `#direct` for recovery reports, and `#agents` standalone Codex for interactive sessions. |

## Recommended Entry Point for New Users

Start with the cross-platform guided wizard (macOS, Linux, and native Windows):

```bash
# 1. Check local OS, OpenSSH, ~/.ssh/config aliases, and optional tools
spiceowl init --check

# 2. Or bootstrap the full 5-station offline vivid demo workspace in one command
spiceowl init --demo

# 3. Launch the local web console and open #quickstart
spiceowl serve
```

If you have your own remote Linux EDA server (Spectre or ngspice), `#quickstart` (or `spiceowl init --host-id ... --ssh-target ... --expected-host ... --expected-user ... --probe --prepare-smoke`) walks you through verifying OpenSSH connectivity, freezing a zero-PDK RC transient smoke testbench, and running your first simulation end-to-end without writing shell scripts.
