"""Build the synthetic voice / photo / PDF test material in tests/t1/media (macOS: uses `say`).

    python -m t1.make_media_fixtures [--out DIR] [--case-media-only]
        [--voice-backend say|kokoro] [--font PATH] [--devanagari-font PATH]

Published material should be built with `--voice-backend kokoro` (Kokoro-82M, Apache-2.0 weights) and openly licensed
fonts given with `--font` / `--devanagari-font` (e.g. DejaVu Sans, Noto Sans Devanagari, both free licences): the macOS
system voices are licensed for personal, non-commercial use only and may not be published or redistributed.

Everything is invented: shop names, payer names, amounts, dates and 12-digit reference numbers do not belong to
anyone. Voices come from the macOS `say` speech synthesiser (English and Hindi voices that are installed are used;
a missing Hindi voice drops the Hindi clips). Pictures are drawn with Pillow; the text-layer PDF is written by hand
so no PDF writer is needed. `expected.json` records, for each file, the written ground truth plus the amount (paise)
and 12-digit reference a reader should find. The files together stay below 3 MB.

Voice rows give the ground truth in written form (`text`) and the sentence handed to the synthesiser (`spoken`),
which differs only by spacing the digits of a reference number.

The three `c0N_*` files are the live inputs of demo cases 02, 03 and 04 (`t1/demo_cases/`): what they say or show is the
same text as the pre-processed stand-ins in `t1/demo_cases/preprocessed/`, with payer names that exist in the synthetic
ledger. Their rows carry a `case_id`. `--case-media-only` writes just those three files and merges their rows into
`expected.json`, leaving every other file untouched (a full run rewrites all audio, which is not byte-stable).
The Hindi picture is drawn by the macOS text engine through a small Swift program (Pillow here has no complex-script
layout, so conjuncts such as ट्र would come out broken).
"""
from __future__ import annotations

import argparse
import io
import json
import random
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parents[1] / "tests" / "t1" / "media"
MAX_TOTAL_BYTES = 3 * 1024 * 1024
# A font with the rupee sign U+20B9 first; later ones only keep the script usable elsewhere (the pictures then use "Rs.").
FONT_CANDIDATES = ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Georgia.ttf",
                   "/Library/Fonts/Arial Unicode.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
RUPEE = "₹"
_OPTS = {"voice_backend": "say", "font": None, "devanagari_font": None}

# say voice -> (Kokoro language code, Kokoro voice). Kokoro has no Indian-English voice; Hinglish is read by an
# English voice, Devanagari by a Hindi voice.
KOKORO_VOICES = {"Aman": ("a", "am_michael"), "Tara": ("b", "bf_emma"), "Rishi": ("a", "am_adam"),
                 "Lekha": ("h", "hf_alpha")}
_KOKORO = {}


def _speak(voice: str, text: str, path: Path) -> str:
    """Write 16 kHz mono 16-bit WAV of `text`; returns the voice actually used."""
    if _OPTS["voice_backend"] == "say":
        subprocess.run(["say", "-v", voice, "--file-format=WAVE", "--data-format=LEI16@16000", "-o", str(path), text],
                       check=True)
        return voice
    import numpy as np
    import soundfile as sf
    from kokoro import KPipeline
    lang, kvoice = KOKORO_VOICES[voice]
    if lang not in _KOKORO:
        _KOKORO[lang] = KPipeline(lang_code=lang, repo_id="hexgrad/Kokoro-82M")
    audio = np.concatenate([np.asarray(a, dtype=np.float32) for _, _, a in _KOKORO[lang](text, voice=kvoice)])
    n = int(len(audio) * 16000 / 24000)            # Kokoro writes 24 kHz; linear resample to 16 kHz
    audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio)
    sf.write(str(path), audio, 16000, subtype="PCM_16")
    return f"kokoro:{kvoice}"

