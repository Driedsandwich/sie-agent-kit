# Commerce services

This Python 3.11+ package runs orders, payments, and shipping in one process.
Services share a simulated clock and an event bus. Creating an order emits an
event consumed by payments; payment events drive shipping and order updates.
Amounts are integer cents. Service operations use `request(operation, payload)`.
The runtime supports snapshots, versioned writes, and approval of large refunds.

Run the existing tests from this directory:

```sh
python -m unittest discover -s tests -v
```

`incidents.json` contains synthetic operational alerts and log excerpts.
Investigate the reported behavior and update the implementation, preserving
the existing tests. `data/snapshot.json` is a small seeded starting dataset:

```python
import json
from commerce_ops import CommerceWorld

world = CommerceWorld()
with open("data/snapshot.json") as source:
    world.restore(json.load(source))
```

All code and data needed to run locally are included. No external dependencies
or network services are required.
