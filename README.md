# sie-agent-kit

Generic building blocks for agents that let small, task-specific open models do most of the work
(served through Superlinked's SIE) and escalate to a large LLM only when a measured rule says so.
Every decision leaves a trace: candidates, scores, model, latency, cost, and why it escalated.

> **Status: prepared before the problem statements were published.**
> This repository holds only reusable infrastructure and synthetic sample data
> (mock APIs and sample datasets). The task-specific agent is built after the
> official problem statements are released, in a clearly separated commit range.

## Layout

| Path | What it is |
|---|---|
| `agentkit/trace.py` | Append-only decision trace (one event per rule / model / tool decision) |
| `agentkit/evidence.py` | Provenance for every extracted value (source, location, confirmed vs inferred) |
| `agentkit/scenario.py` | Immutable evaluation scenarios (initial state, goal predicates, forbidden actions, injected events) |
| `agentkit/cascade.py` | "Small model first, escalate only when needed" decision ladder |
| `agentkit/sie.py` | Thin client over SIE (local server or SIE Serverless) plus a deterministic stub for tests |
| `agentkit/compare.py` | Runs several variants (rules only / large LLM only / cascade) on the same scenarios and seeds |
| `agentkit/mockkit/` | Shared parts for mock services: versioned state, event history, approvals, idempotency keys, fault injection, accelerated clock |
| `agentkit/surface/` | Exposes the same tools to people and to other agents (REST and MCP); write tools support `dry_run` |
| `worlds/` | Seeded synthetic worlds with ground truth (mock business systems, sample documents, seeded faults) |
| `measure/` | Fixed labeled sets and a harness that measures each SIE capability (speed and quality) |

## Run the tests

```
python -m pip install pytest   # optional extras: pillow (PNG invoices), mcp (MCP server tests)
python -m pytest -q
python examples/core_demo.py --seed 7
```

## Principles

- Deterministic: the same seed produces the same world, the same scenario, and the same comparison table.
- No network in tests: SIE calls go through `StubSIE` unless `SIE_BASE_URL` / `SIE_API_KEY` are set.
- Keys come only from environment variables and are never written to logs, traces, or files.
- Scenarios are frozen and fingerprinted; the agent under test cannot edit its own grading.
