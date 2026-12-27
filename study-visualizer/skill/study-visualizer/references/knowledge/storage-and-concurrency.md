# Storage engines, databases and concurrency

Questions to settle: what is in memory and what is on disk at each step; which write makes it durable; who can see which version; what cleans up; what happens after a crash at each point.

## PostgreSQL MVCC
- **Core:** a write creates a new tuple version with `xmin`, the old one gets `xmax` → readers take a snapshot (xmin, xmax, in-progress list) → visibility test per tuple → commit flips the state in `pg_xact` → vacuum removes versions no snapshot can see.
- **Numbers:** 8 KB pages; 23-byte tuple header; `autovacuum_vacuum_scale_factor` 0.2 plus a threshold of 50 rows; transaction ids are 32-bit and compared modulo 2^31; `autovacuum_freeze_max_age` 200 million. Check per version: the cap `autovacuum_vacuum_max_threshold`, and when wraparound warnings begin (100 million ids left in version 19).
- **Gates (read):** xmin is this transaction; xmin running or later in the snapshot (tested before commit status); xmin committed in `pg_xact`; then the same tests for xmax, where unset, aborted or not visible means the row is visible.
- **Gates (write):** another transaction is changing the row (wait); it committed a change (READ COMMITTED checks `WHERE` again on the new version, REPEATABLE READ fails with `40001`); HOT possible (no indexed column changed, room on the page); deadlock (`40P01`).
- **Blocks:** shared buffers, heap, index, WAL buffers, WAL files, checkpointer, background writer, autovacuum, visibility map, free space map, lock manager.
- **Breaks:** long transaction holds back vacuum and bloats tables; write skew under REPEATABLE READ; id wraparound forces shutdown to protect data; lost update under READ COMMITTED read-modify-write.
- **Traps:** plain VACUUM returns space for reuse, not to the OS; REPEATABLE READ is snapshot isolation; a SELECT can write pages (hint bits); an index-only scan needs the visibility map; idle-in-transaction sessions are a production hazard.
- **Read:** PostgreSQL manual chapters "Concurrency Control", "Routine Vacuuming", "WAL"; source `heapam_visibility.c`.

## InnoDB
- **Core:** clustered index holds the row → update in place, old version in undo log → read view decides visibility → redo log makes it durable → purge removes old undo.
- **Numbers:** 16 KB pages; default isolation REPEATABLE READ; `innodb_flush_log_at_trx_commit=1` for full durability.
- **Traps:** next-key locks take gaps and cause surprising deadlocks (error 1213); random primary keys split pages; secondary indexes store the primary key; doublewrite protects against torn pages.
- **Read:** MySQL Reference Manual, InnoDB chapters.

## Write-ahead logging and crash recovery (ARIES)
- **Core:** log record before page flush → commit after the log is durable → fuzzy checkpoint → recovery runs analysis, redo, undo with compensation records.
- **Gates:** `pageLSN >= recordLSN` means skip redo; flushed LSN ≥ commit LSN before replying; checksum valid.
- **Breaks:** crash after commit but before page flush (redo saves it); torn page; failed fsync treated as success.
- **Traps:** after a failed fsync the kernel may drop the dirty page, so retrying is not safe; group commit trades latency for throughput.
- **Read:** Mohan et al., "ARIES"; PostgreSQL WAL docs.

## LSM trees (RocksDB, Cassandra)
- **Core:** write to WAL and memtable → memtable becomes immutable → flush to a sorted file in L0 → compaction merges levels → reads check memtable, then levels with bloom filters.
- **Numbers:** about 10 bits per key gives roughly 1% bloom false positives; leveled compaction commonly uses a size ratio of 10.
- **Gates:** memtable full; L0 file count reaches slowdown or stop limits; bloom says no; tombstone found.
- **Traps:** pick two of read, write and space amplification; range scans get no help from ordinary bloom filters; many tombstones make reads slow; write stalls look like an outage.
- **Read:** O'Neil et al., "The Log-Structured Merge-Tree"; RocksDB wiki.

## B+ trees
- **Core:** descend from root by separators → leaf holds sorted entries → insert, split when full → separators move up; siblings are linked for scans.
- **Traps:** monotonic keys concentrate writes on the last leaf; low-selectivity indexes lose to a scan; Lehman-Yao right links let readers proceed during splits.

## Isolation levels
- Map the level to the anomaly it allows: dirty read, non-repeatable read, phantom, lost update, write skew, read-only anomaly. Always show two concurrent transactions side by side with actual row values.
- **Read:** Berenson et al., "A Critique of ANSI SQL Isolation Levels"; Cahill et al., "Serializable Isolation for Snapshot Databases"; Jepsen reports.

## Caching (Redis, CDN, application)
- **Core:** cache-aside: miss → load → set with TTL; write → update the store, then delete the key.
- **Gates:** hit; TTL valid; value not negative-cached; lock acquired for refill.
- **Breaks:** stampede on a hot key; stale set after invalidation; eviction under memory pressure; asynchronous failover loses acknowledged writes.
- **Traps:** delete rather than update on write; add jitter to TTLs; one large key can block a single-threaded server; the cache becomes a hard dependency when the store cannot carry the full load.

## Memory models, locks and lock-free code
- **Core:** store buffers and reordering → acquire and release edges create happens-before → atomics order other memory.
- **Gates:** compare-and-swap succeeded; version unchanged (ABA); lock uncontended (futex fast path).
- **Traps:** `volatile` in C is not synchronisation; x86 hides bugs that ARM shows; false sharing on a cache line (often 64 bytes) ruins scaling.
- **Read:** C++ memory model reference; "What Every Programmer Should Know About Memory"; the Go and Java memory model documents.
