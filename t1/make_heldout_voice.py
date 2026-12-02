"""Held-out voice notes, written after the speech-recognition fixes in t1/extract.py were made.

The 13 files in tests/t1/media were also used to find and fix Whisper spellings (rupay, Sibal, Kaltak ...), so their
score is a tuned score. These six rows change every name, amount, phrasing and Kokoro voice, and are scored once with
no code change: `python -m t1.calibrate media --fixtures <out>` on a real SIE server.

    python -m t1.make_heldout_voice --out <dir>          # needs kokoro, numpy, soundfile
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import make_media_fixtures as mm

# new speaker names -> (Kokoro language code, Kokoro voice); none of these voices is used in tests/t1/media
HELDOUT_VOICES = {"Omkar": ("a", "am_fenrir"), "Priya": ("b", "bf_isabella"), "Kabir": ("a", "am_eric"),
                  "Dev": ("b", "bm_george"), "Meera": ("h", "hf_beta"), "Arjun": ("h", "hm_omega")}

# (id, voice, spoken, written ground truth, amount in paise, 12-digit reference)
HELDOUT_ROWS = (
    ("h01_en_utr", "Omkar",
     "Hi, Ganesh Hardware this side. Transferred 7450 rupees just now on Google Pay, UTR 3 1 8 2 7 6 5 4 0 9 1 2.",
     "Hi, Ganesh Hardware this side. Transferred 7450 rupees just now on Google Pay, UTR 318276540912.",
     745000, "318276540912"),
    ("h02_en_promise", "Priya",
     "This is Priya from Lakshmi Textiles. I will pay the balance of 3200 rupees on Friday.",
     "This is Priya from Lakshmi Textiles. I will pay the balance of 3200 rupees on Friday.", 320000, None),
    ("h03_hinglish_paid", "Kabir",
     "Haan ji, Sharma Electricals se baat kar raha hoon. Abhi 9800 rupaye transfer kar diye.",
     "Haan ji, Sharma Electricals se baat kar raha hoon. Abhi 9800 rupaye transfer kar diye.", 980000, None),
    ("h04_hinglish_promise", "Dev",
     "Bhaiya, Gupta General Store se hoon, parson tak 4500 rupaye bhej doonga.",
     "Bhaiya, Gupta General Store se hoon, parson tak 4500 rupaye bhej doonga.", 450000, None),
    ("h05_hi_deva_paid", "Meera",
     "नमस्ते, मैं वर्मा ट्रेडर्स से बात कर रही हूँ। मैंने 6200 रुपये भेज दिए हैं।",
     "नमस्ते, मैं वर्मा ट्रेडर्स से बात कर रही हूँ। मैंने 6200 रुपये भेज दिए हैं।", 620000, None),
    ("h06_hi_deva_promise", "Arjun",
     "राम मेडिकल स्टोर से बोल रहा हूँ, कल 1500 रुपये भेजूँगा।",
     "राम मेडिकल स्टोर से बोल रहा हूँ, कल 1500 रुपये भेजूँगा।", 150000, None),
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m t1.make_heldout_voice")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    mm._OPTS["voice_backend"] = "kokoro"
    mm.KOKORO_VOICES.update(HELDOUT_VOICES)
    rows = []
    for rid, voice, spoken, text, paise, ref in HELDOUT_ROWS:
        path = out / f"{rid}.wav"
        used = mm._speak(voice, spoken, path)
        rows.append({"id": rid, "form": "voice", "file": path.name, "voice": used, "text": text,
                     "amount_paise": paise, "reference": ref, "extract_from_text": True})
    total = sum((out / r["file"]).stat().st_size for r in rows)
    meta = {"label_source": "author", "synthetic": True, "held_out": True, "total_bytes": total,
            "voice_backend": "kokoro", "items": rows}
    (out / "expected.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(rows)} held-out voice files, {total} bytes, to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
