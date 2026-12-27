# Knowledge base: how to go from a short prompt to a deep document

Use this whenever the prompt is short ("study Raft", "explain SAML"). The user should not have to ask for depth. Load this file, then only the domain file you need.

## 1. Pick the domain file

| Topic smells like | Load |
|---|---|
| Login, SSO, tokens, tickets, certificates, API auth, MCP auth | `auth-protocols.md` |
| Consensus, replication, queues, streams, sagas, rate limits | `distributed-systems.md` |
| Databases, transactions, indexes, WAL, locks, caches, memory models | `storage-and-concurrency.md` |
| HTTP, TCP, DNS, load balancing, service mesh, containers, Kubernetes | `networking-and-platform.md` |
| Design patterns, module structure, DDD, resilience, a local repo | `software-architecture.md` |
| LLMs, agents, RAG, skills, MCP tools, guardrails, evals | `ai-and-agents.md` |

A topic can need two files (OAuth for MCP servers needs auth and AI). A topic with a card gives you a head start, not a finished answer. A topic without a card follows section 3.

## 2. How to use a topic card

Each card lists, in order: **Core** (the mechanism in causal order), **Numbers**, **Gates** (what becomes `flowDiagram` decisions), **Blocks** (what becomes `blockDiagram` sub-modules), **Breaks** (failure and attack scenarios), **Traps** (nuances), **Read** (primary sources).

1. Turn every gate into a decision node with its real error code on the failing exit.
2. Turn every block into a block with owned state, secrets, interfaces and blast radius.
3. Turn at least two entries under Breaks into playable scenarios. Look for messages that travel at the same time and model them as a `group`.
4. Check anything version-dependent against the source named under Read before you state it.

Cards hold stable facts. Defaults, limits and deprecations move, so verify them if you have web access. If you cannot verify a number, say which version it applies to or leave it out. Never invent an RFC section, error code, flag or default.

## 3. Method for a topic with no card

Answer these from primary sources, in this order. Each answer has a home in the spec.

| Question | Where it goes |
|---|---|
| What constraint makes the obvious solution fail? | `firstPrinciples.fundamentalProblem` |
| What single trick does this design use? | `firstPrinciples.mentalModel` |
| What must hold at every moment, and who enforces it? | `invariants`, `invariantCheck` |
| Who holds which secret or piece of state, and who must never see it? | `blockDiagram.blocks[].secrets`, `ownedState` |
| What exact bytes, fields or records move at each hop? | `payload.fields` |
| In what order does the receiver check things, and what error does each check return? | `flowDiagram` gates |
| What happens if a message is lost, late, duplicated, reordered or forged? | failure scenarios |
| What happens if a participant crashes halfway, or comes back with old state? | failure scenarios |
| Which defaults hurt people in production? | `keyNumbers`, `nuances` |
| What do operators look at when it breaks? | `cliVerify`, `failureModes.detection` |
| What would I pick instead, and when? | `tradeoffs` |

Source order: specification or RFC, official manual, source code, the original paper, vendor engineering posts. Use blog posts to find leads, not as proof.

## 4. What "detailed" means here

The compiler enforces minimum counts. Counts do not make a document good, so also check these:

- **Deep dives explain internals.** Good subjects: message or record format, key hierarchy, state machine, algorithm with a worked example, performance model, operations and rotation, version differences. A deep dive that repeats the walkthrough is wasted.
- **At least one worked example with real numbers**: a clock-skew calculation, a quorum count, a visibility check on actual transaction ids, a token budget.
- **At least one full configuration or command listing** that a reader could adapt.
- **Every error is named** as the system prints it, with its code.
- **Every claim about safety says what it depends on.** "Safe" alone is not a claim. Record it in `facts`.
- **Nothing is there to reach a count.** If the topic does not need a section, use `depthExceptions`.
- **The document says when not to use the thing.**

## 5. Writing style

- Write for a working engineer who is new to this topic. Explain the idea first, then name it.
- Short sentences, plain verbs, one idea per paragraph. Define a term before using it.
- Say what a component does, not that it is "robust" or "powerful". Remove every adjective that could describe any product.
- Prefer a table for comparisons, a numbered list for order, and prose for reasons.
- Use `code` for identifiers, fields, commands and error names. Use `**bold**` rarely. No other markup is rendered.