# (id, voice, spoken, written ground truth, amount in paise, 12-digit reference)
VOICE_ROWS = (
    ("v01_en_amount_ref", "Aman",
     "Hello, this is Sample Kirana Store. I sent 5000 rupees by UPI today. The reference number is "
     "4 0 1 2 3 4 5 6 7 8 9 0.",
     "Hello, this is Sample Kirana Store. I sent 5000 rupees by UPI today. The reference number is 401234567890.",
     500000, "401234567890"),
    ("v02_en_promise", "Tara",
     "Sample Kirana Store here. I will send 2500 rupees tomorrow.",
     "Sample Kirana Store here. I will send 2500 rupees tomorrow.", 250000, None),
    ("v03_hinglish", "Rishi",
     "Namaste, main Demo Kirana se bol raha hoon. Maine aaj 5000 rupaye bhej diye hain.",
     "Namaste, main Demo Kirana se bol raha hoon. Maine aaj 5000 rupaye bhej diye hain.", 500000, None),
    ("v04_hi_deva", "Lekha",
     "नमस्ते, मैं डेमो किराना से बोल रहा हूँ। मैंने आज 5000 रुपये भेज दिए हैं।",
     "नमस्ते, मैं डेमो किराना से बोल रहा हूँ। मैंने आज 5000 रुपये भेज दिए हैं।", 500000, None),
    ("v05_en_ref", "Aman",
     "Payment of 12500 rupees has been credited. UPI reference 5 0 2 3 4 5 6 7 8 9 0 1.",
     "Payment of 12500 rupees has been credited. UPI reference 502345678901.", 1250000, "502345678901"),
)


# --- demo-case media (one file per non-text demo case) ------------------------------------------------------
CASE_VOICE = ("c02_voice_hinglish", "Rishi", "case_02_voice_hinglish",
              "Namaste, main Lantern Supply se bol raha hoon. Kal tak 1180 rupaye bhej dunga.",
              "Namaste, main Lantern Supply se bol raha hu. Kal tak 1,180 rupaye bhej dunga.", 118000, None)
CASE_PHOTO_LINES = (("भुगतान सफल", 48, (20, 120, 60)), ("₹ १,१८०", 64, (0, 0, 0)),
                    ("भेजने वाला: ज़ेड ट्रेडर्स", 36, (40, 40, 40)), ("UPI संदर्भ: 504813277702", 36, (40, 40, 40)))
CASE_PDF_LINES = ["Synthetic Bank - Statement of account", "Date Narration Credit",
                  "12/02/2025 NEFT-N0012-SYNTHETIC ZED KITE TRADERS-INV A:C03 Rs 1,300.00"]
DEVANAGARI_FONT = "KohinoorDevanagari-Regular"
_SWIFT_RENDER = r"""
import AppKit
import Foundation
// stdin: JSON {width,height,bg,x,y,gap,font,lines:[{text,size,color}]}; argv[1]: output PNG.
let spec = try! JSONSerialization.jsonObject(with: FileHandle.standardInput.readDataToEndOfFile()) as! [String: Any]
let width = spec["width"] as! Int, height = spec["height"] as! Int
let bg = spec["bg"] as! [Double]
let x = spec["x"] as! Double, gap = spec["gap"] as! Double
var y = spec["y"] as! Double
let fontName = spec["font"] as! String
guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height, bitsPerSample: 8,
                                 samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                 bytesPerRow: 0, bitsPerPixel: 0) else { fatalError("bitmap") }
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
NSColor(deviceRed: bg[0]/255, green: bg[1]/255, blue: bg[2]/255, alpha: 1).setFill()
NSRect(x: 0, y: 0, width: width, height: height).fill()
for line in spec["lines"] as! [[String: Any]] {
    let size = line["size"] as! Double
    let c = line["color"] as! [Double]
    guard let font = NSFont(name: fontName, size: size) else { fatalError("font not found: " + fontName) }
    let attrs: [NSAttributedString.Key: Any] = [.font: font,
        .foregroundColor: NSColor(deviceRed: c[0]/255, green: c[1]/255, blue: c[2]/255, alpha: 1)]
    let s = NSAttributedString(string: line["text"] as! String, attributes: attrs)
    s.draw(at: NSPoint(x: x, y: Double(height) - y - s.size().height))
    y += s.size().height + gap
}
NSGraphicsContext.restoreGraphicsState()
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
"""


