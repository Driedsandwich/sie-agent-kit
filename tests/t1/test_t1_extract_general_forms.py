"""Amount and reference forms that speech recognition produces, matched by type rather than by listed spellings.
(The strings here are deliberately not the held-out voice notes, which are scored separately and never tested on.)"""
from datetime import date

from t1.extract import parse_amounts, read_fixed_forms, words_to_number


def test_number_words():
    assert words_to_number("forty-five hundred") == 4500
    assert words_to_number("two thousand three hundred and ten") == 2310
    assert words_to_number("one lakh twenty thousand") == 120000
    assert words_to_number("ninety nine") == 99
    assert words_to_number("hundred") == 100
    assert words_to_number("many") is None


def test_amount_written_in_words():
    assert [h.paise for h in parse_amounts("I can pay sixty-five hundred rupees next week")] == [650000]
    assert [h.paise for h in parse_amounts("received one thousand two hundred fifty rupees")] == [125000]


def test_rupee_word_by_stem_in_latin_and_devanagari():
    for text in ("8400 Rupiye bhej diye", "8400 rupaya bheja", "मैंने 8400 रुपइये भेजे", "8400 रूपया भेजा"):
        assert [h.paise for h in parse_amounts(text)] == [840000], text


def test_reference_glued_to_its_label():
    f = read_fixed_forms("paid 900 rupees, RRN771234567812 thanks", date(2026, 12, 2))
    assert f["reference"] == "771234567812"


def test_digits_inside_a_longer_number_are_not_a_reference():
    f = read_fixed_forms("paid 900 rupees, card 12345678901234567890", date(2026, 12, 2))
    assert "reference" not in f
