# Tool surface

`ToolSpec` is unchanged. `ToolRegistry.register(spec, fn)` registers synchronous
Python functions called with keyword arguments. `list_specs()` returns detached
specs in registration order. Duplicate names are rejected. The original input
schema describes business arguments; `dry_run` and `preconditions` are reserved
surface arguments, advertised automatically for write tools.

The standard-library validator supports JSON types (including nullable type
lists), nested objects and arrays, required fields, enum, minimum/maximum and
exclusive bounds, string lengths, array lengths, object sizes, and
additionalProperties. Numeric `min`/`max` are accepted shorthand. Boolean values
are not numbers. Nonfinite numbers are rejected. Unsupported validation keywords
fail at registration; annotations such as description and default are accepted.
Defaults are descriptive and are not injected into calls.

## Write contract

A write callable must explicitly accept `dry_run` as a keyword. With
`dry_run=True`, it must be pure and return JSON of this form:

```json
{
  "diff": [{"record_id": "notes/a", "before": null, "after": {"text": "hello", "version": 1}}],
  "preconditions": [{"record_id": "notes/a", "version": 0}]
}
```

`diff` is an object or array describing proposed changes. Preconditions identify
every record consulted, including read dependencies; use namespaced IDs when
multiple services participate. Versions are nonnegative integers, with 0 meaning
absence. Duplicate IDs are rejected. Nonempty diffs require preconditions.

Send the returned `preconditions` alongside business arguments to commit.
The registry calls the pure preview again, compares the full set of IDs and
versions, and rejects mismatches with `PreconditionError` before calling
`dry_run=False`. The function receives only business arguments and `dry_run`;
the registry consumes preconditions. Preconditions are optional for immediate
writes without a prior preview. They protect record versions, not approval of a
particular argument set; changing arguments expresses a new intent.

Planning and committing are serialized through one registry lock, including
concurrent REST and MCP calls. A service shared by multiple registries or outside
writers needs a shared transaction lock or backend compare-and-swap. Version
counters must increase monotonically, including across deletion/recreation, to
detect intervening changes. The registry cannot prove purity or discover hidden
dependencies in arbitrary Python functions: those are the tool author's contract.
`examples/surface_demo.py` demonstrates the existing mock kit's pure dry-run path.

Read functions receive no `dry_run` argument. All calls, including invalid calls
and failures, emit a `tool_call` event with tool name, effective dry-run flag,
recursively redacted arguments, and measured latency. Credential-like field names
include password, token, secret, API/access/private keys, authorization, and cookie.
Tool exception text is sanitized because it can echo secrets. Tool results are
not copied into traces. Costs are marked unknown. The default sink is available
as `registry.sink`; use `sink=` and `run_id=` for integration with existing traces.
Default run ID is `surface`, and steps follow the largest existing step in the run.

## REST and MCP

`rest.create_server(registry, host="127.0.0.1", port=0)` returns a standard-library
HTTP server; port 0 picks an ephemeral port. Call `serve_forever()`, then use
`shutdown()` from another thread and `server_close()` to stop it. `rest.serve()`
is a blocking convenience wrapper with default port 8000.

- `GET /tools`: JSON array of specs.
- `POST /tools/<name>`: JSON object containing arguments, with optional
  `?dry_run=1&run_id=demo`. An explicit URL flag takes precedence over a body flag.
- `GET /trace?run_id=demo`: JSON array of events, filtered by run. Omitting the
  parameter returns all events in the registry's default sink.
- Errors are JSON: validation 400, unknown tools/routes 404, stale preconditions
  409, implementation failures 500. Malformed HTTP/JSON requests are rejected
  before they constitute a registry call.

Install the existing optional extra with `pip install '.[serve]'`, or just
`pip install mcp`. The REST adapter needs neither FastAPI nor uvicorn. MCP imports
are lazy; missing SDK errors include installation instructions.

```python
from agentkit.surface.mcp_server import serve
from examples.surface_demo import build_registry

serve(build_registry()[0])  # stdio; keep application prints off stdout
```

The adapter targets official SDK 2.3.0 and includes a v1 low-level API compatibility
branch. Official documentation URLs are cited in `mcp_server.py`. Both adapters
delegate argument validation, preview checks, invocation, and tracing to the same
registry. MCP write tools advertise a boolean `dry_run` and the precondition list.

## Viewer and demo

Open `viewer/index.html` directly, choose a core `JsonlTraceSink` file, and select
a run or view all runs. The page uses no external assets or network APIs; CSP also
blocks network connections. Input text is rendered with textContent. Unknown
costs are shown separately from known subtotals. Invalid input gives a line number.

Run `python examples/surface_demo.py` for read, preview, commit, and trace summary.
The printed summary omits measured latency to keep output identical across runs;
actual event latencies remain available in the trace. Add `--serve` to start REST.
