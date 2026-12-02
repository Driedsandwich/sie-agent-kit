# Track 1 operator desk — design notes

## Requirements (4 lines)
- **Who looks**: the owner or clerk of a small wholesale shop who reads payment messages, and a judge watching a 3-minute demo.
- **What they should understand**: every message went input → record → match → decision → reply, each step shows the
  evidence it used, and the agent asks or stops instead of guessing.
- **First three things seen**: what came in (form and language), the decision with the rule that fired, and whether the
  reply was sent or is waiting for a person.
- **Next action**: open the item that waits for a person and approve or send back its reply (in this static page the
  buttons only record the choice locally; nothing is sent and no money moves).

## Skeleton (mock B, chosen 2026-12-02)
Left rail: the five cases as a queue (form icon, language, status). Main: one case as five step cards in a row
(1 Input, 2 Record, 3 Match, 4 Decision, 5 Reply) joined by arrows; under them a run strip (models called, SIE time,
LLM calls, met expectation). On a phone the five cards stack vertically and the rail becomes a top selector.

## Palette (A "Indigo and saffron")
Chosen from four directions (B slate + teal, C dark navy + marigold, D monochrome + red). Reason: a near-complementary
blue/orange pair with a large value gap, distinguishable for common colour-vision types; saffron is reserved for
"a person is needed" so it carries meaning, not decoration. Status is never colour alone: each status also has an icon
and a word.

| Token | Light | Dark | Use |
|---|---|---|---|
| `--paper` | `#F7F4EC` | `#14161C` | page background |
| `--card` | `#FFFFFF` | `#1D2029` | step cards |
| `--ink` | `#1E2340` | `#E8E6F0` | text |
| `--ink-2` | `#5A607A` | `#A3A7BC` | secondary text |
| `--indigo` | `#2E3A8C` | `#8E9BFF` | primary accent, links, the flow arrows |
| `--saffron` | `#E08A00` | `#FFB23E` | waiting for a person (approve / review / ask back) |
| `--leaf` | `#2F7D4F` | `#6CCB92` | sent / reconciled |
| `--stop` | `#B3261E` | `#FF8A80` | blocked by the guard |
| `--rule` | `#E4DFD2` | `#2C303B` | hairlines |

Type: system UI stack for Latin; `"Noto Sans Devanagari", "Kohinoor Devanagari"` before the UI stack so Hindi renders;
numbers in tabular figures. Sizes 13 / 15 / 18 / 28 px. Spacing on a 4 px grid (8, 12, 16, 24, 32).

## Rules for the page
- Data comes only from `run_summary.json` (the per-case rows and totals). Nothing on the page is invented; a field
  the summary does not carry is not shown.
- First screen says what to press first ("Pick an item on the left; the one marked *needs you* is waiting") and that
  pressing does not send anything or move money.
- Works offline as one file; no external requests.
