# Surface implementation report

Implemented the shared tool registry with standard-library schema validation,
pure write previews, record-version precondition checks, serialized commits,
credential redaction, and trace recording. Added localhost REST, optional MCP
stdio, a standalone local JSONL viewer, and a reproducible two-tool mock demo.
The core, mock kit, ToolSpec, and package configuration are unchanged.

Validation on Python 3.13.18:

- Full pytest suite with MCP 2.3.0: **243 passed, 8 xfailed**.
- Full pytest suite without the SDK: **241 passed, 2 skipped, 8 xfailed**.
- MCP compatibility tests with SDK 1.26.0: **2 passed, 1 skipped**; the skip is
  the v2-only in-process Client test. Real stdio listing/calling passes on both.
- The demo's stdout is byte-for-byte identical across two fresh processes.
- REST tests use ephemeral loopback ports; surface tests forbid external
  socket connections. Viewer JavaScript behavior is checked using Node and a
  minimal DOM, including totals, run filtering, malformed input, and safe text.
- No absolute home-directory paths occur in the deliverable files.

MCP target: **official Python SDK 2.3.0**. Consulted documentation:

- https://modelcontextprotocol.io/docs/develop/build-server
- https://github.com/modelcontextprotocol/python-sdk/blob/main/README.md
- https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/

Design assumptions: write functions must keep previews pure and enumerate all
record dependencies. One registry serializes planning and commit; independent
writers need backend compare-and-swap or a shared transaction lock. Preconditions
check record versions, not authorization of a specific argument set. The plain
viewer has automated JavaScript checks but was not manually tested in a browser.

The artifact directory contains the allowed paths as a repository overlay; it
uses the existing repository's core and mockkit. See README.md in this directory
for the callable contract and usage.
