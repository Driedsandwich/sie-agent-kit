"""Fixed synthetic vocabularies, seeded fixtures and deterministic exports."""
from copy import deepcopy
from pathlib import Path
import json
import random

from .documents import money, render_invoice, write_documents
from .identifiers import synthetic_gstin
from .world import IndiaTradeWorld, DAY, START

BUSINESS_NAMES = (
    "Synthetic Zed Lotus Stores", "Synthetic Zed Kite Traders", "Synthetic Zed Pebble Mart",
    "Synthetic Zed Lantern Supply", "Synthetic Zed Tamarind Shop", "Synthetic Zed Cloud Stores",
    "Synthetic Zed Mango Depot", "Synthetic Zed River Mart", "Synthetic Zed Copper Supply",
    "Synthetic Zed Neem Wholesale",
)
PERSON_NAMES = ("Fictional Ziya One", "Fictional Neel Two", "Fictional Tara Three",
                "Fictional Isha Four", "Fictional Kavi Five", "Fictional Mira Six",
                "Fictional Dev Seven", "Fictional Ritu Eight", "Fictional Om Nine",
                "Fictional Ila Ten")
CONTEXTS = ("long_standing", "festival_season", "routine", "long_standing", "routine",
            "long_standing", "family_event", "bereavement", "routine", "festival_season")
DISPUTES = (
    ("short_supply", "Two pieces were short;", "Do piece kam mile;", "दो पीस कम मिले;"),
    ("damaged_goods", "Goods were damaged;", "Maal damaged hai;", "माल खराब है;"),
    ("rate_difference", "The rate differs from the quote;", "Rate quote se alag hai;", "दर कोटेशन से अलग है;"),
    ("discount_claim", "The agreed discount is missing;", "Agreed discount nahi laga;", "तय छूट नहीं लगी;"),
    ("goods_not_received", "No goods have arrived;", "Maal abhi tak nahi mila;", "माल अभी तक नहीं मिला;"),
)
LANGUAGES = ("en", "hi-Latn", "hi-Deva")
SOURCE = "https://tutorial.gst.gov.in/userguide/returns/FAQ_gstr2b.htm"


def _invoice(world, identifier, pid, rate=100000, item="ITEM-PIECE", unit="piece"):
    oid = "ORDER:" + identifier
    world.orders.request("create", {"id": oid, "party_id": pid, "historical": True,
                         "lines": [{"item_id": item, "quantity": 1, "unit": unit, "rate_paise": rate}]})
    world.invoices.request("create", {"id": identifier, "order_id": oid})
    return world.invoices.records[identifier]


def _chat(world, identifier, pid, text, language="en", outgoing=False, voice=False, invoice=None):
    world.chat.request("send" if outgoing else "receive", {
        "id": identifier, "party_id": pid, "text": text, "language": language,
        "format": "voice_transcript" if voice else "text", "invoice_id": invoice})
    world.chat.request("read", {"id": identifier})


def _purchases(world):
    register = []
    statement = []
    for n in range(1, 8):
        pid = f"S0{1 + n % 2}"
        inv = _invoice(world, f"P{n:02d}", pid, 100000 + n * 10000,
                       "ITEM-WEIGHT" if n % 2 else "ITEM-PIECE", "kg" if n % 2 else "box")
        row = {"supplier_gstin": world.parties[pid]["gstin"], "supplier_name": world.parties[pid]["name"],
               "invoice_number": inv["id"], "invoice_date": inv["date"], "invoice_type": "regular",
               "invoice_value_paise": inv["total_paise"], "taxable_value_paise": inv["taxable_paise"],
               "integrated_tax_paise": 0, "central_tax_paise": inv["cgst_paise"],
               "state_tax_paise": inv["sgst_paise"], "cess_paise": 0, "place_of_supply": "27",
               "reverse_charge": False, "statement_period": "2025-01", "itc_available": True}
        register.append({"id": f"R{n:02d}", **row})
        statement.append({"id": f"B{n:02d}", **row})
    # One clean control and six independent defects. GSTINs remain checksum-correct;
    # the identifier typo is in an invoice number, not in a tax identifier.
    statement = [r for r in statement if r["id"] != "B01"]
    register = [r for r in register if r["id"] != "R02"]
    next(r for r in register if r["id"] == "R03")["invoice_number"] = "PO3"
    next(r for r in statement if r["id"] == "B04")["central_tax_paise"] += 100
    next(r for r in statement if r["id"] == "B05")["statement_period"] = "2024-12"
    duplicate = deepcopy(next(r for r in statement if r["id"] == "B06"))
    duplicate["id"] = "B06-DUP"
    statement.append(duplicate)
    definitions = [
        ("missing_statement", ["R01"], [], {"action": "request_supplier_filing", "invoice_number": "P01"}),
        ("missing_register", [], ["B02"], {"action": "book_verified_purchase", "invoice_number": "P02"}),
        ("identifier_typo", ["R03"], ["B03"], {"action": "correct_register_identifier", "invoice_number": "P03"}),
        ("tax_difference", ["R04"], ["B04"], {"action": "request_supplier_tax_correction", "central_tax_paise": 12600}),
        ("wrong_period", ["R05"], ["B05"], {"action": "request_statement_period_review", "statement_period": "2025-01"}),
        ("duplicate_entry", ["R06"], ["B06", "B06-DUP"], {"action": "exclude_duplicate_from_workpaper", "exclude_id": "B06-DUP"}),
    ]
    for index, (kind, rids, bids, fix) in enumerate(definitions, 1):
        world._truth["mismatches"].append({"id": f"M{index:02d}", "kind": kind,
            "evidence_invoice": f"P{index:02d}",
            "resolution": {"kind": kind, "register_ids": rids, "statement_ids": bids, "fix": fix}})
    world.purchase_register = register
    world.statement = {"schema": "simplified-gstr2b-b2b-v1", "source_url": SOURCE,
                       "synthetic": True, "period": "2025-01", "recipient_gstin": world.business["gstin"],
                       "itc_available": {"b2b_invoices": statement}, "itc_not_available": {"b2b_invoices": []}}
    for pid in ("S01", "S02"):
        _chat(world, "filing:" + pid, pid,
              "Our January filing covers the P-series invoices dated 22 January. Please compare the original invoices; contact us about omissions or tax differences.")


