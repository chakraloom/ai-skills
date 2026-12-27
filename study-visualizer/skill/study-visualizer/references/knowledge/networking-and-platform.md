# Networking, delivery and platform

Questions to settle: which layer owns the failure; what is buffered and where; who times out first; what is retried and by whom; what the control plane does while the data plane keeps running.

## TCP
- **Core:** SYN, SYN-ACK, ACK → slow start → congestion avoidance → loss detection by duplicate ACKs or timeout → FIN from each side → TIME_WAIT on the side that closes first.
- **Numbers:** initial window of 10 segments; TIME_WAIT is 2×MSL (60 s on Linux); throughput ≤ window / RTT.
- **Gates:** accept queue has room; sequence inside the window; three duplicate ACKs; retransmission timer fired.
- **Breaks:** SYN flood; half-open connection after a peer crash; ephemeral port exhaustion; bufferbloat.
- **Traps:** Nagle plus delayed ACK adds latency; a successful send only means the kernel took the bytes; keepalive defaults to 2 hours on Linux.
- **Read:** RFC 9293, 5681, 6298, 6928.

## HTTP/2 and HTTP/3
- **Core:** one connection, many streams, frames, HPACK or QPACK header compression; HTTP/3 runs over QUIC on UDP with TLS 1.3 built in.
- **Gates:** ALPN result; stream limit; stream and connection flow-control windows; GOAWAY received.
- **Traps:** HTTP/2 still suffers TCP head-of-line blocking; an L4 balancer pins all of a client's gRPC calls to one backend; rapid stream reset is a denial-of-service vector.
- **Read:** RFC 9110, 9113, 9114, 9000.

## DNS
- **Core:** stub → recursive resolver → root → TLD → authoritative, with caching at each level.
- **Gates:** cached and TTL valid; negative cache; truncated answer means retry over TCP; DNSSEC chain valid (`SERVFAIL` otherwise).
- **Traps:** clients cache longer than the TTL; `ndots:5` in Kubernetes multiplies lookups; a CNAME cannot sit at the zone apex.
- **Read:** RFC 1034, 1035, 2308, 4033, 8484.

## Load balancing and service mesh
- **Core:** discover endpoints → health check → pick (round robin, least request, consistent hash) → connect → retry within a budget → outlier ejection.
- **Gates:** endpoint healthy; panic threshold; retry budget left; deadline left; mTLS identity allowed.
- **Traps:** a retry at each hop multiplies traffic; a deep health check can take down the whole fleet at once; drain time must exceed the longest request.
- **Read:** Envoy docs; Google SRE book chapters on load balancing and overload.

## Kubernetes control plane
- **Core:** kubectl → API server (authentication, authorization, admission) → etcd → controllers watch and reconcile → scheduler binds the pod → kubelet starts it through CRI, CNI and CSI → endpoints updated → traffic flows.
- **Gates:** authentication (401); RBAC (403); admission webhooks; resourceVersion conflict (409); scheduler filters then scores; readiness probe passes.
- **Blocks:** API server, etcd, scheduler, controller manager, kubelet, container runtime, kube-proxy or eBPF data path, CoreDNS.
- **Numbers:** default termination grace period 30 s; etcd request limit about 1.5 MB; node lease 40 s by default.
- **Breaks:** etcd loses quorum (running pods continue, changes stop); failing webhook with `failurePolicy: Fail` blocks deploys; OOMKilled (exit 137); image pull failure.
- **Traps:** endpoint removal and SIGTERM happen in parallel, so add a preStop delay; a CPU limit throttles, a memory limit kills; liveness probes that check dependencies cause restart storms; Secrets are only base64 unless encryption at rest is on.
- **Read:** Kubernetes documentation (Concepts, API access control); enhancement proposals.

## Containers
- **Core:** image layers → overlay filesystem → namespaces isolate the view, cgroups limit use, capabilities and seccomp limit syscalls → runtime executes PID 1.
- **Traps:** PID 1 ignores signals it does not handle and must reap children; containers share the kernel; root in a container is root on the host without user namespaces.
- **Read:** OCI image and runtime specs; `namespaces(7)`, `cgroups(7)`.

## CI/CD and supply chain
- **Core:** commit → build in isolation → test → sign and attest → store by digest → verify on admission → progressive rollout → automatic rollback.
- **Gates:** provenance matches the source; signature valid; policy passes; canary metrics inside the budget.
- **Traps:** tags move, digests do not; secrets reach forked pull requests through unsafe triggers; a rollback does not undo a schema migration.
- **Read:** SLSA specification; Sigstore docs.
