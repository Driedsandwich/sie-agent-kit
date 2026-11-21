"""Local HTTP adapter. JSON arguments are the POST body, not an envelope.

GET /tools -> list of ToolSpec objects; POST /tools/name?dry_run=1&run_id=...
-> tool result; GET /trace?run_id=... -> JSON array of TraceEvent objects.
Call create_server(registry, port=0) for an ephemeral port, then serve_forever().
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from urllib.parse import parse_qs, unquote, urlsplit

from .registry import PreconditionError, ToolExecutionError, UnknownToolError
from .validation import ValidationError
from ..trace import json_value


def create_server(registry, host="127.0.0.1", port=8000):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Request URLs and errors may contain credentials.
            pass

        def reply(self, status, value):
            data = json.dumps(json_value(value), ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/tools":
                self.reply(200, registry.list_specs())
            elif url.path == "/trace":
                run_id = parse_qs(url.query, keep_blank_values=True).get("run_id", [None])[0]
                self.reply(200, registry.events(run_id))
            else:
                self.reply(404, {"error": "Unknown endpoint"})

        def do_POST(self):
            url = urlsplit(self.path)
            if not url.path.startswith("/tools/") or not url.path[len("/tools/"):]:
                self.reply(404, {"error": "Unknown endpoint"})
                return
            try:
                if self.headers.get("Transfer-Encoding"):
                    raise ValidationError("Transfer-Encoding is not supported; use Content-Length")
                try:
                    length = int(self.headers.get("Content-Length", "-1"))
                except ValueError:
                    raise ValidationError("Invalid Content-Length") from None
                if not 0 <= length <= 1024 * 1024:
                    raise ValidationError("JSON body must be at most 1 MiB with a Content-Length")
                try:
                    args = json.loads(self.rfile.read(length).decode("utf-8"),
                                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                except (ValueError, UnicodeError):
                    raise ValidationError("Body must be valid UTF-8 JSON") from None
                query = parse_qs(url.query, keep_blank_values=True)
                flag = query.get("dry_run", ["0"])
                if len(flag) != 1 or flag[0] not in ("0", "1"):
                    raise ValidationError("dry_run query parameter must be 0 or 1")
                # A URL preview request must never be overridden by body false.
                if "dry_run" in query and isinstance(args, dict):
                    args["dry_run"] = flag[0] == "1"
                result = registry.call(unquote(url.path[len("/tools/"):]), args,
                                       dry_run=flag[0] == "1",
                                       run_id=query.get("run_id", [None])[0])
                self.reply(200, result)
            except PreconditionError as exc:
                self.reply(409, {"error": str(exc), "type": type(exc).__name__})
            except UnknownToolError as exc:
                self.reply(404, {"error": str(exc), "type": type(exc).__name__})
            except ValidationError as exc:
                self.reply(400, {"error": str(exc), "type": type(exc).__name__})
            except ToolExecutionError as exc:
                self.reply(500, {"error": str(exc), "type": type(exc).__name__})
            except Exception:
                self.reply(500, {"error": "Internal server error"})

    return ThreadingHTTPServer((host, port), Handler)


def serve(registry, host="127.0.0.1", port=8000):
    with create_server(registry, host, port) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
