"""Export standalone repair tasks, keeping incident answers in a sibling grader."""
import argparse
import ast
import json
from pathlib import Path

from .catalog import BUGS
from .world import CommerceWorld, PRODUCTS, SYNTHETIC_NAMES

SOURCE = Path(__file__).parent


class Bake(ast.NodeTransformer):
    """Specialize flag expressions, then remove their configuration plumbing."""

    def __init__(self, selected):
        self.selected = set(selected)

    def visit_ImportFrom(self, node):
        if node.module == "flags":
            return None
        if node.module == "agentkit.mockkit":
            node.module, node.level = "runtime", 1
        return node

    def visit_Attribute(self, node):
        if isinstance(node.value, ast.Attribute) and node.value.attr == "flags":
            if node.attr not in BUGS:
                raise ValueError(f"unknown flag expression: {node.attr}")
            return ast.Constant(node.attr in self.selected)
        return self.generic_visit(node)

    def visit_Assign(self, node):
        if any((isinstance(t, ast.Attribute) and t.attr == "flags")
               or (isinstance(t, ast.Name) and t.id == "flags") for t in node.targets):
            return None
        return self.generic_visit(node)

    def visit_arguments(self, node):
        pairs = [(arg, default) for arg, default in zip(node.kwonlyargs, node.kw_defaults)
                 if arg.arg != "flags"]
        node.kwonlyargs = [arg for arg, _ in pairs]
        node.kw_defaults = [default for _, default in pairs]
        return self.generic_visit(node)

    def visit_Call(self, node):
        node.keywords = [kw for kw in node.keywords if kw.arg != "flags"]
        return self.generic_visit(node)

    def visit_Dict(self, node):
        pairs = [(key, value) for key, value in zip(node.keys, node.values)
                 if not (isinstance(key, ast.Constant) and key.value == "flags")]
        node.keys = [key for key, _ in pairs]
        node.values = [value for _, value in pairs]
        return self.generic_visit(node)

    def visit_UnaryOp(self, node):
        node = self.generic_visit(node)
        if isinstance(node.op, ast.Not) and isinstance(node.operand, ast.Constant):
            return ast.Constant(not node.operand.value)
        return node

    def visit_BoolOp(self, node):
        node = self.generic_visit(node)
        values = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                if isinstance(node.op, ast.And) and not value.value:
                    return ast.Constant(False)
                if isinstance(node.op, ast.Or) and value.value:
                    return ast.Constant(True)
            else:
                values.append(value)
        if not values:
            return ast.Constant(isinstance(node.op, ast.And))
        node.values = values
        return values[0] if len(values) == 1 else node

    def visit_If(self, node):
        node = self.generic_visit(node)
        if isinstance(node.test, ast.Constant):
            return node.body if node.test.value else node.orelse
        return node

    def visit_IfExp(self, node):
        node = self.generic_visit(node)
        if isinstance(node.test, ast.Constant):
            return node.body if node.test.value else node.orelse
        return node


class Clean(ast.NodeTransformer):
    """Drop commentary and unreachable alternatives after specialization."""

    def generic_visit(self, node):
        node = super().generic_visit(node)
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if not isinstance(body, list):
                continue
            kept = []
            for statement in body:
                if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
                    continue
                kept.append(statement)
                if isinstance(statement, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                    break
            if field == "body" and not kept and not isinstance(node, ast.Module):
                kept = [ast.Pass()]
            setattr(node, field, kept)
        return node


def render(tree):
    return ast.unparse(ast.fix_missing_locations(Clean().visit(tree))) + "\n"


def bake_source(source, selected):
    result = render(Bake(selected).visit(ast.parse(source)))
    tree = ast.parse(result)
    # Fail closed if the source gains an unsupported form of configuration.
    for node in ast.walk(tree):
        if ((isinstance(node, ast.Name) and node.id in {"flags", "BugFlags"})
                or (isinstance(node, ast.Attribute) and node.attr == "flags")):
            raise ValueError("unhandled flag plumbing in service source")
    return result


def hidden_tests():
    """Use the world's actual incident probes, without the flag-mode setup."""
    tree = ast.parse((SOURCE / "reproductions.py").read_text())
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "reproduce")
    branch = next(n for n in function.body if isinstance(n, ast.If))
    methods = []
    for name in BUGS:
        if isinstance(branch, ast.If):
            # The final else is the last catalog entry; assert order for drift safety.
            assert isinstance(branch.test, ast.Compare) and branch.test.comparators[0].value == name
            body = branch.body
            branch = branch.orelse[0] if len(branch.orelse) == 1 else branch.orelse
        else:
            assert name == "stale_order_status_cache"
            body = branch
        method = ast.parse(f"def test_{name}(self):\n    pass\n").body[0]
        method.body = body + ast.parse("self.assertEqual(actual, expected)").body
        methods.append(Bake(()).visit(method))
    imports = """import unittest
from commerce_ops.runtime import EventBus, FaultInjector, FaultPlan, InjectedTimeout, SimClock
from commerce_ops.orders import OrdersService
from commerce_ops.payments import PaymentsService
from commerce_ops.shipping import ShippingService
from commerce_ops.world import CommerceWorld
class Reproductions(unittest.TestCase):
    pass
"""
    output = ast.parse(imports)
    output.body[-1].body = methods
    return render(output)


