# Domain classifier and 10-pillar completeness rubric

This rubric is how `study-visualizer` **auto-picks engineering depth, edge cases, and verification standards** without forcing the user to specify them on every prompt.

Target audience: **Working Software Engineers, Tech Leads, and System/Security Architects.**
Never emit shallow textbook definitions, flashcards, or trivia quizzes.

Facts, numbers, gates and sources per topic live in [knowledge/index.md](knowledge/index.md). This file says what a complete document must cover.

---

## 1. Domain Archetype Auto-Classifier

Before drafting `<slug>.study.json`, classify the user's topic into one primary archetype (and blend a secondary archetype if relevant) to auto-select what must be inspected and animated:

| Archetype | Example Topics | Mandatory Auto-Picked Checks & Visual Elements |
|---|---|---|
| **A. Auth, Identity & Wire Protocols** | Kerberos v5, SAML 2.0, OAuth2 / OIDC + PKCE, TLS 1.3, mTLS / SPIFFE, DNSSEC, gRPC, MCP | **1)** Explicit C4 Trust Zones (*Untrusted Client/Browser* vs *DMZ/SP* vs *IdP/KDC Enclave*).<br>**2)** Front-channel (browser redirect/POST) vs Back-channel (direct mTLS/HTTPS) distinction.<br>**3)** **Key Possession & Envelope Opacity** on every token/ticket (*who encrypts/signs each nested block and who CANNOT read it*).<br>**4)** Clock skew / TTL / nonce / replay-cache checks.<br>**5)** Playable scenarios for replay, clock skew, or forgery/wrapping (e.g., Golden Ticket, SAML XSW, missing PKCE). |
| **B. Distributed Consensus, Replication & Messaging** | Raft, Multi-Paxos, Kafka ISR & Transactions, 2PC vs Saga, Gossip/CRDT, Rate Limiters | **1)** Monotonic epoch/term/offset state on every node card (`term`, `commitIndex`, `highWatermark`).<br>**2)** Quorum math ($2f+1$) and durability boundary (in-memory vs `fsync` WAL before ACK).<br>**3)** Playable scenarios for network partition / split-brain, stale-leader reads, duplicate delivery, or consumer rebalance storms.<br>**4)** Idempotency keys, backpressure, and retry-with-jitter semantics. |
| **C. Storage Engines, Databases & Concurrency** | Postgres/InnoDB MVCC, LSM-Trees vs B+Trees, WAL & ARIES Crash Recovery, Lock Managers, CPU Cache Coherency | **1)** Memory vs Durable Disk zones (`Shared Buffers / MemTable` vs `WAL / SSTable / Heap`).<br>**2)** Exact byte/tuple/page header fields (`xmin`, `xmax`, `ctid`, `LSN`, fence pointers, bloom filters).<br>**3)** Playable scenarios for concurrent read/write visibility, write skew / phantom reads, crash mid-checkpoint, or compaction/autovacuum amplification. |
| **D. Software Architecture & Design Patterns** | Transactional Outbox, CQRS + Event Sourcing, Circuit Breaker / Bulkhead, Hexagonal, Local Repo Subsystems | **1)** Module/service dependency direction and transaction boundaries (what happens inside one DB tx vs eventual consistency across brokers).<br>**2)** Failure scenario showing the naive anti-pattern (e.g., dual-write bug without Outbox; cascading thread-pool exhaustion without Bulkhead).<br>**3)** Concrete payload/interface contracts and when the pattern is **over-engineering** (Anti-Fit). |
| **E. AI Agents, Skills & LLM Orchestration** | Agent Skills (`SKILL.md`), MCP Servers & Auth, RAG / Hybrid Search, Multi-Agent Handoffs, Prompt Guardrails | **1)** **Context-Window Budget & Progressive Disclosure** (what loads at startup vs on-demand vs executes zero-token out-of-context).<br>**2)** **Stochastic LLM vs Deterministic Code/Sandbox Boundary**.<br>**3)** Playable scenario for prompt injection / untrusted tool output, hallucinated schema/coordinates, or quota/timeout handoff. |

---

## 2. The 10-pillar completeness standard

Every `<slug>.study.json` must cover all 10 pillars:

### Pillar 1: First-Principles Mental Model & Core Invariants
- **`fundamentalProblem`**: The real constraint that makes naive designs fail (e.g., *"How do mutually distrustful clients and servers authenticate over a packet-sniffable network without ever sending passwords or forcing servers to store per-client session state?"*).
- **`mentalModel`**: A sharp 2–4 sentence architectural intuition a staff engineer can carry into a design review.
- **`invariants`**: 3–5 non-negotiable guarantees that hold across every valid execution step.
- **`nonGoals`**: 2–4 things people mistakenly assume the technology does (e.g., *"Kerberos authenticates principals; it does NOT define fine-grained RBAC authorization—that comes from AD PAC / app ACLs"*).

