# SIE wire format for voice, photos and PDFs (as used by `t1/transcribe.py`)

Read on 2026-12-02 from the `main` branch of https://github.com/superlinked/sie (commit not pinned; files were read through
the GitHub contents API, the repository page through a page fetch) and the public reference page
https://superlinked.com/docs/reference/api. **This note was written before any live run**; what was later measured on a real CPU server is at the end. Statements name the file they come from; a statement without a source is marked as a choice or unknown.
Base for the file names below: `https://github.com/superlinked/sie/blob/main/packages/sie_server/`

## Files read

- `src/sie_server/types/inputs.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/types/inputs.py
- `src/sie_server/types/requests.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/types/requests.py
- `src/sie_server/api/extract.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/api/extract.py (lines up to about 420 only)
- `src/sie_server/api/options.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/api/options.py (docstrings and signatures)
- `src/sie_server/api/openai_audio.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/api/openai_audio.py (only the router and the route line)
- `src/sie_server/core/preprocessor/audio.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/core/preprocessor/audio.py (the Python wrapper; the Rust decoder was not read)
- `src/sie_server/adapters/whisper/adapter.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/adapters/whisper/adapter.py
- `src/sie_server/adapters/lighton_ocr/adapter.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/adapters/lighton_ocr/adapter.py
- `src/sie_server/adapters/sglang_vision_extract/adapter.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/adapters/sglang_vision_extract/adapter.py
- `src/sie_server/adapters/florence2/__init__.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/src/sie_server/adapters/florence2/__init__.py (module docstring only)
- `tests/adapters/test_florence2.py` — https://github.com/superlinked/sie/blob/main/packages/sie_server/tests/adapters/test_florence2.py (a grep around `<OCR>`)
- model yamls under https://github.com/superlinked/sie/tree/main/packages/sie_server/models : `openai__whisper-large-v3-turbo.yaml`,
  `lightonai__LightOnOCR-2-1B.yaml`, `microsoft__Florence-2-base.yaml`, and the `profiles:` part of `nvidia__parakeet-tdt-0.6b-v3.yaml`
  and `ibm-granite__granite-speech-5.0-2b.yaml`. The yamls of GLM-OCR and PaddleOCR-VL-1.5 were **not** read.
- https://github.com/superlinked/sie (README, through a page fetch of the repository page: model families, the `sglang-vision-extract`
  image note, the OpenAI-compatible route names)

## Route and envelope

- `POST {SIE_BASE_URL}/v1/extract/{model}` with `Content-Type: application/json`. The model id keeps its `/`
  (`/v1/extract/openai/whisper-large-v3-turbo`). Source: `api/extract.py`
  (route `/extract/{model:path}` under prefix `/v1`) and https://superlinked.com/docs/reference/api.
