"""Amounts in the spellings Whisper produced for the synthetic Hinglish / Hindi voice notes (2026-12-02 real run)."""
import pytest

from t1 import extract


@pytest.mark.parametrize("text, paise", [
    ("Namaste Main Demo Kirana Sibal Raha Hoon. Mainaj 5,000 Rupe Bejdeh Hain.", 500000),
    ("Namaste Main Lantern Supply Sibal Raha Hoon, Kaltak 1180 Rupe Bej Dunga.", 118000),
    ("नमस्ते मैं डेमो किराना से बोल रहा हूँ मैंने आज 5,000 रुप्य भेज दिये हैं।", 500000),
])
def test_whisper_spellings_of_rupees_are_read(text, paise):
    assert [h.paise for h in extract.parse_amounts(text)] == [paise]


def test_rupe_does_not_match_inside_other_words():
    assert extract.parse_amounts("we got 5 rupert boxes") == []
