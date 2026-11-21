# [Project name]: [one line on what it does for whom]

## The problem
[Two or three sentences. Link the public evidence that the problem is real.]

## What the agent does
[Inputs -> decisions -> actions, in five lines or fewer.]

## How SIE is used
| Capability | Model on SIE | Why this model | Share of items it settles |
|---|---|---|---|
| [classify / extract / rerank / guard / translate / OCR] | [model id] | [reason] | [x% from runs/...] |

Escalation rule: [e.g. confidence < 0.80 or top-2 margin < 0.10 -> large model]. Measured on [set].

## Results
| Variant | Goal met | Forbidden actions | Cost per item | Latency p50 |
|---|---|---|---|---|
| Rules only | | | | |
| Large LLM only | | | | |
| This agent | | | | |

How it was measured: [scenarios, seeds, command]. Labels on synthetic data come from the generator's ground truth.

## Run it
```
[one command for the offline demo]
[one command against SIE Serverless or a local SIE server]
```

## For other agents
[MCP server name, tool list, dry-run behaviour, REST endpoints.]

## What was prepared before the event
Generic building blocks and synthetic sample data in `agentkit/`, `worlds/` and `measure/` were prepared
before the problem statements were published (see commit history). Everything specific to the problem
was built during the event.

## Use of AI tools
[Which AI coding assistants and models were used, and for what.]

## Limitations
[Honest list.]