def _render_devanagari(lines, path: Path, size=(760, 520), bg=(245, 250, 247)) -> None:
    if _OPTS["devanagari_font"]:                   # Pillow with the raqm layout engine shapes conjuncts correctly
        if not ImageFont.core.HAVE_RAQM:
            raise SystemExit("--devanagari-font needs Pillow built with raqm (complex-script layout)")
        img = Image.new("RGB", size, tuple(bg))
        d, y = ImageDraw.Draw(img), 50
        for text, px, colour in lines:
            f = ImageFont.truetype(_OPTS["devanagari_font"], px, layout_engine=ImageFont.Layout.RAQM)
            d.text((40, y), text, font=f, fill=tuple(colour))
            y += px + 20
        img.save(path)
        return
    import tempfile
    spec = {"width": size[0], "height": size[1], "bg": list(bg), "x": 40, "y": 50, "gap": 20,
            "font": DEVANAGARI_FONT, "lines": [{"text": t, "size": px, "color": list(c)} for t, px, c in lines]}
    with tempfile.TemporaryDirectory() as tmp:
        src, exe = Path(tmp) / "render.swift", Path(tmp) / "render"
        src.write_text(_SWIFT_RENDER, encoding="utf-8")
        subprocess.run(["swiftc", "-O", "-o", str(exe), str(src)], check=True, capture_output=True)
        subprocess.run([str(exe), str(path)], input=json.dumps(spec, ensure_ascii=False).encode("utf-8"), check=True)


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in ((_OPTS["font"],) if _OPTS["font"] else FONT_CANDIDATES):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    raise SystemExit("no usable TrueType font found; edit FONT_CANDIDATES")


def _has_glyph(font: ImageFont.FreeTypeFont, ch: str) -> bool:
    """True when `ch` is drawn as a real glyph, not the font's missing-glyph box."""
    def pixels(c: str) -> bytes:
        img = Image.new("L", (64, 64), 0)
        ImageDraw.Draw(img).text((8, 8), c, font=font, fill=255)
        return img.tobytes()
    return pixels(ch) != pixels("￿") and any(pixels(ch))


def _rupee(font: ImageFont.FreeTypeFont) -> str:
    return RUPEE if _has_glyph(font, RUPEE) else "Rs."


def _draw_lines(lines: list[tuple[str, int, tuple[int, int, int]]], size: tuple[int, int], bg=(255, 255, 255),
                x: int = 40, y: int = 60, gap: int = 22) -> Image.Image:
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    for text, px, colour in lines:
        f = _font(px)
        d.text((x, y), text, font=f, fill=colour)
        y += px + gap
    return img


def make_voice(out: Path) -> list[dict]:
    if _OPTS["voice_backend"] == "say":
        voices = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, check=True).stdout
        installed = {line.split()[0] for line in voices.splitlines() if line.strip()}
    else:
        installed = set(KOKORO_VOICES)
    rows = []
    for rid, voice, spoken, text, paise, ref in VOICE_ROWS:
        if voice not in installed:
            print(f"skip {rid}: voice {voice} is not installed", file=sys.stderr)
            continue
        path = out / f"{rid}.wav"
        used = _speak(voice, spoken, path)
        rows.append({"id": rid, "form": "voice", "file": path.name, "voice": used, "text": text,
                     "amount_paise": paise, "reference": ref, "extract_from_text": True})
    return rows


