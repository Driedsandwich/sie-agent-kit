"""Receivables ledger view built from the world's public observation plus a small overlay.

Only `agent.observe()` output is used (parties, invoices, dates). The overlay carries the two
things the world does not model as records: the promise ledger and the reminder history.
Money is integer paise.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Mapping

from .match import Party


def fmt_inr(paise: int | None) -> str:
    """Indian digit grouping: 118000 paise -> 'Rs 1,180.00'; 12345678 -> 'Rs 1,23,456.78'."""
    if paise is None:
        return "Rs ?"
    sign = "-" if paise < 0 else ""
    rupees, fraction = divmod(abs(paise), 100)
    digits = str(rupees)
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    grouped = ",".join(groups + [tail]) if groups else tail
    return f"{sign}Rs {grouped}.{fraction:02d}"


@dataclass
class Ledger:
    today: date
    parties: dict[str, dict]
    invoices: list[dict]
    promises: list[dict] = field(default_factory=list)
    reminders: list[dict] = field(default_factory=list)

    @classmethod
    def from_observation(cls, observation: Mapping[str, Any], overlay: Mapping[str, Any] | None = None,
                         role: str = "customer") -> "Ledger":
        overlay = overlay or {}
        parties = {pid: dict(p) for pid, p in observation["parties"].items() if p["role"] == role}
        invoices = [dict(inv) for inv in observation["services"]["invoices"].values()
                    if inv["party_id"] in parties and inv["kind"] == "sales"]
        return cls(date.fromisoformat(observation["date"]), parties, invoices,
                   [dict(p) for p in overlay.get("promises", [])],
                   [dict(r) for r in overlay.get("reminders", [])])

    def party_index_parties(self) -> list[Party]:
        return [Party(pid, p["name"], tuple(p.get("aliases", ()))) for pid, p in sorted(self.parties.items())]

    def open_invoices(self, party_id: str) -> list[dict]:
        rows = [i for i in self.invoices if i["party_id"] == party_id and i["outstanding_paise"] > 0]
        return sorted(rows, key=lambda i: (i["due_date"], i["id"]))

    def reminders_for(self, party_id: str) -> list[dict]:
        return [r for r in self.reminders if r["party_id"] == party_id]

    def open_promises(self, party_id: str) -> list[dict]:
        return [p for p in self.promises if p["party_id"] == party_id and p.get("status", "open") == "open"]

    def pick_invoice(self, party_id: str, amount_paise: int | None) -> tuple[dict | None, str]:
        """Prefer an open invoice whose outstanding equals the amount; else the oldest open one."""
        rows = self.open_invoices(party_id)
        if not rows:
            return None, "the party has no open invoice"
        if amount_paise is not None:
            exact = [i for i in rows if i["outstanding_paise"] == amount_paise]
            if exact:
                return exact[0], "open invoice with exactly this outstanding amount"
        return rows[0], "no exact amount match; compared with the oldest open invoice"
