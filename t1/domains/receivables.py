"""Receivables-specific facts: the only code that knows what an invoice or a promise is.

Everything the rules in receivables.json can mention is built here. Dates come from the ledger
(the world clock); nothing reads the wall clock.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Mapping

from ..ledger import Ledger, fmt_inr
from ..schema import ExtractedRecord, MatchResult

CONFIG_PATH = Path(__file__).with_name("receivables.json")


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def build_facts(record: ExtractedRecord, match: MatchResult, ledger: Ledger,
                tolerance: Mapping[str, Any]) -> tuple[dict, list[dict], dict]:
    """Return (facts, history_basis, invoice_info). `match.party_id` is None unless matched."""
    today = ledger.today
    pid = match.party_id if match.status == "matched" else None
    party = ledger.parties.get(pid, {}) if pid else {}
    reminders = ledger.reminders_for(pid) if pid else []
    basis: list[dict] = []

    invoice: dict | None = None
    invoice_note = ""
    if pid:
        invoice, invoice_note = ledger.pick_invoice(pid, record.amount_paise)
    outstanding_total = sum(i["outstanding_paise"] for i in ledger.open_invoices(pid)) if pid else 0
    amount = record.amount_paise
    diff = tol = overdue = None
    within = None
    if invoice is not None:
        basis.append({"source": "invoice", "id": invoice["id"], "outstanding_paise": invoice["outstanding_paise"],
                      "due_date": invoice["due_date"]})
        if amount is not None:
            diff = amount - invoice["outstanding_paise"]
            tol = max(int(tolerance["abs_paise"]),
                      int(invoice["outstanding_paise"] * float(tolerance["pct"]) / 100))
            within = abs(diff) <= tol
        overdue = (today - date.fromisoformat(invoice["due_date"])).days

    after = outstanding_total
    if record.intent == "payment_notice" and amount is not None and pid and within:
        after = max(0, outstanding_total - amount)

    promise_due = None
    if record.intent == "payment_promise" and record.promise_due:
        promise_due = record.promise_due
    elif pid:
        open_p = ledger.open_promises(pid)
        if open_p:
            dates = [p["due_date"] for p in open_p]
            promise_due = min((d for d in dates if d >= today.isoformat()), default=min(dates))
            basis.extend({"source": "promise_ledger", "id": p["id"], "due_date": p["due_date"],
                          "amount_paise": p["amount_paise"]} for p in open_p)
    days_until = (date.fromisoformat(promise_due) - today).days if promise_due else None
    if reminders:
        basis.append({"source": "reminder_history", "party_id": pid, "count": len(reminders),
                      "dates": [r["date"] for r in reminders]})

    facts = {
        "record": {"intent": record.intent, "confidence": record.confidence, "amount_paise": amount,
                   "amount_inr": fmt_inr(amount), "promise_due": record.promise_due,
                   "cues": ",".join(record.cues) or "none",
                   "bereavement_cue": "bereavement" in record.cues},
        "match": {"status": match.status, "confidence": match.confidence, "reason": match.reason},
        "party": {"id": pid, "context": party.get("context"), "reminders_sent": len(reminders)},
        "invoice": {"found": invoice is not None, "id": invoice["id"] if invoice else None,
                    "outstanding_paise": invoice["outstanding_paise"] if invoice else None,
                    "outstanding_inr": fmt_inr(invoice["outstanding_paise"]) if invoice else "none",
                    "diff_paise": diff, "diff_inr": fmt_inr(diff) if diff is not None else "n/a",
                    "tolerance_paise": tol, "tolerance_inr": fmt_inr(tol) if tol is not None else "n/a",
                    "within_tolerance": within, "overdue_days": overdue},
        "outstanding": {"total_paise": outstanding_total, "after_paise": after},
        "promise": {"due_date": promise_due, "days_until_due": days_until},
        "today": today.isoformat(),
    }
    return facts, basis, {"invoice": invoice, "note": invoice_note}
