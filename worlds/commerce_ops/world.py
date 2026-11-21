"""Seeded fixtures and a live, restorable commerce environment."""
from copy import deepcopy
from dataclasses import asdict
import random
from agentkit.mockkit import EventBus, SimClock
from .flags import BugFlags
from .orders import OrdersService
from .payments import PaymentsService
from .shipping import ShippingService

START_TIME = 1735689600.0  # 2025-01-01T00:00:00Z, independent of host timezone.
SYNTHETIC_NAMES = (
    "Synthetic Aster", "Synthetic Beryl", "Synthetic Cobalt", "Synthetic Dune",
    "Synthetic Ember", "Synthetic Fern", "Synthetic Garnet", "Synthetic Harbor",
)
PRODUCTS = ("Canvas pouch", "Desk tray", "Notebook", "Cable tie", "Travel mug", "Pencil set")


class CommerceWorld:
    def __init__(self, seed=0, *, catalog=None, customers=None, flags=None, start=START_TIME):
        self.seed = seed
        self.flags = flags if isinstance(flags, BugFlags) else BugFlags(**(flags or {}))
        self.catalog = deepcopy(catalog if catalog is not None else {
            "SKU-001": {"name": "Test item", "price_cents": 100},
        })
        self.customers = deepcopy(customers or {})
        self.clock = SimClock(start)
        self.bus = EventBus(self.clock)
        # Subscription order ensures payment updates precede shipment updates.
        self.orders = OrdersService(self.catalog, flags=self.flags, bus=self.bus)
        self.payments = PaymentsService(flags=self.flags, bus=self.bus)
        self.shipping = ShippingService(flags=self.flags, bus=self.bus)

    def snapshot(self):
        return {"seed": self.seed, "flags": asdict(self.flags),
                "catalog": deepcopy(self.catalog), "customers": deepcopy(self.customers),
                "orders": self.orders.snapshot(), "payments": self.payments.snapshot(),
                "shipping": self.shipping.snapshot()}

    def restore(self, snapshot):
        state = deepcopy(snapshot)
        self.seed = state["seed"]
        self.flags = BugFlags(**state["flags"])
        self.catalog = state["catalog"]
        self.customers = state["customers"]
        self.orders.catalog = deepcopy(self.catalog)
        for name in ("orders", "payments", "shipping"):
            service = getattr(self, name)
            service.flags = self.flags
            service.restore(state[name])


def build_world(seed: int, *, flags=None) -> CommerceWorld:
    """Build live services and exercise checkout/refund flows over four days."""
    rng = random.Random(seed)
    catalog = {f"SKU-{i:03d}": {"name": name, "price_cents": rng.randint(100, 2500)}
               for i, name in enumerate(PRODUCTS, 1)}
    customers = {f"C-{i:03d}": {"id": f"C-{i:03d}", "name": name,
                                "utc_offset_hours": rng.choice((-5, 0, 9))}
                 for i, name in enumerate(SYNTHETIC_NAMES, 1)}
    world = CommerceWorld(seed, catalog=catalog, customers=customers, flags=flags)
    for sku in catalog:
        world.orders.request("stock", {"sku": sku, "available": 100})
    for day in range(4):
        for slot in range(6):
            target = START_TIME + day * 86400 + slot * 3600 + rng.randint(0, 1200)
            world.clock.advance(target - world.clock.now())
            order_id = f"O-{day * 6 + slot + 1:04d}"
            items = [{"sku": sku, "quantity": rng.randint(1, 3)}
                     for sku in rng.sample(list(catalog), rng.randint(1, 3))]
            for item in items:
                world.orders.request("reserve", item, idempotency_key=f"{order_id}:{item['sku']}")
            world.orders.request("create", {
                "id": order_id, "customer_id": rng.choice(list(customers)), "items": items,
            }, idempotency_key=f"checkout:{order_id}")
            if slot == 5:
                world.payments.request("refund", {"order_id": order_id, "amount_cents": 50},
                                       idempotency_key=f"refund:{order_id}")
    return world


def generate(seed: int, *, flags=None) -> dict:
    """Return a JSON-serializable checkpoint; identical seeds yield identical dumps.

    Use build_world for live services, or CommerceWorld.restore to resume this data.
    """
    return build_world(seed, flags=flags).snapshot()
