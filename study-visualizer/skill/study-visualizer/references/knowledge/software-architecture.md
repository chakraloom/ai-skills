# Software architecture, patterns and codebases

Questions to settle: which way dependencies point; where the transaction ends; what is guaranteed after it ends; what the naive version gets wrong; when the pattern costs more than it saves.

## Transactional outbox
- **Core:** in one database transaction write the business row and an outbox row → commit → relay reads the outbox (polling or change data capture) → publishes → marks sent → consumer deduplicates by message id.
- **Gates:** transaction commits; relay claims the row (`FOR UPDATE SKIP LOCKED`); broker acknowledges; consumer has seen the id.
- **Breaks:** the dual write without it (commit succeeds, publish fails); relay crashes after publishing, which gives a duplicate; outbox grows without cleanup.
- **Traps:** delivery is at least once, so consumers must be idempotent; ids assigned before commit can become visible out of order; ordering holds per key at most.
- **Read:** Debezium outbox documentation; microservices.io.

## CQRS and event sourcing
- **Core:** command → load the stream → rebuild the aggregate → check rules → append events with the expected version → projections update read models later.
- **Gates:** expected version matches; invariant holds; projection position; snapshot usable.
- **Traps:** they are separate patterns, use one without the other if that is enough; events are a public contract, so plan upcasting; personal data in an immutable log needs crypto-shredding; users must see their own writes.
- **Read:** Fowler on CQRS and Event Sourcing; Greg Young's CQRS documents.

## Circuit breaker, bulkhead, timeout, retry
- **Core:** closed → failures cross the threshold → open and fail fast → after a wait, half-open → trial calls → closed or open again.
- **Gates:** breaker state; failure rate with a minimum number of calls; bulkhead slot free; deadline left; error is retryable.
- **Breaks:** slow dependency fills the thread pool and takes down unrelated endpoints.
- **Traps:** timeouts come first, a breaker cannot see calls that never return; order matters (retry inside or outside the breaker changes counts); a fallback that hits another weak dependency spreads the failure.
- **Read:** Nygard, "Release It!"; resilience4j docs; AWS Builders' Library on timeouts, retries and backoff.

## Hexagonal, clean and layered architecture
- **Core:** adapter receives input → port → use case → domain → outbound port → adapter. Source dependencies point inwards only.
- **Gates:** does the domain import a framework; is the port phrased in domain words; where does the transaction start.
- **Traps:** one interface per class is ceremony, not a port; mapping at every boundary has a real cost; a CRUD app rarely needs it.

## Domain-driven design
- **Core:** bounded context → aggregate as the consistency boundary → domain events between contexts → anti-corruption layer at the edge.
- **Traps:** one transaction per aggregate; large aggregates cause contention; the same word means different things in different contexts, and that is fine.

## Classic object patterns (Strategy, Observer, Decorator, State and others)
- Always show: the code before, the change request that hurts, the code after, the call sequence at run time, and the language feature that may replace the pattern (functions, sum types, middleware).
- Flow gates: which implementation is chosen and by whom; what happens when none matches; what happens when an observer throws.

## A local codebase or subsystem
1. Read the entry points, the build file and the tests before drawing anything.
2. Trace one real request end to end. Each step cites `path:line`.
3. Blocks are modules that exist. Interfaces are exported functions or routes that exist.
4. Gates are real conditionals, with the real error or return value.
5. Failure scenarios come from error handling that exists or is missing. Mark missing handling as a finding.
6. Put anything you inferred, rather than read, in a `note`.