- The response is msgpack by default; `Accept: application/json` returns JSON (same file, docstring: "Returns msgpack by
  default, JSON if Accept header requests it"). `t1` always sends the header.
- Body: `{"items": [Item], "params": {...}}` (`params` optional). `ExtractParams` has `labels`, `output_schema`,
  `instruction`, `options`. Source: `types/requests.py`. Whisper raises on `labels` / `output_schema` and on unknown options
  (`adapters/whisper/adapter.py`; the other speech adapters were not read), so `t1` sends no `params` unless the config gives
  options for that model.
- Auth: `Authorization: Bearer <key>` when `SIE_API_KEY` is set. The only basis is the existing `agentkit/sie.py` of this repo;
  no SIE source or page about authentication was read for this note.

## Item fields (JSON wire format)

Source: `types/inputs.py`.

| field    | shape | note |
|----------|-------|------|
| `audio`  | `{"data": <base64 string>, "format": "wav", "sample_rate": 16000}` | strict struct: **unknown fields are rejected**; `format` and `sample_rate` optional |
| `images` | `[{"data": <base64 string>, "format": "png"}]` | `format`: `jpeg` / `png` / `webp` per the reference page; inferred when absent |
| `document` | `{"data": <base64>, "format": "pdf"}` | documented for "composite-document extractors" (e.g. Docling); none of the models whose yaml or adapter was read take it (GLM-OCR and PaddleOCR-VL yamls were not read) |
| `id`, `text`, `metadata` | optional | `id` is echoed; the server numbers items `item-N` when absent |

- Bytes are **base64 strings in JSON** (code comment on `Item`: msgspec base64-decodes `data` on the JSON path, "matching the
  msgpack path", issue #1026; `media_bytes()` error text: "base64 JSON strings must be decoded to bytes"). The public reference
  page does not say this (it only says msgpack keeps binary and never mentions base64) — the code is the basis.
- A declared `audio.sample_rate` that differs from the decoded rate is a 400 (`core/preprocessor/audio.py`), so `t1` sends the
  rate read from the WAV header, or none for other containers.
- Audio is decoded and resampled by a Rust extension (`core/preprocessor/audio.py`). The list of containers it can decode was
  **not read**. `t1` sends 16 kHz mono 16-bit WAV in the fixtures and passes the file-suffix as `format` for other files.
  Length limit: a comment in `nvidia__parakeet-tdt-0.6b-v3.yaml` says the longest accepted request is 12 minutes.
- Request body limit for extract: 34 MiB (comment in `types/inputs.py`); `t1` refuses media files over 24 MiB (base64 adds a third).

## Where the text is in the response

JSON response: `{"model": ..., "items": [ExtractResult]}`; `ExtractResult` has `id`, `entities`, `relations`,
`classifications`, `objects`, `data`, and `error` (`{code, message}`) when that item failed. Source: `api/extract.py`
(`_build_response`).

- **Whisper** (`openai/whisper-large-v3-turbo`): `items[0].data = {"text", "language", "duration_ms"}`, `entities` empty.
  Source: `adapters/whisper/adapter.py` (`_transcript_data`). Runtime options accepted: `language`, `temperature`,
  `timestamp_granularities`; any other option raises. `instruction` becomes a prompt. Yaml: `inputs.audio: true`, `tasks.extract: {}`.
  `t1` leaves `language` unset (automatic detection).
- **LightOnOCR-2-1B** (`lightonai/LightOnOCR-2-1B`): one entity, `entities[0] = {"text": <markdown>, "label": "markdown", "score": 1.0}`.
  Source: `adapters/lighton_ocr/adapter.py` (`_convert_output`) and `adapters/sglang_vision_extract/adapter.py` (default profile; label
  `markdown` unless a task maps it elsewhere). Its yaml has two profiles: **`default` = SGLang** adapter (`sglang_vision_extract`; the
  `sglang-vision-extract` image requirement is from the README summary — the README text itself was not read) and **`transformers`** (`LightOnOCRAdapter`, no SGLang). A profile is chosen
  with `params.options.profile` (`api/options.py`: "The `profile` key is consumed here"). On a server without the SGLang image set
  `"model_options": {"lightonai/LightOnOCR-2-1B": {"profile": "transformers"}}` in `domains/receivables.json`.
  The SGLang adapter with page metering needs **exactly one image per item**, so `t1` sends one page per item and one item per request.
- **Florence-2** (`microsoft/Florence-2-base`): the yaml default task is object detection (`<OD>`); OCR needs `options: {"task": "<OCR>"}`
  (yaml comment and `tests/adapters/test_florence2.py`). Where the OCR text sits in the response (entity label, `data`) was **not read**;
  `t1` joins all `entities[*].text` when `data.text` is absent.
- **Parakeet, Granite Speech, GLM-OCR, PaddleOCR-VL**: only their yaml names and the existence of their adapters were seen. Output shape
  and options are **unknown**; `t1` reads `data.text` first and falls back to the joined entity texts, which fits the two shapes above.

The extraction in `t1/transcribe.py::_text_of` does exactly that and raises `IntakeUnavailable` for an item `error`, an empty text or an
unexpected body.

## Other routes seen, not used

- `POST /v1/audio/transcriptions` (OpenAI-compatible, `api/openai_audio.py` line 421, multipart upload). Its form fields were not read.
- `/v1/chat/completions`, `/v1/responses` etc. (README): chat, not transcription.

## Choices of `t1` that are not from SIE's source

- Retries: HTTP 429 and 503 up to 3 times, waiting `Retry-After` seconds (capped at 60) or 2^attempt seconds. `agentkit/sie.py` retries
  only 429; 503 ("Model not loaded or service unavailable", `api/extract.py` response table) is added because a first call can hit a model
  that is still loading. Not confirmed on a real server.
- PDF: text layer first through `pypdfium2` (no model call when at least `media.pdf.min_text_chars` characters exist); otherwise each page
  (up to `max_pages`) is rendered to PNG at `render_scale` and sent to the image model as its own request. SIE's own `document` input is not
  used because no model in the task's list accepts it.
- Language: the server's language name is not copied to `Transcription.language`; `Intake` decides it from the script (`detect_language`),
  which keeps the value inside `schema.LANGUAGES`.

## Running it for real (the parent does this on a machine that has the models)

```
export SIE_BASE_URL=http://<host>:<port>          # or SIE_API_KEY for serverless
export SIE_TIMEOUT=600                            # CPU servers can take minutes for the first call of a model
pip install pypdfium2 pillow                      # optional: PDF text layer / page rendering and image conversion
python -m t1.calibrate media --out /path/to/media_report.json
python -m t1.calibrate media --voice-model nvidia/parakeet-tdt-0.6b-v3 --image-model microsoft/Florence-2-base --out ...
```

The synthetic material is rebuilt with `python -m t1.make_media_fixtures` (macOS `say` and Pillow).

## Reading the calibration report

Voice ground truth is the sentence as written, with the reference number as one digit string; a speech model may write numbers
differently. `reference_ok` (strict: `t1.extract` finds the 12-digit reference in the transcript) is therefore harsh for voice;
read `reference_digits_in_text` next to it (digits found after removing spaces, commas and hyphens). Errors from the server are
reduced to `SIE HTTP <status>` on purpose (no body, no headers); look at the server log for the reason.

## Measured on a real CPU server (2026-12-02)

`python -m t1.calibrate media` against two self-hosted CPU servers (`t1/results/MEDIA_2026-12-02.json`): speech on the
default bundle (`openai/whisper-large-v3-turbo`, needs the `sie-audio-prep` package), OCR on a second server built with
transformers 5 (`lightonai/LightOnOCR-2-1B:transformers`, set `SIE_IMAGE_BASE_URL`). 13 synthetic files, 3 forms:

| Form | n | Amount read | Reference read | Mean character error | Median time (3 CPU cores) |
|---|---|---|---|---|---|
| Voice (English, Hinglish, Hindi) | 6 | 6 | 2 / 2 | 0.060 | 63 s |
| Photo (English, Hindi, JPEG) | 4 | 4 | 4 / 4 | 0.004 | 41 s |
| PDF (text layer, scanned) | 3 | 3 | 2 / 2 | 0.000 | 0.04 s (text layer); 108 s scanned |

Hinglish voice has the highest error: Whisper writes romanised Hindi its own way ("Rupe" for "rupaye"). The amount reader
now accepts those spellings (`t1/extract.py`, tests in `tests/t1/test_t1_extract_whisper_spellings.py`); before that change
3 of the 6 voice amounts were missed. These are CPU timings; a GPU server would be far faster.
