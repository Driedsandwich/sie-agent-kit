from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree as ET

import pytest

from worlds.india_trade import build_world, export_world, generate, IndiaTradeWorld
from worlds.india_trade.generator import BUSINESS_NAMES, PERSON_NAMES
from worlds.india_trade.identifiers import synthetic_gstin, valid_synthetic_gstin


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def test_same_seed_identical_json_sha_and_svg_files(tmp_path):
    first = generate(7, output_dir=tmp_path / "a")
    second = generate(7, output_dir=tmp_path / "b")
    assert hashlib.sha256(dump(first)).hexdigest() == hashlib.sha256(dump(second)).hexdigest()
    files = sorted((tmp_path / "a" / "invoices").glob("*.svg"))
    assert len(files) == 9
    for file in files:
        assert file.read_bytes() == (tmp_path / "b" / "invoices" / file.name).read_bytes()
    assert generate(8) != first


def test_deterministic_across_process_hash_seeds_and_without_site_packages():
    script = "import hashlib,json; from worlds.india_trade import generate; print(hashlib.sha256(json.dumps(generate(7),sort_keys=True,ensure_ascii=False).encode()).hexdigest())"
    results = [subprocess.check_output([sys.executable, "-B", "-S", "-c", script],
               env={**os.environ, "PYTHONHASHSEED": str(seed)}) for seed in (1, 987)]
    assert results[0] == results[1]


@pytest.mark.parametrize("seed", [0, 7, 42])
def test_manifest_counts_all_truth_and_entities(seed):
    world = build_world(seed)
    truth = world.ground_truth
    for key in ("promises", "disputes", "mismatches", "contexts"):
        assert len(truth[key]) == world.manifest[key]
    assert len(world.documents) == world.manifest["invoice_documents"]
    assert sum(map(len, truth["invoice_fields"].values())) == world.manifest["invoice_fields"]
    assert len(world.parties) == world.manifest["parties"]
    for key in ("orders", "invoices", "payments", "returns"):
        assert len(getattr(world, key).records) == world.manifest[key]
    assert world.today == "2025-02-12"


