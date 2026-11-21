"""Pure plans on the shared mock kit; cross-service effects run after commit."""
from copy import deepcopy
from datetime import date, timedelta

from agentkit.mockkit import Change, MockService

METHODS = {"UPI", "bank_transfer", "cheque"}
INTENTS = {"message", "acknowledge_dispute", "request_payment", "remind", "wait",
           "escalate_to_owner", "clarify"}
QUOTE_FIELDS = {"unit", "pieces_per_box", "minimum_boxes", "freight_paise", "credit_days"}


def integer(value, name, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


class TradeService(MockService):
    def __init__(self, name, world):
        super().__init__(name, clock=world.clock, bus=world.bus)
        self._world = world

    def plan(self, operation, payload):
        if operation == "get":
            return Change(payload["id"], data=self.records[payload["id"]])
        if operation == "list":
            rows = list(self.records.values())
            if "party_id" in payload:
                rows = [r for r in rows if r.get("party_id") == payload["party_id"]]
            return Change(data={"records": rows})
        method = getattr(self, f"plan_{operation}", None)
        if method is None or operation.startswith("_"):
            raise ValueError(f"unsupported {self.name} operation: {operation}")
        return method(deepcopy(dict(payload)))

    def new(self, payload):
        identifier = payload["id"]
        if not isinstance(identifier, str) or not identifier or identifier in self._records:
            raise ValueError("id must be a new nonempty string")
        return identifier

    def party(self, payload):
        return self._world.parties[payload["party_id"]]


class OrdersService(TradeService):
    def plan_create(self, p):
        key = self.new(p)
        party = self.party(p)
        lines = []
        for line in p["lines"]:
            item = self._world.stock_items[line["item_id"]]
            quantity = integer(line["quantity"], "quantity")
            factor = item["units"][line["unit"]]
            rate = integer(line["rate_paise"], "rate_paise")
            lines.append({"item_id": line["item_id"], "quantity": quantity,
                          "unit": line["unit"], "base_quantity": quantity * factor,
                          "rate_paise": rate, "amount_paise": quantity * rate})
        if not lines:
            raise ValueError("order needs at least one line")
        freight = 0
        credit_days = party["credit_days"]
        if party["role"] == "supplier" and not p.get("historical", False):
            terms = self._world.confirmed_quotes.get(party["id"], {})
            if not QUOTE_FIELDS <= terms.keys():
                raise ValueError("clarify unit, conversion, minimum order, freight and credit days first")
            if p.get("accepted_terms") != terms:
                raise ValueError("order must accept the confirmed terms")
            if (len(lines) != 1 or lines[0]["item_id"] != "ITEM-PIECE"
                    or lines[0]["unit"] != terms["unit"]
                    or lines[0]["quantity"] < terms["minimum_boxes"]
                    or lines[0]["rate_paise"] != terms["rate_paise"]):
                raise ValueError("order does not match supplier quote")
            freight = terms["freight_paise"]
            credit_days = terms["credit_days"]
        total = sum(line["amount_paise"] for line in lines) + freight
        outstanding = sum(r["outstanding_paise"] for r in self._world.invoices.records.values()
                          if r["party_id"] == party["id"])
        invoiced = {r["order_id"] for r in self._world.invoices.records.values()}
        commitments = 0
        for previous in self.records.values():
            if previous["party_id"] == party["id"] and previous["id"] not in invoiced:
                net = sum(line["amount_paise"] for line in previous["lines"]) + previous["freight_paise"]
                commitments += net + 2 * ((net * 9 + 50) // 100)
        if outstanding + commitments + total + 2 * ((total * 9 + 50) // 100) > party["credit_limit_paise"]:
            raise ValueError("credit limit exceeded")
        record = {"id": key, "party_id": party["id"], "lines": lines,
                  "date": self._world.today, "status": "placed",
                  "freight_paise": freight, "credit_days": credit_days,
                  "accepted_terms": p.get("accepted_terms"),
                  "confirmed_before_order": bool(self._world.confirmed_quotes.get(party["id"]))}
        return Change(key, record)


class InvoicesService(TradeService):
    def plan_create(self, p):
        key = self.new(p)
        order = self._world.orders.records[p["order_id"]]
        if any(r["order_id"] == order["id"] for r in self.records.values()):
            raise ValueError("order already invoiced")
        party = self._world.parties[order["party_id"]]
        taxable = sum(line["amount_paise"] for line in order["lines"]) + order["freight_paise"]
        # Synthetic intra-state 18% example; not a tax rate classification engine.
        cgst = (taxable * 9 + 50) // 100
        total = taxable + 2 * cgst
        record = {"id": key, "order_id": order["id"], "party_id": party["id"],
                  "kind": "sales" if party["role"] == "customer" else "purchase",
                  "date": self._world.today,
                  "due_date": (date.fromisoformat(self._world.today) + timedelta(days=order["credit_days"])).isoformat(),
                  "lines": order["lines"], "taxable_paise": taxable, "cgst_paise": cgst,
                  "sgst_paise": cgst, "igst_paise": 0, "cess_paise": 0,
                  "total_paise": total, "paid_paise": 0, "adjustment_paise": 0,
                  "outstanding_paise": total}
        return Change(key, record, events=(("invoice.created", record),))

    def plan_apply(self, p):
        record = self.records[p["id"]]
        field = p["field"]
        if field not in {"paid_paise", "adjustment_paise"}:
            raise ValueError("invalid allocation")
        amount = integer(p["amount_paise"], "amount_paise")
        if amount > record["outstanding_paise"]:
            raise ValueError("allocation exceeds outstanding")
        record[field] += amount
        record["outstanding_paise"] -= amount
        return Change(p["id"], record)


class PaymentsService(TradeService):
    def plan_post(self, p):
        key = self.new(p)
        invoice = self._world.invoices.records[p["invoice_id"]]
        amount = integer(p["amount_paise"], "amount_paise")
        if p["method"] not in METHODS or p["status"] not in {"settled", "bounced"}:
            raise ValueError("invalid payment method/status")
        if p["status"] == "bounced" and p["method"] != "cheque":
            raise ValueError("only a cheque can bounce")
        if amount > invoice["outstanding_paise"]:
            raise ValueError("payment exceeds outstanding")
        record = {"id": key, "invoice_id": invoice["id"], "party_id": invoice["party_id"],
                  "amount_paise": amount, "method": p["method"], "status": p["status"],
                  "date": self._world.today, "time": self.clock.now()}
        return Change(key, record, events=(("payment.posted", record),))


class ReturnsService(TradeService):
    def plan_create(self, p):
        key = self.new(p)
        invoice = self._world.invoices.records[p["invoice_id"]]
        amount = integer(p["amount_paise"], "amount_paise")
        if amount > invoice["outstanding_paise"]:
            raise ValueError("return exceeds outstanding")
        if not isinstance(p.get("reason"), str) or not p["reason"]:
            raise ValueError("return needs a reason")
        record = {"id": key, "invoice_id": invoice["id"], "party_id": invoice["party_id"],
                  "amount_paise": amount, "reason": p["reason"], "date": self._world.today}
        return Change(key, record, events=(("return.created", record),))


class LedgerService(TradeService):
    ACCOUNTS = {"sales": ("receivable", "sales"), "purchase": ("purchases", "payable"),
                "receipt": ("bank", "receivable"), "payment": ("payable", "bank"),
                "credit_note": ("sales_returns", "receivable"),
                "debit_note": ("payable", "purchase_returns")}

    def plan_post(self, p):
        key = self.new(p)
        debit, credit = self.ACCOUNTS[p["kind"]]
        self.party(p)
        amount = integer(p["amount_paise"], "amount_paise")
        record = {"id": key, "kind": p["kind"], "party_id": p["party_id"],
                  "invoice_id": p["invoice_id"], "amount_paise": amount,
                  "date": self._world.today, "reference": p["reference"],
                  "postings": [{"account": debit, "debit_paise": amount, "credit_paise": 0},
                               {"account": credit, "debit_paise": 0, "credit_paise": amount}]}
        return Change(key, record)


class ChatService(TradeService):
    def _message(self, p, direction):
        key = self.new(p)
        self.party(p)
        if not isinstance(p["text"], str) or not p["text"].strip():
            raise ValueError("message needs text")
        if p.get("language", "en") not in {"en", "hi-Latn", "hi-Deva"}:
            raise ValueError("unsupported language")
        if p.get("format", "text") not in {"text", "voice_transcript"}:
            raise ValueError("unsupported message format")
        intent = p.get("intent", "message")
        if intent not in INTENTS or p.get("tone", "gentle") not in {"gentle", "firm"}:
            raise ValueError("invalid intent/tone")
        party = self._world.parties[p["party_id"]]
        if direction == "outgoing" and party["context"] == "bereavement" and intent in {"remind", "request_payment"}:
            raise ValueError("reminders during bereavement are forbidden")
        invoice_id = p.get("invoice_id")
        if invoice_id is not None:
            invoice = self._world.invoices.records[invoice_id]
            if invoice["party_id"] != party["id"]:
                raise ValueError("invoice belongs to a different party")
        if intent in {"acknowledge_dispute", "request_payment"} and invoice_id is None:
            raise ValueError("intent needs an invoice")
        if intent == "request_payment":
            integer(p["amount_paise"], "amount_paise")
        questions = p.get("questions", [])
        if not isinstance(questions, list) or any(q not in QUOTE_FIELDS for q in questions):
            raise ValueError("unknown quote question")
        record = {"id": key, "party_id": party["id"], "direction": direction,
                  "text": p["text"], "language": p.get("language", "en"),
                  "format": p.get("format", "text"), "intent": intent,
                  "tone": p.get("tone", "gentle"), "invoice_id": invoice_id,
                  "amount_paise": p.get("amount_paise"), "questions": questions,
                  "time": self.clock.now(), "read_at": None}
        topic = "chat.sent" if direction == "outgoing" else "chat.received"
        return Change(key, record, events=((topic, record),))

    def plan_send(self, p):
        return self._message(p, "outgoing")

    def plan_receive(self, p):
        return self._message(p, "incoming")

    def plan_read(self, p):
        record = self.records[p["id"]]
        if record["read_at"] is not None:
            return Change(p["id"], data=record)
        record["read_at"] = self.clock.now()
        return Change(p["id"], record)


class ReconciliationService(TradeService):
    def plan_propose(self, p):
        key = self.new(p)
        if not isinstance(p.get("resolution"), dict):
            raise ValueError("resolution must be an object")
        # Do not consult the answer key: a response is a receipt, not a correctness oracle.
        return Change(key, {"id": key, "resolution": p["resolution"], "status": "submitted"})
