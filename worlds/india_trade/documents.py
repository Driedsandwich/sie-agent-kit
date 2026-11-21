"""Deterministic SVG documents and optional Pillow previews, without SVG engines."""
from html import escape
from pathlib import Path
from base64 import b64encode

WIDTH, HEIGHT = 800, 880
FONT_PATH = Path(__file__).parent / "assets" / "NotoSansDevanagari.ttf"


def money(paise):
    return f"{paise // 100}.{paise % 100:02d}"


def render_invoice(invoice, supplier, recipient, *, hindi=False, stamp=False,
                   handwritten=False):
    """Return the image and grader-only text-region annotations in SVG pixels.

    Regions are layout rectangles, not font-dependent tight glyph boxes.
    Every rendered text node has a corresponding annotation.
    """
    rows = [
        ("title", "काल्पनिक कर बिल" if hindi else "SYNTHETIC TAX INVOICE"),
        ("supplier_name", supplier["name"]),
        ("supplier_gstin", supplier["gstin"]),
        ("recipient_name", recipient["name"]),
        ("recipient_gstin", recipient["gstin"]),
        ("invoice_number", invoice["id"]),
        ("invoice_date", invoice["date"]),
        ("item", invoice["lines"][0]["item_id"]),
        ("quantity", str(invoice["lines"][0]["quantity"])),
        ("unit", invoice["lines"][0]["unit"]),
        ("taxable_value", money(invoice["taxable_paise"])),
        ("central_tax", money(invoice["cgst_paise"])),
        ("state_tax", money(invoice["sgst_paise"])),
        ("integrated_tax", money(invoice["igst_paise"])),
        ("total", money(invoice["total_paise"])),
    ]
    if stamp:
        rows.append(("stamp", "जाँच की गई" if hindi else "CHECKED • SYNTHETIC"))
    fields = []
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">',
             '<rect width="800" height="880" fill="white"/>',
             '<rect x="16" y="16" width="768" height="848" fill="none" stroke="#263238"/>']
    if hindi:
        encoded_font = b64encode(FONT_PATH.read_bytes()).decode("ascii")
        parts.append('<style>@font-face {font-family: IndiaTradeDevanagari; src: url(data:font/ttf;base64,'
                     + encoded_font + ') format("truetype");}</style>')
    for index, (key, value) in enumerate(rows):
        y = 32 + index * 49
        bbox = [32, y, 736, 42]
        style = "handwritten" if handwritten and key == "total" else "printed"
        font = "cursive" if style == "handwritten" else "IndiaTradeDevanagari, sans-serif" if hindi else "sans-serif"
        colour = "#244c99" if style == "handwritten" else "#222222"
        if key == "stamp":
            colour = "#9c2525"
            parts.append(f'<rect x="28" y="{y}" width="744" height="42" fill="none" stroke="{colour}" stroke-width="2"/>')
        label = f"{key}: {value}"
        parts.append(f'<text x="36" y="{y + 28}" font-family="{font}" font-size="20" font-style="{"italic" if style == "handwritten" else "normal"}" fill="{colour}">{escape(label)}</text>')
        fields.append({"name": key, "value": value, "text": label,
                       "bbox": bbox, "style": style})
    parts.append('</svg>')
    return {"svg": "\n".join(parts) + "\n", "width": WIDTH, "height": HEIGHT}, fields


def write_documents(documents, ground_truth, directory, *, png=True, font_path=None):
    """Always write SVG. Pillow, when importable, draws matching layout PNGs.

    Uses the bundled Devanagari font, or a caller-supplied replacement.
    PNG bytes are deliberately excluded from canonical world serialization.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    try:
        if not png:
            raise ImportError
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        Image = None
    written = []
    for name, document in sorted(documents.items()):
        path = directory / f"{name}.svg"
        path.write_text(document["svg"], encoding="utf-8", newline="\n")
        written.append(path.name)
        if Image is None:
            continue
        canvas = Image.new("RGB", (WIDTH, HEIGHT), "white")
        draw = ImageDraw.Draw(canvas)
        try:
            font = ImageFont.truetype(str(font_path or FONT_PATH), 20)
        except OSError:
            font = ImageFont.load_default()
        draw.rectangle((16, 16, 784, 864), outline="#263238")
        for field in ground_truth[name]:
            x, y, width, height = field["bbox"]
            colour = "#244c99" if field["style"] == "handwritten" else "#222222"
            if field["name"] == "stamp":
                colour = "#9c2525"
                draw.rectangle((x - 4, y, x + width + 4, y + height), outline=colour, width=2)
            try:
                draw.text((x + 4, y + 6), field["text"], font=font, fill=colour)
            except UnicodeEncodeError:
                draw.text((x + 4, y + 6), field["text"].encode("ascii", "replace").decode(), font=font, fill=colour)
        canvas.save(directory / f"{name}.png", format="PNG")
        written.append(f"{name}.png")
    return written