### Pillar 2: Topology and the boundaries that matter
- Group 2–7 core actors into **2–4 `zones`**. Choose the boundary that explains the topic: trust for authentication, failure domain and network for consensus, storage and transaction for databases, runtime for agents, ownership for services.
- Expand the same system into `blockDiagram`: internal sub-modules, who owns which state, who holds which secret, which interface each block exposes, and the blast radius of each.
- Every cross-zone step must state `boundaryCrossed` and `protocol` (transport + port/encoding).

### Pillar 3: Happy-Path Causal Flow (`6–10` Steps)
- Model **both** wire hops (`from != to`) and critical internal transitions (`from == to`, e.g., local key derivation, WAL `fsync`, XML canonicalization + signature check).
- Keep step order strictly causal (`S1`, `S2`, …).

### Pillar 4: Concrete Wire / Token / State Payload Anatomy
- Every step includes `payload`:
  - `format`: e.g., `ASN.1 DER (KRB_AS_REP)`, `HTTP 302 / SAML AuthnRequest XML`, `Raft AppendEntries RPC`, `Postgres Heap Tuple Header`.
  - `summary`: 1-line description of the envelope.
  - `fields[]`: 3–6 concrete fields with `name`, `value`, `protection` (`cleartext` | `encrypted` | `signed` | `internal`), `keyOrAuthority` (who encrypted/signed or owns it), and `note` (why it exists / who can or cannot read it).

### Pillar 5: Playable Failure & Security / Edge-Case Scenarios (`>= 1`, Recommended `2`)
- Never ship only a Happy Path. Include the scenarios that teach most for this topic: failure, race, timeout, recovery, failover, degradation, alternative or attack. Add an attack only where an adversary is realistic. Play them on the **same topology** so the engineer can toggle tabs and watch **where and why the flow breaks or gets exploited**.
- Describe each step with `outcome`: delivery, check and impact are separate facts. A refused request can be the correct result, and an accepted one can be the harm.
- Pair playable scenarios with `failureModes[]` (`4–6` rows covering vector, blast radius / violated invariant, detection signal, and mitigation).

- Express the same checks as `flowDiagram`: every validation gate in its real order, both exits, the real error on the failing exit, and one highlight path per scenario. Show which gates an attack passes, because that is usually the lesson.

### Pillar 6: Senior-Engineer Nuances ("Gotchas") (`4–6` Items)
- Each nuance contrasts:
  - **`trap`** (*"What engineers often assume"*) vs.
  - **`reality`** (*"What actually happens in production"*) + **`implication`** (*"How to design/operate around it"*).

### Pillar 7: ADR-Style Trade-Off Matrix
- Compare the target technology against **2–3 realistic alternatives** across **5–6 concrete dimensions** (e.g., Round-Trips/Latency, Server Statefulness, Revocation Speed, Browser/Internet Friendliness, Operational Blast Radius, Best Fit / Anti-Fit).

### Pillar 8: Verification Commands & Production Readiness Checklist
- Each step carries `cliVerify` with its `cliKind` (real `kinit`/`klist`, `openssl`, `curl`, `wireshark` filter, `psql`, `kubectl`, or code snippet).
- Top-level `readinessChecklist[]` (`6–8` items grouped by `Security`, `Reliability`, `Operations`, or `Observability`) with concrete Day-2 rationale.

### Pillar 9: Deep dives into internals
- 4 or more `deepDives`, each on something the walkthrough cannot show: message or record format, key hierarchy, state machine, algorithm, performance model, operations and rotation, version differences.
- At least one worked example with real numbers and one configuration or command listing the reader can adapt.

### Pillar 10: Reference material
- `keyNumbers`: defaults, limits, ports and timeouts, each with the reason it matters.
- `glossary`: every term a newcomer would have to look up.
- `sources`: primary documents, each with what it is good for.

---

## 3. Questions every document answers

Skip a question only if it does not apply, and say so.

| Question | Where the answer goes |
|---|---|
| Why does this exist, and which simpler approach fails? | `fundamentalProblem` |
| Which assumptions must stay true? | `facts` (assumption), `holdsWhen` |
| What state exists, where is it stored, who owns it? | `blocks[].ownedState`, `persistent`, `lifecycles` |
| What crosses each boundary? | `payload.fields`, `connections` |
| Which checks run, in which order? | `flowDiagram` |
| What happens when a part is slow or gone? | scenarios (timeout, degradation, failure) |
| How does it recover? | scenarios (recovery, failover), `deepDives` |
| What does it guarantee, and what not? | `facts` (guarantee, non-guarantee), `nonGoals` |
| What changes at scale? | `deepDives`, `nuances` |
| How would an engineer diagnose it? | `troubleshooting`, `cliVerify` |
| When should an architect avoid it? | `tradeoffs` |
| What is required, what is a choice, a default or an example? | `basis`, `facts` (implementation) |

Then review the result with [content-review.md](content-review.md).