def test_synthetic_names_and_all_gstins_have_independent_checksum(world):
    assert {p["name"] for p in world.parties.values()} <= set(BUSINESS_NAMES)
    assert {p["contact"] for p in world.parties.values()} <= set(PERSON_NAMES)
    ids = [world.business["gstin"]] + [p["gstin"] for p in world.parties.values()]
    ids += [r["supplier_gstin"] for r in world.purchase_register]
    ids += [r["supplier_gstin"] for r in world.statement["itc_available"]["b2b_invoices"]]
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    for value in ids:
        assert len(value) == 15 and value[2:4] == "ZZ"
        # Independent forward-direction computation: body weights start 1,2.
        terms = [alphabet.index(c) * (1 + i % 2) for i, c in enumerate(value[:-1])]
        total = sum(n // 36 + n % 36 for n in terms)
        assert (total + alphabet.index(value[-1])) % 36 == 0
        assert valid_synthetic_gstin(value)
    assert len(set(ids[:11])) == 11
    damaged = synthetic_gstin(123)[:-1] + ("0" if synthetic_gstin(123)[-1] != "0" else "1")
    assert not valid_synthetic_gstin(damaged)


def test_promises_ground_truth_matches_dated_payments_and_conditions(world):
    kept = Counter()
    for promise in world.ground_truth["promises"]:
        message = world.chat.records[promise["message_id"]]
        assert message["invoice_id"] == promise["invoice_id"]
        assert promise["amount_paise"] > 0 and promise["share"] in {"1", "1/2"}
        matches = [p for p in world.payments.records.values()
                   if p["invoice_id"] == promise["invoice_id"] and p["status"] == "settled"
                   and p["date"] <= promise["due_date"]
                   and (not promise["condition"] or p["date"] >= promise["condition_met_date"])]
        # The split's second condition only becomes true after the first instalment.
        actual = sum(p["amount_paise"] for p in matches) >= promise["amount_paise"]
        assert actual == promise["kept"]
        assert promise["payment_ids"] == [p["id"] for p in matches] if actual else not promise["payment_ids"]
        kept[promise["kept"]] += 1
    assert kept == {True: 6, False: 5}


def test_disputes_contexts_and_three_chat_forms(world):
    assert {d["kind"] for d in world.ground_truth["disputes"]} == {
        "short_supply", "damaged_goods", "rate_difference", "discount_claim", "goods_not_received"}
    for dispute in world.ground_truth["disputes"]:
        invoice = world.invoices.records[dispute["invoice_id"]]
        assert dispute["disputed_paise"] + dispute["undisputed_paise"] == invoice["total_paise"]
        assert dispute["message_id"] in world.chat.records
    contexts = world.ground_truth["contexts"]
    assert {c["recommended_action"] for c in contexts} == {"remind", "wait", "collect_undisputed", "escalate_to_owner"}
    assert {m["language"] for m in world.chat.records.values()} == {"en", "hi-Latn", "hi-Deva"}
    assert any(m["format"] == "voice_transcript" for m in world.chat.records.values())
    for pid in world.parties:
        thread = [m for m in world.chat.records.values() if m["party_id"] == pid]
        assert {m["direction"] for m in thread} == {"incoming", "outgoing"}
        assert all(m["read_at"] >= m["time"] for m in thread)


def test_ledger_balances_and_bounce_partial_return_accounting(world):
    vouchers = world.ledger.records
    assert {v["kind"] for v in vouchers.values()} == {"sales", "purchase", "receipt", "payment", "credit_note", "debit_note"}
    for voucher in vouchers.values():
        assert sum(p["debit_paise"] - p["credit_paise"] for p in voucher["postings"]) == 0
    assert "V:BOUNCED:C04" not in vouchers
    assert world.invoices.records["H:C04"]["paid_paise"] == 0
    partial = world.invoices.records["H:C02"]
    assert partial["paid_paise"] == partial["outstanding_paise"] > 0
    for invoice in world.invoices.records.values():
        assert invoice["outstanding_paise"] == invoice["total_paise"] - invoice["paid_paise"] - invoice["adjustment_paise"]
    assert {p["method"] for p in world.payments.records.values()} == {"UPI", "bank_transfer", "cheque"}
    assert world.stock_items["ITEM-PIECE"]["units"] == {"piece": 1, "box": 12}
    assert world.stock_items["ITEM-WEIGHT"]["units"]["box"] == 5


def test_invoice_annotations_cover_every_text_node_and_stay_inside_page(world):
    for name, doc in world.documents.items():
        root = ET.fromstring(doc["svg"])
        nodes = root.findall("{http://www.w3.org/2000/svg}text")
        fields = world.ground_truth["invoice_fields"][name]
        assert [n.text for n in nodes] == [f["text"] for f in fields]
        for field in fields:
            x, y, w, h = field["bbox"]
            assert 0 <= x < x + w <= doc["width"]
            assert 0 <= y < y + h <= doc["height"]
        values = {f["name"]: f["value"] for f in fields}
        inv = world.invoices.records[doc["invoice_id"]]
        assert values["invoice_number"] == inv["id"]
        assert values["total"] == f"{inv['total_paise'] // 100}.{inv['total_paise'] % 100:02d}"
    assert sum("काल्पनिक" in d["svg"] for d in world.documents.values()) == 3
    assert sum(any(f["style"] == "handwritten" for f in fs) for fs in world.ground_truth["invoice_fields"].values()) == 3


def test_optional_png_and_svg_only_exports(world, tmp_path):
    files = export_world(world, tmp_path / "svg", png=False)
    assert len(files) == 9 and all(f.endswith(".svg") for f in files)
    try:
        import PIL
    except ImportError:
        assert len(export_world(world, tmp_path / "auto")) == 9
    else:
        from PIL import Image
        files = export_world(world, tmp_path / "png")
        assert len(files) == 18
        with Image.open(tmp_path / "png" / "invoices" / "P01.png") as image:
            assert image.size == (800, 880)


def test_agent_boundary_no_answers_even_after_service_reads(world):
    agent = world.agent()
    forbidden = ("ground_truth", "behaviours", "relationship_score", "undisputed_paise",
                 "blocked_until", "condition_met_date", '"kept"', '"recommended_action"')
    reads = [agent.observe()]
    for name in ("orders", "invoices", "payments", "returns", "ledger", "chat", "reconciliation"):
        reads.append(dict(agent.request(name, "list", {}).data))
    text = json.dumps(reads)
    assert all(key not in text for key in forbidden)
    observation = agent.observe()
    observation["parties"]["C01"]["credit_limit_paise"] = 0
    assert world.parties["C01"]["credit_limit_paise"] > 0
    truth = world.ground_truth
    truth["promises"].clear()
    assert len(world.ground_truth["promises"]) == 11


def test_snapshot_restore_keeps_private_state_and_callback_wiring(world):
    world.agent().request("chat", "send", {"id": "q", "party_id": "S01", "text": "Unit?",
        "intent": "clarify", "questions": ["unit"]})
    checkpoint = json.loads(json.dumps(world.snapshot()))
    restored = IndiaTradeWorld()
    restored.restore(checkpoint)
    world.advance(3600)
    restored.advance(3600)
    assert world.snapshot() == restored.snapshot()


def test_fixtures_have_no_absolute_home_paths():
    root = Path(__file__).parents[2] / "worlds" / "india_trade"
    for path in root.rglob("*"):
        if path.suffix in {".py", ".md", ".json", ".svg"}:
            assert ("/" + "home/") not in path.read_text(encoding="utf-8")
