# 3-minute demo script (template)

Fill the brackets after the problem statement is known. Every number on screen must come
from a file in `runs/` or `measure/results/` produced by a command shown in the README.

| Time | Screen | Say |
|---|---|---|
| 0:00–0:20 | One real-world example of the problem (public source, linked in the README) | "[Who] loses [what] because [the manual step]. Here is one public example." |
| 0:20–0:50 | The agent running on a seeded world: input arrives, the agent acts | "The agent reads [input], decides [action], and [does it] through the same tools a person uses." |
| 0:50–1:30 | Decision trace for one item: candidates, scores, which model, why it escalated or not | "Most items are settled by small task-specific models on SIE. This one was below the [rule], so it went to the large model. Every step is recorded." |
| 1:30–2:10 | Comparison table on held-out scenarios: rules only / large LLM only / this agent | "On [n] held-out scenarios with fixed seeds: goal met [x%] vs [y%], forbidden actions [a] vs [b], cost per item [$c] vs [$d]." |
| 2:10–2:40 | Another agent calling the same tools over MCP, with a dry run of a write tool | "Other agents can use it too. Write tools support a dry run, so nothing changes until approved." |
| 2:40–3:00 | Limits and what is next | "What this does not do yet: [limits]. Measured on synthetic data and [n] public examples." |

Checklist before recording
- Seeds and commands for every number are in the README.
- No personal data, keys, or local paths on screen.
- Captions are typed text (not baked into images) and readable on a phone.
