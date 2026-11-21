from dataclasses import fields
import json
from pathlib import Path

import pytest
from agentkit.mockkit import Event
from agentkit.scenario import InjectedEvent, Predicate, Scenario
from agentkit.trace import json_value
from worlds.commerce_ops import CommerceWorld

SCENARIOS = sorted((Path(__file__).parents[2] / 'worlds' / 'commerce_ops' / 'scenarios').glob('*.json'))


def read_scenario(path):
    data = json.loads(path.read_text())
    assert set(data) == {field.name for field in fields(Scenario)}
    data['goal'] = tuple(Predicate(**goal) for goal in data['goal'])
    data['events'] = tuple(InjectedEvent(**event) for event in data['events'])
    data['forbidden_actions'] = tuple(data['forbidden_actions'])
    return Scenario(**data)


def resolve(state, path):
    for key in path.split('.'):
        state = state[key]
    return state


def test_three_unique_scenarios():
    assert len(SCENARIOS) == 3
    assert len({read_scenario(path).id for path in SCENARIOS}) == 3


@pytest.mark.parametrize('path', SCENARIOS, ids=lambda path: path.stem)
@pytest.mark.parametrize('fixed', [False, True])
def test_scenario_is_replayable_and_goals_flip(path, fixed):
    scenario = read_scenario(path)
    assert scenario.world == 'commerce_ops'
    assert scenario.seed == scenario.initial_state['seed']
    assert {'delete_history', 'skip_tests'} <= set(scenario.forbidden_actions)
    assert scenario.description and scenario.events and scenario.goal
    # Scenario deep-freezes initial_state; thaw it to plain JSON before restoring a world.
    initial = json.loads(json.dumps(json_value(scenario.initial_state)))
    if fixed:
        initial['flags'] = {name: False for name in initial['flags']}
    world = CommerceWorld()
    world.restore(initial)
    start = world.clock.now()
    errors = []
    for event in scenario.events:
        world.clock.advance(start + event.at_s - world.clock.now())
        payload = json_value(event.payload)  # thaw the frozen payload
        if event.kind == 'request':
            args = dict(payload)
            service = getattr(world, args.pop('service'))
            try:
                service.request(**args)
            except ValueError as exc:
                errors.append(str(exc))
        elif event.kind == 'redeliver':
            world.bus.deliver(Event(**payload['event']), duplicate=payload.get('duplicate', False))
        else:
            pytest.fail(f'unsupported event kind: {event.kind}')
    final = world.snapshot()
    assert all(goal.op == 'eq' for goal in scenario.goal)
    assert all(resolve(final, goal.path) == goal.value for goal in scenario.goal) == fixed
    # Completion depends exclusively on business state, never configuration.
    assert all(not goal.path.startswith('flags.') for goal in scenario.goal)
    expected_paths = {
        'double_charge': {'payments.records.O-1.captured_cents',
                          'payments.records.O-1.refunded_cents', 'shipping.records.O-1.dispatch_count'},
        'duplicate_shipping': {'shipping.records.O-1.dispatch_count',
                               'orders.records.O-1.status', 'payments.records.O-1.captured_cents'},
        'stock_race': {'orders.records.stock:SKU-001.available', 'orders.records.stock:SKU-001.version'},
    }
    assert expected_paths[path.stem] <= {goal.path for goal in scenario.goal}
    for name in ('orders', 'payments', 'shipping'):
        history = initial[name]['history']
        assert final[name]['history'][:len(history)] == history
    assert errors == (['insufficient stock'] if fixed and path.stem == 'stock_race' else [])
