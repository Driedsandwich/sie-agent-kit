# Synthetic test media

Every file here is synthetic: shop names, payer names, amounts, dates and reference numbers are invented.
Built with `python -m t1.make_media_fixtures --voice-backend kokoro --font DejaVuSans.ttf --devanagari-font NotoSansDevanagari.ttf`.

| What | Made with | Licence of the tool or asset |
|---|---|---|
| `*.wav` voice notes | Kokoro-82M text-to-speech (`hexgrad/Kokoro-82M`) | Apache-2.0 |
| Latin text and the rupee sign in pictures and the scanned PDF | DejaVu Sans | Bitstream Vera / DejaVu free licence |
| Devanagari text in `c03_photo_hindi.png` | Noto Sans Devanagari (google/fonts, `ofl/notosansdevanagari`) | SIL Open Font License 1.1 |
| Pictures, PDFs | Pillow (raqm layout) and a hand-written PDF | — |

`expected.json` holds the written ground truth for each file. macOS system voices are not used for published
material: their licence allows personal, non-commercial use only.