def data_snapshot(seed):
    # A small ordinary initial checkpoint, with no incident boundary cases.
    import random
    rng = random.Random(seed)
    catalog = {f"SKU-{i:03d}": {"name": name, "price_cents": rng.randrange(1, 20) * 100}
               for i, name in enumerate(PRODUCTS[:3], 1)}
    customers = {"C-001": {"id": "C-001", "name": SYNTHETIC_NAMES[0], "utc_offset_hours": 9}}
    world = CommerceWorld(seed, catalog=catalog, customers=customers)
    for sku in catalog:
        world.orders.request("stock", {"sku": sku, "available": rng.randint(10, 30)})
    snapshot = world.snapshot()
    del snapshot["flags"]
    return snapshot


def export_task(bugs=(), seed=0, out=None):
    selected = set(bugs)
    unknown = selected - BUGS.keys()
    if unknown:
        raise ValueError(f"unknown bugs: {sorted(unknown)}")
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise ValueError("output directory must be empty (to prevent stale answer files)")
    files = {}
    for name in ("orders", "payments", "shipping", "world"):
        files[f"task/commerce_ops/{name}.py"] = bake_source((SOURCE / f"{name}.py").read_text(), selected)
    files["task/commerce_ops/__init__.py"] = "from .world import CommerceWorld, build_world, generate\n"
    runtime = SOURCE.parents[1] / "agentkit" / "mockkit"
    for path in sorted(runtime.glob("*.py")):
        files[f"task/commerce_ops/runtime/{path.name}"] = render(ast.parse(path.read_text()))
    support = SOURCE / "export_support"
    for source, target in (("ordinary_tests.py", "task/tests/test_services.py"),
                           ("grade.py", "grader/grade.py"),
                           ("invariants.py", "grader/invariants.py"),
                           ("task_README.md", "task/README.md"),
                           ("grader_README.md", "grader/README.md")):
        files[target] = (support / source).read_text()
    files["task/tests/__init__.py"] = ""
    files["grader/hidden_tests.py"] = hidden_tests()
    files["task/data/snapshot.json"] = json.dumps(data_snapshot(seed), indent=2, sort_keys=True) + "\n"
    evidence = [{"alert": bug.alert, "log_lines": bug.log_lines}
                for name, bug in BUGS.items() if name in selected]
    files["task/incidents.json"] = json.dumps(evidence, indent=2) + "\n"
    truth = {name: {"selected": name in selected,
                    "module": bug.module.replace("worlds.", ""),
                    "function": bug.function, "fix": bug.fix}
             for name, bug in BUGS.items()}
    files["grader/ground_truth.json"] = json.dumps(truth, indent=2, sort_keys=True) + "\n"
    for name, content in list(files.items()):
        if name.startswith("task/tests/"):
            files[name.replace("task/tests/", "grader/original_tests/")] = content
    for name, content in sorted(files.items()):
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bug", action="append", choices=tuple(BUGS), default=[])
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        export_task(args.bug, args.seed, args.out)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