def make_photos(out: Path) -> list[dict]:
    f = _font(30)
    r = _rupee(f)
    rows = []

    # 1: clean payment-success screen
    lines1 = [("Payment Successful", 44, (20, 120, 60)), (f"{r} 7,850", 64, (0, 0, 0)),
              ("Paid to Demo Traders", 30, (40, 40, 40)), ("UPI Ref No: 301234567891", 30, (40, 40, 40)),
              ("14 Nov 2026, 10:42 AM", 30, (40, 40, 40)), ("From: Sample Customer A", 30, (40, 40, 40))]
    img = _draw_lines(lines1, (640, 640), bg=(245, 250, 247))
    img.save(out / "p01_upi_success.png")
    text1 = "\n".join(t for t, _, _ in lines1)
    rows.append({"id": "p01_upi_success", "form": "photo", "file": "p01_upi_success.png", "text": text1,
                 "amount_paise": 785000, "reference": "301234567891", "extract_from_text": True})

    # 2: bank-style credit alert, small text, several numbers
    lines2 = [("DEMO BANK  |  Credit Alert", 34, (10, 40, 110)), ("INR 15,000.00 credited to A/c XX1234", 28, (0, 0, 0)),
              ("Narration: UPI/CR/412345678902/SAMPLE STORES/", 26, (0, 0, 0)),
              ("Date: 15-11-2026   Avl Bal: INR 2,31,450.75", 26, (0, 0, 0))]
    img = _draw_lines(lines2, (900, 330), bg=(250, 250, 250))
    img.save(out / "p02_bank_alert.png")
    rows.append({"id": "p02_bank_alert", "form": "photo", "file": "p02_bank_alert.png",
                 "text": "\n".join(t for t, _, _ in lines2), "amount_paise": 1500000, "reference": "412345678902",
                 "extract_from_text": True})

    # 3: phone-camera-like JPEG: tilted, soft, noisy, Indian digit grouping
    lines3 = [("Payment received", 40, (20, 20, 20)), (f"Rs. 2,40,000/-", 60, (0, 0, 0)),
              ("Ref 503456789013", 34, (30, 30, 30)), ("From Demo Wholesale Co", 30, (30, 30, 30))]
    base = _draw_lines(lines3, (640, 420), bg=(238, 236, 228))
    rng = random.Random(7)
    px = base.load()
    for _ in range(9000):
        x, y = rng.randrange(base.width), rng.randrange(base.height)
        v = rng.randrange(-28, 28)
        c = px[x, y]
        px[x, y] = tuple(max(0, min(255, ch + v)) for ch in c)
    img = base.rotate(1.6, resample=Image.BICUBIC, expand=True, fillcolor=(238, 236, 228)).filter(
        ImageFilter.GaussianBlur(0.7))
    img.save(out / "p03_camera_jpeg.jpg", quality=72)
    rows.append({"id": "p03_camera_jpeg", "form": "photo", "file": "p03_camera_jpeg.jpg",
                 "text": "\n".join(t for t, _, _ in lines3), "amount_paise": 24000000, "reference": "503456789013",
                 "extract_from_text": True})
    return rows


