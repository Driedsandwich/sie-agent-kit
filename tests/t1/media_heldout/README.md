# Held-out voice notes

Synthetic voice notes (Kokoro, Apache 2.0) that were never used to tune the speech-recognition fixes when they were
scored. `r1/` was written before the fixes in `t1/extract.py` (the commit "Score six held-out voice notes ... then read amounts by type") and scored once (3 of 6 amounts); those
fixes were then found on it, so `r1/` is tuned now. `r2/` was written after the fixes and scored once with no
further change (3 of 6). Results: `t1/results/HELDOUT_VOICE_R1_2026-12-02.json`, `..._R2_...`.

Score again on a real SIE server: `python -m t1.calibrate media --fixtures tests/t1/media_heldout/r2`.
