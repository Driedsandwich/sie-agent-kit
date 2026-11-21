"""Two tools on a tiny versioned mock service. All operations stay in memory.

python examples/surface_demo.py
python examples/surface_demo.py --serve --port 8000
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentkit.mockkit import Change, MockService
from agentkit.surface import ToolSpec
from agentkit.surface.registry import ToolRegistry
from agentkit.trace import json_value, summarize


class Notes(MockService):
    def plan(self, operation, payload):
        if operation != "set_note":
            raise ValueError("unknown operation")
        return Change(payload["id"], {"text": payload["text"]})


def build_registry():
    service = Notes("notes")
    registry = ToolRegistry()

    def get_note(id):
        return service.records.get(id)

    def set_note(id, text, *, dry_run=False):
        before = service.records.get(id)
        version = before["version"] if before is not None else 0
        result = service.request("set_note", {"id": id, "text": text},
                                 dry_run=dry_run, expected_version=version)
        if dry_run:
            return {"diff": [{"record_id": f"notes/{id}", "before": before,
                              "after": dict(result.data)}],
                    "preconditions": [{"record_id": f"notes/{id}", "version": version}]}
        return json_value(result)

    registry.register(ToolSpec("get_note", "Read a note; null means absent.", {
        "type": "object", "properties": {"id": {"type": "string", "minLength": 1}},
        "required": ["id"], "additionalProperties": False,
    }, writes=False), get_note)
    registry.register(ToolSpec("set_note", "Create or replace a versioned note.", {
        "type": "object", "properties": {"id": {"type": "string", "minLength": 1},
                                            "text": {"type": "string", "maxLength": 1000}},
        "required": ["id", "text"], "additionalProperties": False,
    }, writes=True), set_note)
    return registry, service


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", help="start the localhost REST server")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    registry, _ = build_registry()
    if args.serve:
        from agentkit.surface.rest import create_server
        with create_server(registry, port=args.port) as server:
            print(f"REST server: http://127.0.0.1:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return
    arguments = {"id": "welcome", "text": "Hello, agents!"}
    preview = registry.call("set_note", arguments, dry_run=True, run_id="demo")
    print("Dry run:", json.dumps(preview, sort_keys=True))
    result = registry.call("set_note", {**arguments, "preconditions": preview["preconditions"]}, run_id="demo")
    print("Write:", json.dumps(result, sort_keys=True))
    print("Read:", json.dumps(registry.call("get_note", {"id": "welcome"}, run_id="demo"), sort_keys=True))
    summary = json_value(summarize(registry.events("demo")))
    # Real timings remain in every trace. Omit only this varying value from the
    # printed summary so repeated offline demos are byte-for-byte reproducible.
    summary.pop("total_latency_ms")
    print("Trace summary:", json.dumps(summary, sort_keys=True))
    print("Latency is measured in the trace and omitted here for reproducibility; tool cost is unknown.")


if __name__ == "__main__":
    main()
