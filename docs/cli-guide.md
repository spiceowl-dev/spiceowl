# SpiceOwl Lightweight CLI-Only Guide / 轻量化纯 CLI 使用指南

SpiceOwl is a **zero-dependency** Python 3.11+ package (`dependencies = []`). If you prefer working strictly in the terminal — without opening a browser, registering `spiceowl://`, or running a background connector daemon — you can install and use the pure CLI standalone on **macOS, Linux, and Windows**.

如果你只需要轻量化命令行工具，不需要网页界面、不需要注册 `spiceowl://` 协议、也不希望电脑后台常驻任何连接器进程，可以直接使用纯 CLI 模式。

---

## 1. One-Line CLI-Only Installation / 一行命令纯 CLI 安装

These installers create an isolated user-level virtualenv (no admin privileges required, never pollutes system Python, never enables startup daemons, never opens a browser).

### Option A: Zero-prerequisite installer (auto-bootstraps Python 3.12 via `uv` if missing)

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/spiceowl-dev/spiceowl/main/scripts/install-cli.sh | sh
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/spiceowl-dev/spiceowl/main/scripts/install-cli.ps1 | iex
```

### Option B: Standard Python CLI tools (`uv`, `pipx`, or `pip`)

```bash
# Install directly from GitHub archive (no git required, Python 3.11+)
uv tool install https://github.com/spiceowl-dev/spiceowl/archive/refs/heads/main.zip
# or
pipx install https://github.com/spiceowl-dev/spiceowl/archive/refs/heads/main.zip
# or
python3 -m pip install --user https://github.com/spiceowl-dev/spiceowl/archive/refs/heads/main.zip
```

Once published to PyPI (see [Releasing to PyPI](releasing.md)):

```bash
uv tool install spiceowl   # or: pipx install spiceowl / pip install spiceowl
# Instant ephemeral run without installing:
uvx spiceowl --version
```

### Clean Uninstall / 干净卸载

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/spiceowl-dev/spiceowl/main/scripts/install-cli.sh | sh -s -- --uninstall
```

```powershell
# Windows (PowerShell)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/spiceowl-dev/spiceowl/main/scripts/install-cli.ps1))) -Uninstall
```

---

## 2. 60-Second Pure-CLI Workflow / 60 秒纯命令行工作流

### Step 1: Initialize & register your EDA host (interactive or non-interactive)

```bash
# Interactive terminal wizard (auto-discovers ~/.ssh/config aliases)
spiceowl init

# Or non-interactive environment check / registration
spiceowl init --check
spiceowl init --host-id lab-sim --ssh-target eda-sim \
  --expected-host sim-node-01 --expected-user alice \
  --simulator spectre --probe
```

### Step 2: Inspect hosts & compute headroom

```bash
spiceowl hosts list --table
spiceowl hosts scan --table
spiceowl hosts recommend --cpus 4 --memory-gib 16 --simulator spectre --table
```

*(Omit `--table` on any command to get machine-readable JSON for scripts or AI agents.)*

### Step 3: Submit, watch, collect, and read the 5D report in one command

```bash
# Prepare -> Stage -> Launch -> Watch -> Collect -> 5D Report
spiceowl direct run --netlist ./amp.scs --host lab-sim --simulator spectre

# With Slurm/LSF + opt-in M4 bounded recovery (OOM scale-up + FlexLM backoff)
spiceowl direct run --netlist ./amp.scs --hosts lab-01 lab-02 --backend slurm --partition compute \
  --cpus 4 --memory-gib 16 --enable-recovery --max-recovery-attempts 2 --max-memory-gib 32

# Fire-and-forget (detach immediately after launch)
spiceowl direct run --netlist ./amp.scs --host lab-sim --no-watch
```

> Pressing `Ctrl-C` while `spiceowl direct run` or `spiceowl direct watch` is polling **never cancels the remote simulation**. It detaches cleanly and prints the exact `spiceowl direct watch <run_id> --allow-collect` command to resume later.

### Step 4: Browse runs, reports, waveforms, and PVT/MC batches

```bash
spiceowl direct runs --table
spiceowl direct report <run_id> --human
spiceowl direct recovery-report <run_id> --markdown

# Binary PSF / Cycle Slicer queries from the terminal
spiceowl direct waveforms <run_id>
spiceowl direct waveform-query <run_id> --dataset tran.tran.tran --signals "v(out)" --max-points 400

# PVT / Monte Carlo batches
spiceowl direct batches --table
spiceowl direct batch-report <batch_id> --markdown
spiceowl direct batch-report <batch_id> --csv > summary.csv
```

---

## 3. Thin CLI Client for Remote `spiceowl-server`

If your lab already runs a persistent `spiceowl-server` on the EDA server, you can query it from the terminal or from your local Codex / Claude Code session without opening a browser:

```bash
spiceowl remote add --code spwlink1_...
spiceowl remote list --table
spiceowl remote api GET /api/direct/runs
spiceowl open --no-browser   # Open SSH tunnel only, do not launch browser
```

---

## 4. Optional Web Workbench Upgrade (Anytime)

If you later want interactive waveform slicing or the visual web workbench, no reinstall is required:

```bash
# Temporary local web console on 127.0.0.1:8765
spiceowl serve

# Or register the optional headless spiceowl:// Connector for https://spiceowl-dev.github.io/spiceowl/
spiceowl connector install
```