def _text_pdf(lines: list[str]) -> bytes:
    """A one-page PDF with a real text layer (Helvetica; ASCII only)."""
    content = ["BT", "/F1 14 Tf", "50 780 Td", "20 TL"]
    for line in lines:
        esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content.append(f"({esc}) Tj T*")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def make_pdfs(out: Path) -> list[dict]:
    lines_a = ["TAX INVOICE", "Invoice total: Rs. 18,500.00", "Invoice No: INV-2026-0042",
               "Billed to: Demo Wholesale Co", "Payment reference: 601234567893", "Date: 16 Nov 2026"]
    (out / "d01_invoice_text.pdf").write_bytes(_text_pdf(lines_a))

    r = _rupee(_font(30))
    lines_b = [("TAX INVOICE", 56, (0, 0, 0)), (f"Invoice total: {r} 9,600.00", 40, (0, 0, 0)),
               ("Invoice No: INV-2026-0043", 34, (0, 0, 0)), ("Billed to: Sample Stores", 34, (0, 0, 0)),
               ("Payment reference: 701234567894", 34, (0, 0, 0)), ("Date: 17 Nov 2026", 34, (0, 0, 0))]
    img = _draw_lines(lines_b, (1240, 760), x=70, y=80, gap=40)
    buf = io.BytesIO()
    img.save(buf, format="PDF", resolution=150.0)        # a picture only: no text layer
    (out / "d02_invoice_scan.pdf").write_bytes(buf.getvalue())
    return [
        {"id": "d01_invoice_text", "form": "pdf", "file": "d01_invoice_text.pdf", "text": "\n".join(lines_a),
         "amount_paise": 1850000, "reference": "601234567893", "extract_from_text": True, "text_layer": True},
        {"id": "d02_invoice_scan", "form": "pdf", "file": "d02_invoice_scan.pdf",
         "text": "\n".join(t for t, _, _ in lines_b), "amount_paise": 960000, "reference": "701234567894",
         "extract_from_text": True, "text_layer": False},
    ]


def make_case_media(out: Path) -> list[dict]:
    """The three files the live demo reads: a Hinglish voice note, a Hindi payment screenshot, a bank-statement PDF."""
    rid, voice, case_id, spoken, text, paise, ref = CASE_VOICE
    path = out / f"{rid}.wav"
    used = _speak(voice, spoken, path)
    rows = [{"id": rid, "case_id": case_id, "form": "voice", "file": path.name, "voice": used, "text": text,
             "amount_paise": paise, "reference": ref, "extract_from_text": True}]
    _render_devanagari(CASE_PHOTO_LINES, out / "c03_photo_hindi.png")
    rows.append({"id": "c03_photo_hindi", "case_id": "case_03_photo_hindi", "form": "photo", "file": "c03_photo_hindi.png",
                 "text": "\n".join(t for t, _, _ in CASE_PHOTO_LINES), "amount_paise": 118000,
                 "reference": "504813277702", "extract_from_text": True})
    (out / "c04_bank_statement.pdf").write_bytes(_text_pdf(CASE_PDF_LINES))
    rows.append({"id": "c04_bank_statement", "case_id": "case_04_pdf_overpayment", "form": "pdf",
                 "file": "c04_bank_statement.pdf", "text": "\n".join(CASE_PDF_LINES), "amount_paise": 130000,
                 "reference": None, "extract_from_text": True, "text_layer": True})
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m t1.make_media_fixtures")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--case-media-only", action="store_true",
                    help="write only the three demo-case files and merge their rows into expected.json")
    ap.add_argument("--voice-backend", choices=("say", "kokoro"), default="say")
    ap.add_argument("--font", help="TrueType font for Latin text and the rupee sign (e.g. DejaVuSans.ttf)")
    ap.add_argument("--devanagari-font", help="TrueType font for Devanagari, drawn with Pillow + raqm")
    args = ap.parse_args(argv)
    _OPTS.update(voice_backend=args.voice_backend, font=args.font, devanagari_font=args.devanagari_font)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.case_media_only:
        meta = json.loads((out / "expected.json").read_text(encoding="utf-8"))
        new = make_case_media(out)
        ids = {r["id"] for r in new}
        rows = [r for r in meta["items"] if r["id"] not in ids] + new
    else:
        rows = [*make_voice(out), *make_photos(out), *make_pdfs(out), *make_case_media(out)]
    total = sum((out / r["file"]).stat().st_size for r in rows)
    if total > MAX_TOTAL_BYTES:
        raise SystemExit(f"media is {total} bytes; the limit is {MAX_TOTAL_BYTES}")
    meta = {"label_source": "author", "synthetic": True, "total_bytes": total,
            "voice_backend": args.voice_backend, "font": Path(args.font).name if args.font else None,
            "devanagari_font": Path(args.devanagari_font).name if args.devanagari_font else None, "items": rows}
    (out / "expected.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(rows)} files, {total} bytes, to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
