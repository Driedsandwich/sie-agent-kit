"""Synthetic GST-shaped identifiers. Never registered or looked up online."""
import re

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def check_character(body):
    if len(body) != 14 or any(c not in ALPHABET for c in body):
        raise ValueError("expected fourteen uppercase base-36 characters")
    total = 0
    for index, character in enumerate(reversed(body)):
        product = ALPHABET.index(character) * (2 if index % 2 == 0 else 1)
        total += product // 36 + product % 36
    return ALPHABET[-total % 36]


def synthetic_gstin(number):
    if type(number) is not int or not 0 <= number <= 9999:
        raise ValueError("synthetic serial must be in 0..9999")
    body = f"27ZZZCZ{number:04d}Z1Z"
    return body + check_character(body)


def valid_synthetic_gstin(value):
    return bool(re.fullmatch(r"27ZZ[A-Z]{3}[0-9]{4}[A-Z]1Z[0-9A-Z]", value)
                and check_character(value[:14]) == value[-1])
