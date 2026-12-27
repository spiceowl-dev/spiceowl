# Source layout

SpiceOwl provides a simulation SDK and CLI, a Connector with Codex and ACP bridges, and a standalone browser console. Archived Q&A is read-only. See the [local guide](../../docs/local-console.md), [connection guide](../../docs/real-connections.md), and [IC integration guide](../../docs/ic-workbench.md).

| Directory | Planned responsibility |
| --- | --- |
| `domain/` | Typed experiment, attempt, receipt, observation, and result models |
| `adapters/executors/` | Mock, direct Linux, and later site scheduler/native manager execution |
| `adapters/simulators/` | Mock and later versioned Spectre input/log/result capabilities |
| `monitoring/` | Evidence collection, freshness, progress, and failure classification |
| `validation/` | Input integrity, data validity, measurement recipes, specification checks |
| `recovery/` | Policy evaluation, bounded actions, and recovery lineage |
| `storage/` | Durable records, event history, and artifact references |
| `agent/` | Synthetic diagnostics and read-only historical profiles and Q&A |
| `read_api.py` | Bounded projections backed by independent SQLite read transactions |
| `acp_bridge/` | Current Agent and MCP transports |
| `hosts.py` | Private profile import, per-host probe locks and observation persistence |
| `cli/` | Local control and structured reports over the domain interfaces |
| `web/` | Loopback HTTP interface and packaged browser assets |
| `service.py` | Single-owner offline controller shared by CLI and web |

Dependency direction: adapters and interfaces depend on domain contracts; domain code must not depend on an orchestration framework, a model SDK, or a GUI. See [architecture](../../docs/architecture.md).
