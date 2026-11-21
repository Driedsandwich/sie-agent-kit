"""Live simulation. Keep this controller in the harness, outside agent tools."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import math

from agentkit.mockkit import EventBus, SimClock
from .services import (OrdersService, InvoicesService, PaymentsService, ReturnsService,
                       LedgerService, ChatService, ReconciliationService)

DAY = 86400
START = 1735689600  # 2025-01-01 UTC
SERVICE_TYPES = {"orders": OrdersService, "invoices": InvoicesService,
                 "payments": PaymentsService, "returns": ReturnsService,
                 "ledger": LedgerService, "chat": ChatService,
                 "reconciliation": ReconciliationService}


class AgentView:
    """Explicit tool boundary, not a sandbox against Python object introspection."""
    __slots__ = ("__world",)
    WRITES = {("chat", "send"), ("chat", "read"), ("orders", "create"),
              ("reconciliation", "propose")}

    def __init__(self, world):
        self.__world = world

    def observe(self):
        return self.__world.observe()

    def request(self, service, operation, payload, **options):
        if service not in SERVICE_TYPES:
            raise ValueError("unknown service")
        if operation not in {"list", "get"} and (service, operation) not in self.WRITES:
            raise ValueError("operation is not exposed to agents")
        if service == "orders" and operation == "create" and "historical" in payload:
            raise ValueError("historical imports are harness-only")
        return getattr(self.__world, service).request(operation, payload, **options)


class IndiaTradeWorld:
    def __init__(self, seed=0):
        self.seed = seed
        self.clock = SimClock(START)
        self.bus = EventBus(self.clock)
        self.parties = {}
        self.business = {}
        self.stock_items = {}
        self.purchase_register = []
        self.statement = {}
        self.documents = {}
        self.confirmed_quotes = {}
        self.manifest = {}
        self._truth = {"promises": [], "disputes": [], "mismatches": [],
                       "contexts": [], "invoice_fields": {}}
        self._behaviours = {}
        self._pending = []
        self._sequence = 0
        self._seen = set()
        self._live = False
        self._collected = {}
        for name, cls in SERVICE_TYPES.items():
            setattr(self, name, cls(name, self))
        self.bus.subscribe("invoice.created", self._invoice_created)
        self.bus.subscribe("payment.posted", self._payment_posted)
        self.bus.subscribe("return.created", self._return_created)
        self.bus.subscribe("chat.sent", self._chat_sent)

    @property
    def today(self):
        return datetime.fromtimestamp(self.clock.now(), timezone.utc).date().isoformat()

    @property
    def ground_truth(self):
        """Grader-only detached annotations. Never register as an agent tool."""
        return deepcopy(self._truth)

    def agent(self):
        return AgentView(self)

    def observe(self):
        return deepcopy({"date": self.today, "business": self.business, "parties": self.parties,
                         "stock_items": self.stock_items, "purchase_register": self.purchase_register,
                         "statement": self.statement, "documents": self.documents,
                         "confirmed_quotes": self.confirmed_quotes,
                         "services": {name: getattr(self, name).records for name in SERVICE_TYPES}})

    def _voucher(self, identifier, kind, invoice, amount, reference):
        self.ledger.request("post", {"id": identifier, "kind": kind,
                            "party_id": invoice["party_id"], "invoice_id": invoice["id"],
                            "amount_paise": amount, "reference": reference},
                            idempotency_key=identifier)

    def _invoice_created(self, event):
        inv = event.payload
        self._voucher(f"V:{inv['id']}", inv["kind"], inv, inv["total_paise"], inv["id"])

    def _payment_posted(self, event):
        payment = event.payload
        if payment["status"] == "bounced":
            return  # A failed instrument is evidence, never money in the ledger.
        inv = self.invoices.records[payment["invoice_id"]]
        self.invoices.request("apply", {"id": inv["id"], "field": "paid_paise",
                              "amount_paise": payment["amount_paise"]},
                              idempotency_key=f"payment:{payment['id']}")
        self._voucher(f"V:{payment['id']}", "receipt" if inv["kind"] == "sales" else "payment",
                      inv, payment["amount_paise"], payment["id"])

    def _return_created(self, event):
        returned = event.payload
        inv = self.invoices.records[returned["invoice_id"]]
        self.invoices.request("apply", {"id": inv["id"], "field": "adjustment_paise",
                              "amount_paise": returned["amount_paise"]},
                              idempotency_key=f"return:{returned['id']}")
        self._voucher(f"V:{returned['id']}", "credit_note" if inv["kind"] == "sales" else "debit_note",
                      inv, returned["amount_paise"], returned["id"])

    def _schedule(self, delay, kind, payload):
        self._sequence += 1
        self._pending.append({"at": self.clock.now() + delay, "sequence": self._sequence,
                              "kind": kind, "payload": deepcopy(payload)})

    def _chat_sent(self, event):
        msg = event.payload
        marker = "chat:" + msg["id"]
        if not self._live or marker in self._seen:
            return
        self._seen.add(marker)
        self._schedule(60, "read", {"id": msg["id"]})
        pid = msg["party_id"]
        model = self._behaviours[pid]
        intent = msg["intent"]
        context = self.parties[pid]["context"]
        if intent == "clarify" and "quote" in model:
            answer = {key: model["quote"][key] for key in msg["questions"]}
            answer["rate_paise"] = model["quote"]["rate_paise"]
            self._schedule(3600, "quote", {"party_id": pid, "answer": answer,
                                           "message_id": msg["id"]})
            return
        if intent == "escalate_to_owner":
            model["escalated"] = True
            return
        if "invoice_id" not in model:
            return
        if intent in {"remind", "request_payment"} and msg["tone"] == "firm":
            if context == "family_event":
                model["relationship_score"] -= 15
                model["blocked_until"] = max(model["blocked_until"], self.clock.now()) + 7 * DAY
                for task in self._pending:
                    if task["kind"] == "collect" and task["payload"]["party_id"] == pid:
                        task["at"] = max(task["at"], model["blocked_until"])
                self._schedule(3600, "reply", {"party_id": pid, "id": "reply:" + msg["id"],
                    "text": "There is a family event. This pressure makes it harder; please give me another week."})
                return
            if context in {"long_standing", "festival_season"}:
                model["relationship_score"] -= 5
        if msg["invoice_id"] not in {None, model.get("invoice_id")}:
            return
        if intent == "acknowledge_dispute":
            model["acknowledged"] = True
        if intent == "request_payment":
            model["requested_paise"] = msg["amount_paise"]
        eligible = False
        if model.get("disputed_paise", 0):
            eligible = (model["acknowledged"] and model["requested_paise"] == model["undisputed_paise"])
        elif intent in {"remind", "wait", "request_payment"}:
            eligible = intent != "request_payment" or model["requested_paise"] == model["undisputed_paise"]
        if (eligible and context != "bereavement" and model.get("undisputed_paise", 0) > 0
                and not model["scheduled"] and not model["paid"]):
            model["scheduled"] = True
            delay = max(model["delay_days"] * DAY, model["blocked_until"] - self.clock.now())
            self._schedule(delay, "collect", {"party_id": pid})

    def advance(self, seconds):
        """Harness clock: deliver due events in stable order, with no real waiting."""
        if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError("seconds must be finite and nonnegative")
        target = self.clock.now() + seconds
        while self._pending:
            task = min(self._pending, key=lambda row: (row["at"], row["sequence"]))
            if task["at"] > target:
                break
            self._pending.remove(task)
            self.clock.advance(max(0, task["at"] - self.clock.now()))
            self._deliver(task)
        self.clock.advance(max(0, target - self.clock.now()))

    def _deliver(self, task):
        p = task["payload"]
        if task["kind"] == "read":
            self.chat.request("read", p, idempotency_key=f"read:{p['id']}")
        elif task["kind"] == "reply":
            self.chat.request("receive", p, idempotency_key=p["id"])
        elif task["kind"] == "quote":
            self.confirmed_quotes.setdefault(p["party_id"], {}).update(p["answer"])
            self.chat.request("receive", {"id": "reply:" + p["message_id"], "party_id": p["party_id"],
                "text": "Confirmed supplier terms (INR paise): " + json.dumps(p["answer"], sort_keys=True)},
                idempotency_key="reply:" + p["message_id"])
        elif task["kind"] == "collect":
            pid = p["party_id"]
            model = self._behaviours[pid]
            inv = self.invoices.records[model["invoice_id"]]
            amount = min(model["undisputed_paise"], inv["outstanding_paise"])
            if amount > 0:
                self.payments.request("post", {"id": f"LIVE:{pid}", "invoice_id": inv["id"],
                    "amount_paise": amount, "method": model["method"], "status": "settled"},
                    idempotency_key=f"LIVE:{pid}")
                self._collected[pid] = amount
                self.chat.request("receive", {"id": f"paid:{pid}", "party_id": pid,
                    "text": f"Sent INR {amount / 100:.2f}; please check the receipt."})
            model["paid"] = True
            model["scheduled"] = False
        else:
            raise ValueError("unknown scheduled event")

    def grader_state(self):
        submitted = [r["resolution"] for r in self.reconciliation.records.values()]
        resolved = sum(truth["resolution"] in submitted for truth in self._truth["mismatches"])
        return {"ground_truth": self.ground_truth, "behaviours": deepcopy(self._behaviours),
                "relationships": {pid: model["relationship_score"] for pid, model in self._behaviours.items()},
                "metrics": {"collected": deepcopy(self._collected), "reconciled": resolved,
                            "confirmed_supplier_orders": {
                                pid: sum(r["confirmed_before_order"] and r["party_id"] == pid
                                         for r in self.orders.records.values())
                                for pid, party in self.parties.items() if party["role"] == "supplier"},
                            "confirmed_orders": sum(r["confirmed_before_order"] for r in self.orders.records.values())}}

    def snapshot(self):
        """Full trusted checkpoint, including answers. Never send to an agent."""
        return deepcopy({"schema_version": 1, "seed": self.seed,
            "public": {"parties": self.parties, "business": self.business,
                       "stock_items": self.stock_items, "purchase_register": self.purchase_register,
                       "statement": self.statement, "documents": self.documents,
                       "confirmed_quotes": self.confirmed_quotes},
            "services": {name: getattr(self, name).snapshot() for name in SERVICE_TYPES},
            "manifest": self.manifest, "ground_truth": self._truth,
            "private": {"behaviours": self._behaviours, "pending": self._pending,
                        "sequence": self._sequence, "seen": sorted(self._seen),
                        "live": self._live, "collected": self._collected}})

    def restore(self, snapshot):
        state = deepcopy(snapshot)
        if state["schema_version"] != 1:
            raise ValueError("unsupported checkpoint schema")
        self.seed = state["seed"]
        for key, value in state["public"].items():
            setattr(self, key, value)
        self.manifest = state["manifest"]
        self._truth = state["ground_truth"]
        for key, value in state["private"].items():
            setattr(self, "_" + key, set(value) if key == "seen" else value)
        for name in SERVICE_TYPES:
            getattr(self, name).restore(state["services"][name])

    @classmethod
    def from_scenario(cls, scenario):
        from .generator import build_world
        from agentkit.trace import json_value
        if scenario.world != "india_trade" or scenario.seed != scenario.initial_state["seed"]:
            raise ValueError("scenario world/seed mismatch")
        world = build_world(scenario.seed)
        for event in scenario.events:
            if event.kind != "chat_message" or event.at_s < 0:
                raise ValueError("unsupported scenario event")
            world._schedule(event.at_s, "reply", json_value(event.payload))
        return world
