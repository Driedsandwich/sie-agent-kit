#!/usr/bin/env python3
"""Put a Track 1 run_summary.json into the data slot of viewer/t1_desk.html.

    python viewer/build_t1_desk.py --summary <run_summary.json> --out viewer/t1_desk.html

The page is one file with no outside requests. The slot is the script tag with id "summary"; running this again
replaces what is inside it, so the output file can also be used as the template.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SUMMARY = ROOT / "t1" / "results" / "live_2026-12-02" / "run_summary.json"
DEFAULT_TEMPLATE = ROOT / "viewer" / "t1_desk.html"
SLOT = re.compile(r'(<script id="summary" type="application/json">)(.*?)(</script>)', re.S)


def embed(summary: object) -> str:
    """JSON text that cannot close or confuse the surrounding script tag."""
    text = json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=False)
    text = text.replace("</", "<\\/").replace("<!--", "\\u003c!--")
    return re.sub(r"<(?=script)", "\\\\u003c", text, flags=re.I)


def build(template: str, summary: object) -> str:
    if len(SLOT.findall(template)) != 1:
        raise ValueError("the template needs exactly one script tag with id=\"summary\"")
    body = embed(summary)
    return SLOT.sub(lambda m: m.group(1) + "\n" + body + "\n" + m.group(3), template, count=1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--summary", type=Path, default=DEFAULT_SUMMARY, help="a run_summary.json")
    ap.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE, help="the page to fill (default: the output page itself)")
    ap.add_argument("--out", type=Path, default=DEFAULT_TEMPLATE)
    args = ap.parse_args(argv)
    summary = json.loads(args.summary.read_text(encoding="utf-8"))
    if not isinstance(summary, dict) or not isinstance(summary.get("cases"), list):
        print("not a run summary: no cases list", file=sys.stderr)
        return 2
    args.out.write_text(build(args.template.read_text(encoding="utf-8"), summary), encoding="utf-8")
    print(f"wrote {args.out} with {len(summary['cases'])} cases")
    return 0


if __name__ == "__main__":
    sys.exit(main())
