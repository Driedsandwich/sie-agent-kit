# worlds

Seeded synthetic worlds with ground truth. Each world is a package `worlds/<name>/`
with a generator `generate(seed: int) -> World`, mock services built on
`agentkit.mockkit`, a few scenarios under `worlds/<name>/scenarios/*.json`, and tests.
Same seed, same world, byte for byte.
