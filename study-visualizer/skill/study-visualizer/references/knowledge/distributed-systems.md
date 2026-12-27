# Distributed systems, consensus and messaging

Questions to settle: what counts as committed and where it is durable; what a client may observe during a failure; who decides who is leader and how an old leader is stopped; what a retry does.

## Raft
- **Core:** follower times out → becomes candidate, increments term, votes for itself → majority vote makes a leader → leader appends the entry, replicates with AppendEntries → majority stored makes it committed → apply to the state machine → reply.
- **Numbers:** quorum is `floor(n/2)+1`; 5 nodes tolerate 2 failures; the paper suggests election timeouts of 150 to 300 ms; the rule is broadcast time ≪ election timeout ≪ time between failures.
- **Gates:** RPC term ≥ current term (otherwise reject and return the newer term); candidate log at least as up to date (last term, then last index); `prevLogIndex` and `prevLogTerm` match; majority matchIndex; entry is from the current term before counting replicas.
- **Blocks:** term and vote (persistent), log (persistent), state machine, commitIndex and lastApplied (volatile), nextIndex and matchIndex per follower, snapshot store, election timer.
- **Breaks:** partitioned leader keeps accepting writes it cannot commit; split vote; follower with a conflicting log; disk that lies about fsync; stale read from an old leader.
- **Traps:** a leader may not commit an older-term entry by counting replicas (paper, figure 8); reads need ReadIndex or a lease to be linearizable; membership changes need joint consensus or one-at-a-time changes; even cluster sizes add no tolerance.
- **Read:** Ongaro and Ousterhout, "In Search of an Understandable Consensus Algorithm"; Ongaro's thesis; etcd docs.

## Paxos and Multi-Paxos
- **Core:** prepare(n) → promise with the highest accepted value → accept(n, v) → chosen on a majority. Multi-Paxos skips prepare while the leader is stable.
- **Traps:** a proposer must adopt the highest-numbered accepted value it hears about; duelling proposers can livelock; the paper leaves log management to you.
- **Read:** Lamport, "Paxos Made Simple"; "Paxos Made Live".

## Apache Kafka
- **Core:** producer batches per partition → leader appends to its log → followers fetch → high watermark advances when in-sync replicas have it → consumers read up to it → group commits offsets.
- **Numbers:** a safe setup is replication factor 3, `min.insync.replicas=2`, `acks=all`; `max.poll.interval.ms` defaults to 5 minutes; the default max record batch is about 1 MB.
- **Gates:** ISR size ≥ min.insync.replicas (`NotEnoughReplicas`); producer epoch and sequence (`OutOfOrderSequence`, `ProducerFenced`); consumer generation current (`IllegalGeneration`, `RebalanceInProgress`); read_committed stops at the last stable offset.
- **Blocks:** partition log and segments, page cache, replica fetcher, KRaft controller quorum, group coordinator, transaction coordinator, offsets topic.
- **Breaks:** unclean leader election loses data; slow consumer triggers rebalance storms; crash between processing and commit gives duplicates; hot partition.
- **Traps:** ordering holds per partition only; adding partitions changes key placement; exactly-once covers Kafka-to-Kafka, not your database; `acks=all` means all in-sync replicas, not all replicas.
- **Read:** Kafka documentation (design, configuration); KIP-98, KIP-101, KIP-500, KIP-848.

## Two-phase commit and sagas
- **Core 2PC:** prepare → participants persist and vote → coordinator logs the decision → commit or abort. **Saga:** local transactions with compensations, by orchestration or choreography.
- **Gates:** every vote yes; decision durable before telling anyone; compensation idempotent; pivot step passed.
- **Breaks:** coordinator dies after prepare, participants hold locks; compensation fails; dirty reads between saga steps.
- **Traps:** a saga has no isolation, so design semantic locks; compensation is a new action, not an undo; some steps cannot be compensated and must come last.
- **Read:** Garcia-Molina and Salem, "Sagas"; Gray and Lamport, "Consensus on Transaction Commit".

## Quorum replication (Dynamo style)
- **Core:** hash ring → N replicas → write waits for W, read waits for R → read repair, hinted handoff, anti-entropy.
- **Traps:** `R + W > N` is not linearizability when quorums are sloppy or writes race; last-write-wins silently drops data under clock skew; tombstones must outlive repair or deleted data returns.
- **Read:** DeCandia et al., "Dynamo"; Cassandra docs.

## Distributed locks and leases
- **Core:** acquire with TTL → receive a fencing token → do work → renew → release only if still owner.
- **Gates:** lease still valid; storage rejects a lower fencing token; owner id matches on release.
- **Breaks:** long pause after acquiring, lease expires, two holders act.
- **Traps:** a lock without a fencing token only improves efficiency, it does not protect correctness; wall clocks jump.
- **Read:** Kleppmann, "How to do distributed locking"; Gray and Cheriton, "Leases"; Chubby paper.

## Rate limiting
- **Core:** identify caller → load counter or bucket → refill → decide → respond with remaining quota.
- **Numbers:** token bucket allows a burst of capacity B then rate r; a fixed window can pass up to twice the limit across a boundary.
- **Gates:** tokens ≥ cost (HTTP 429 with `Retry-After`); store reachable, otherwise fail open or closed by policy.
- **Traps:** read-then-write races need an atomic script; per-node limits multiply with autoscaling; retries without jitter synchronise clients.
- **Read:** RFC 6585; Stripe and Cloudflare engineering posts.

## Idempotency, retries and delivery guarantees
- **Core:** client sends a key → server records key and result atomically with the effect → a repeat returns the stored result.
- **Gates:** key seen; same payload hash; first attempt still running; deadline not passed.
- **Traps:** "exactly once" is at-least-once delivery plus deduplication; retries at several layers multiply load; the key needs a retention period longer than the client's retry window.
