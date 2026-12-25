# Testing SpiceOwl

Run from the repository root with Python 3.11 or later. These checks use synthetic
circuits, temporary Git repositories, local loopback HTTP and simulated peers.
No remote simulator, PDK, SSH account or model credentials are needed.

| Command | Coverage |
|---|---|
| `python scripts/suites.py --suite library,guidance` | Selected Python modules, once each |
| `python scripts/suites.py --report .spiceowl/modules.json` | All Python modules, with durations and skip counts |
| `python scripts/test_fast.py ui` | Offline Node checks including Library Manager |
| `python scripts/run_full_tests.py --quick` | Local smoke selection, available extras, UI and Pages |
| `python scripts/run_full_tests.py --require-extras --require-node` | Full checks with required extras and Node |

The [suite registry](../scripts/suites.py) owns module membership. Each
`tests/test_*.py` belongs to one group. Add new test modules to the registry
and update the [router](../scripts/route_ci.py) for new product paths. Run
`python -m unittest tests.test_ci_routes` to check coverage. The independent
discovery command is `python -m unittest discover -s tests` with PYTHONPATH=src.

| Suite | Responsibility |
|---|---|
| core | Service, mocks, diagnostics and routing |
| guidance | Agent workbench operations, Skills and RNL guidance |
| library | Git workspaces, shared Cells, OA and Virtuoso export |
| agent | ACP and Codex discovery, session lifecycle and recovery |
| contracts | MCP, cache-only reads, SDK and integration contracts |
| execution | Simulation, orchestration, measurement workflows and recovery |
| remote | SSH, host onboarding and server lifecycle |
| pdk | Model discovery, scope, LUT and Verilog-A |
| waveform | Formats, analysis, reports and waveform staging |
| numerical | Optional numerical dependencies and ADCToolbox |
| web | HTTP handlers, static build and workbench integration |
| platform | CLI help, Connector and OS guardrails |
| packaging | Developer environment and distribution checks |

## CI

The [workflow](../.github/workflows/tests.yml) runs on pull requests, main
pushes, a daily schedule and manual dispatch. PRs use the union of changed paths,
including deleted paths. Empty or unknown diffs select full checks. Documentation
changes still get link checks. Skill Markdown triggers guidance tests.
Linux Python 3.12 modules run in up to four independent shards. OS-sensitive
changes add Windows and macOS. The daily and manual full matrices also exercise
Python 3.11 and 3.13 on Linux and all groups on Windows and macOS. Manual dispatch
accepts comma-separated suite names. Use the summary job for branch protection.
Each Python job uploads module timings. The extras job exercises real MCP stdio,
JSON Schema and pinned ADC tests and fails on unexpected skips.

Node 24 runs offline UI checks. The Linux browser job exercises the built demo,
guide and live console on desktop and mobile. Browser checks require Playwright
and Chromium. Set CHROME_PATH for an existing browser. The three benchmark_pdk
scripts are opt-in performance experiments.

## Isolation and compatibility

Use [support.py](support.py) for temporary Git repositories and loopback servers.
Keep private paths, real PDK data, credentials and private waveforms out of
fixtures. The [disconnect sample](fixtures/synthetic/disconnected-running.json)
is synthetic. A disconnected peer does not prove a job failed.

Set CIRCUITGIT_ROOT to a paired checkout for the runtime and report schema
comparison. Only a historical producer with tools/workbench/supervision.py
can run `python -m unittest tests.legacy_supervision_contract`. This explicit
compatibility check is separate from current AInalog verification.
