# OA symbol workflow

The Connector reads an explicitly selected project cds.lib on a registered EDA host. It uses a temporary directory and read-only Cadence views via dbAccess, Virtuoso or OCEAN. No schematic, netlisting or simulation is required. Only embed geometry in libraries where redistribution is permitted.

Use chipdock_workbench(operation=..., arguments=...) or POST the same operation and args to /api/library/read (queries) or /api/library/execute (writes with a fresh idempotency_key). The examples use fictional names.

1. find_symbol takes host_id, cds_lib (absolute path ending in /cds.lib), library, query and optional view (symbol by default). Narrow the case-insensitive substring if truncated.
2. inspect_symbol takes the same fields with cell instead of query. Check CDF hints against the actual model. bounding_box is [xmin,ymin,xmax,ymax]. Each terminal has its local R0 xy, electrical direction and one-based Spectre terminal index when known. Apply orientation before translation. No automatic matching.
3. register_model_symbols takes library_id and the latest workspace_status baseline (workspace_id, branch, base_commit, workspace_revision), plus the following field. Existing electrical declarations only need the nested symbol. Supply symbol.terminal_order only for an independently verified ordered list of physical names. Registration and synchronization are separate draft writes.

```json
{
  "model_bindings": {
    "buf1": {
      "kind": "standard_cell",
      "library": "Logic",
      "port_count": 2,
      "symbol": {"library": "Devices", "cell": "Buffer", "view": "symbol"}
    }
  }
}
```

4. After writing the electrical draft and **before placement or wiring**, read_design for the individual Cell. Call sync_pdk_symbols with its refreshed flat baseline, library_id, cell_id, view_id, design_sha256, host_id and cds_lib. Only the selected .scs entry is annotated. Use separate calls for other Cells. Check status (updated, unchanged or blocked), errors and files. Missing masters or ambiguous pin order block the entire file. Existing placements, assignments, wiring and manually edited generated blocks are protected. The same operation is available in the managed canvas instance picker (I).
5. Refresh source hashes. Keep the generated comment block intact and write placements and wiring separately. The generated pin exit direction uses the nearest edge of the drawable bounds as a routing hint. Check the actual geometry. Verify simulation bindings separately.