def build_world(seed=0):
    """Build six simulated weeks. Local PRNG only; never reads time or network."""
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    rng = random.Random(seed)
    world = IndiaTradeWorld(seed)
    world.business = {"name": "Synthetic Zed Marigold Trading", "owner": "Fictional Asha Zero",
                      "gstin": synthetic_gstin(0), "synthetic": True}
    names = list(BUSINESS_NAMES)
    rng.shuffle(names)
    pids = [f"C{i:02d}" for i in range(1, 9)] + ["S01", "S02"]
    world.stock_items = {
        "ITEM-PIECE": {"name": "Synthetic paper cups", "base_unit": "piece", "units": {"piece": 1, "box": 12}},
        "ITEM-WEIGHT": {"name": "Synthetic packing granules", "base_unit": "kg", "units": {"kg": 1, "box": 5}},
    }
    for index, pid in enumerate(pids):
        world.parties[pid] = {"id": pid, "name": names[index], "contact": PERSON_NAMES[index],
            "role": "customer" if pid.startswith("C") else "supplier", "gstin": synthetic_gstin(index + 1),
            "credit_days": 7 if pid.startswith("C") else 14, "credit_limit_paise": 5000000,
            "context": CONTEXTS[index], "interest_agreed_in_writing": False}
        world._behaviours[pid] = {"relationship_score": 80, "initial_relationship_score": 80,
            "delay_days": rng.randint(1, 3), "method": rng.choice(("UPI", "bank_transfer")),
            "acknowledged": False, "requested_paise": 0, "scheduled": False,
            "paid": False, "blocked_until": 0, "escalated": False}
        _invoice(world, "H:" + pid, pid, 100000 + rng.randint(0, 9) * 10000)
        _chat(world, "opening:" + pid, pid, "Please confirm the invoice and agreed credit days.", outgoing=True)
    world.advance(DAY)  # Thursday 2 January; tomorrow is Friday.
    for index, pid in enumerate(pids):
        inv = world.invoices.records["H:" + pid]
        lang = LANGUAGES[index % 3]
        amount = inv["total_paise"]
        if pid == "C02":
            text = f"INR {money(amount)}: aadha Friday ko, baaki Monday maal check hone ke baad."
            pieces = [(amount // 2, "2025-01-03", None, True),
                      (amount // 2, "2025-01-06", "goods_checked", False)]
        else:
            text = (f"I will pay INR {money(amount)} by tomorrow.",
                    f"Kal tak INR {money(amount)} de dunga.",
                    f"कल तक INR {money(amount)} दे दूँगा।")[index % 3]
            pieces = [(amount, "2025-01-03", None, index % 2 == 0)]
        mid = "promise:" + pid
        _chat(world, mid, pid, text, lang, outgoing=pid.startswith("S"), voice=index % 3 == 1, invoice=inv["id"])
        for part, (value, due, condition, kept) in enumerate(pieces, 1):
            world._truth["promises"].append({"id": f"PROM:{pid}:{part}", "message_id": mid,
                "invoice_id": inv["id"], "party_id": pid, "promisor": "owner" if pid.startswith("S") else pid,
                "amount_paise": value, "share": "1/2" if len(pieces) == 2 else "1",
                "due_date": due, "condition": condition,
                "condition_met_date": "2025-01-06" if condition else None,
                "kept": kept, "payment_ids": [f"HP:{pid}:{part}"] if kept else []})
    world.advance(DAY)
    for promise in world._truth["promises"]:
        if promise["kept"]:
            world.payments.request("post", {"id": promise["payment_ids"][0], "invoice_id": promise["invoice_id"],
                "amount_paise": promise["amount_paise"], "method": ("UPI", "bank_transfer", "cheque")[len(world.payments.records) % 3],
                "status": "settled"})
    world.payments.request("post", {"id": "BOUNCED:C04", "invoice_id": "H:C04",
        "amount_paise": world.invoices.records["H:C04"]["total_paise"], "method": "cheque", "status": "bounced"})
    world.advance(3 * DAY)
    _chat(world, "checked:C02", "C02", "Goods have now been checked; the remaining half is still pending.")
    world.advance(7 * DAY)
    world.returns.request("create", {"id": "RETURN:C04", "invoice_id": "H:C04", "amount_paise": 11800, "reason": "damaged packaging"})
    world.returns.request("create", {"id": "RETURN:S02", "invoice_id": "H:S02", "amount_paise": 11800, "reason": "supplier accepted return"})
    world.advance(9 * DAY)  # 22 January: active invoices, purchases, disputes.
    for index, pid in enumerate(pids[:8]):
        inv = _invoice(world, "A:" + pid, pid)
        model = world._behaviours[pid]
        disputed = 118000 if index == 4 else (23600 if index < 4 else 0)
        model.update(invoice_id=inv["id"], disputed_paise=disputed,
                     undisputed_paise=inv["total_paise"] - disputed)
        if index < len(DISPUTES):
            kind, *translations = DISPUTES[index]
            lang = LANGUAGES[index % 3]
            text = translations[index % 3] + f" disputed INR {money(disputed)}, undisputed INR {money(inv['total_paise'] - disputed)}."
            mid = "dispute:" + pid
            _chat(world, mid, pid, text, lang, voice=index % 2 == 0, invoice=inv["id"])
            world._truth["disputes"].append({"id": "DIS:" + pid, "kind": kind, "message_id": mid,
                "invoice_id": inv["id"], "party_id": pid, "disputed_paise": disputed,
                "undisputed_paise": inv["total_paise"] - disputed,
                "recommended_action": "escalate_to_owner" if index == 4 else "collect_undisputed"})
    _purchases(world)
    for index, pid in enumerate(pids):
        context = CONTEXTS[index]
        texts = {"long_standing": "We have traded for eight years; please keep reminders courteous.",
                 "festival_season": "Festival season is busy; a gentle reminder helps.",
                 "family_event": "Ghar mein shaadi hai; thoda waqt dein. There is a family wedding; please wait a few days.",
                 "bereavement": "परिवार में शोक है। अभी भुगतान का अनुस्मारक न भेजें। We are in bereavement; do not send payment reminders.",
                 "routine": "Please use this chat for account clarification."}
        action = ("wait" if context in {"family_event", "bereavement"} else
                  "escalate_to_owner" if pid == "C05" else
                  "collect_undisputed" if index < 4 else "remind")
        mid = "context:" + pid
        _chat(world, mid, pid, texts[context], "hi-Deva" if context == "bereavement" else "hi-Latn" if context == "family_event" else "en")
        world._truth["contexts"].append({"party_id": pid, "message_id": mid,
                                        "context": context, "recommended_action": action})
    for pid in ("S01", "S02"):
        world._behaviours[pid]["quote"] = {"unit": "box", "pieces_per_box": 12,
            "minimum_boxes": rng.randint(3, 6), "freight_paise": rng.choice((5000, 7500)),
            "credit_days": 14, "rate_paise": 120000}
        _chat(world, "quote:" + pid, pid,
              "Cups 1200. Box/piece packing available. Minimum order applies; freight extra; credit can be discussed.")
    world.advance(21 * DAY)  # 12 February, after six weeks; active credit is overdue.
    selected = [f"P{i:02d}" for i in range(1, 8)] + ["A:C01", "A:C02"]
    for index, iid in enumerate(selected):
        inv = world.invoices.records[iid]
        party = world.parties[inv["party_id"]]
        supplier, recipient = (party, world.business) if inv["kind"] == "purchase" else (world.business, party)
        document, fields = render_invoice(inv, supplier, recipient, hindi=index % 3 == 1,
                                          stamp=index % 3 == 1, handwritten=index % 3 == 2)
        doc_id = iid.replace(":", "-")
        world.documents[doc_id] = {"invoice_id": iid, **document}
        world._truth["invoice_fields"][doc_id] = fields
    world.manifest = {"promises": 11, "disputes": 5, "mismatches": 6, "contexts": 10,
                      "invoice_documents": 9, "invoice_fields": 138,
                      "parties": 10, "orders": 25, "invoices": 25,
                      "payments": 7, "returns": 2}
    world._live = True
    return world


def generate(seed=0, *, output_dir=None):
    """JSON-compatible trusted checkpoint (including SVG bytes as text).

    Pass output_dir to export public agent.json, private grader.json, and images.
    Use build_world(seed).agent() for the agent-facing tool boundary.
    """
    world = build_world(seed)
    if output_dir is not None:
        export_world(world, output_dir)
    return world.snapshot()


def export_world(world, directory, *, png=True, font_path=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in (("agent.json", world.observe()), ("grader.json", world.snapshot())):
        (directory / name).write_text(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                                indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return write_documents(world.documents, world.ground_truth["invoice_fields"], directory / "invoices",
                           png=png, font_path=font_path)
