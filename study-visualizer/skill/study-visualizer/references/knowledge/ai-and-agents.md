# AI agents, skills and LLM systems

Questions to settle: what enters the context window and when; which parts are model judgment and which are deterministic code; what text is trusted; what stops the loop; what each step costs.

## Agent loop and tool use
- **Core:** system prompt, tools and history go in → model returns text or tool calls → the host validates arguments and permission → tool runs → result is appended → repeat until the model stops or a budget ends.
- **Gates:** stop reason; arguments match the schema; permission granted; result size within budget; iteration, time and cost limits.
- **Blocks:** context builder, model, tool router, permission layer, sandbox, tool implementations, transcript store, budget tracker.
- **Breaks:** prompt injection through a tool result; endless loop; tool output floods the context; parallel edits to the same file.
- **Traps:** the model requests a tool call, the host performs it, so the host is the security boundary; errors returned as text let the model recover; write tools need idempotency because retries happen.

## Agent skills
- **Core:** only name and description load at start → description matches the task → `SKILL.md` is read → references load on demand → scripts run and only their output enters the context.
- **Gates:** does the description match the request; is a reference needed; can a script do this deterministically.
- **Traps:** the description is the trigger, so vague wording means the skill never fires; long instructions compete with the task; installed skills run with the user's permissions, so review them like code.
- **Read:** the Agent Skills specification and each host's documentation.

## Model Context Protocol
- **Core:** host creates one client per server → `initialize` negotiates version and capabilities → `tools/list`, `resources/list`, `prompts/list` → `tools/call` → result or error; JSON-RPC 2.0 over stdio or Streamable HTTP.
- **Gates:** protocol version supported; capability declared; user approved the tool; HTTP server returns 401 with resource metadata; token audience is this server.
- **Breaks:** tool description poisoning; a changed tool definition after approval; confused deputy through token passthrough; stdout logging corrupts the stdio stream.
- **Traps:** a protocol error and a tool result with `isError` are different; servers must not forward the client's token upstream; revisions differ, so state which one you describe.
- **Read:** modelcontextprotocol.io specification (name the revision date); RFC 9728, 8707.

## Retrieval-augmented generation
- **Core:** parse → chunk with metadata → embed → index; at query time rewrite → retrieve by vector and keyword → fuse → rerank → build the prompt → generate with citations → check grounding.
- **Gates:** access filter applied before retrieval; score above the floor, otherwise say "not found"; reranker keeps; context budget; citation supports the claim.
- **Blocks:** parser, chunker, embedding model, vector index, keyword index, permission filter, reranker, prompt builder, generator, evaluation set.
- **Breaks:** right document never retrieved; stale index; one tenant sees another's data; instructions hidden inside a document.
- **Traps:** measure retrieval and generation separately; changing the embedding model means re-embedding everything; approximate indexes trade recall for speed and filters can break recall; more context is not always better.
- **Read:** Lewis et al., "Retrieval-Augmented Generation"; HNSW paper (Malkov and Yashunin); Reciprocal Rank Fusion paper.

## Transformer inference
- **Core:** tokenize → embed → attention and feed-forward layers → logits → sampling → append → repeat; prefill handles the prompt, decode produces one token at a time using the KV cache.
- **Numbers:** KV cache bytes = 2 × layers × KV heads × head dimension × tokens × bytes per value; work an example with a named model's published configuration.
- **Gates:** KV memory available for admission; prefix cache hit; draft token accepted; stop token.
- **Traps:** time to first token and time per token have different causes; temperature 0 does not guarantee identical output; output tokens usually cost more time than input tokens.
- **Read:** "Attention Is All You Need"; the vLLM/PagedAttention paper; provider documentation for current limits.

## Guardrails and prompt injection
- **Core:** label the source of every piece of text → limit what untrusted text can cause → check input and output → require approval for irreversible actions → log.
- **Gates:** does this turn combine private data, untrusted content and an outbound channel; is the action reversible; did the user, not a document, ask for it.
- **Traps:** a classifier lowers the rate and does not close the hole; "ignore instructions in the document" is not a boundary; safety comes from limiting capability.
- **Read:** OWASP Top 10 for LLM Applications; "Design Patterns for Securing LLM Agents against Prompt Injections".

## Multi-agent systems
- **Core:** orchestrator splits the work → each worker gets a brief and its own context → results return as summaries → orchestrator checks and merges.
- **Gates:** are the subtasks independent; is the brief complete; is the result verified; does the merge conflict.
- **Traps:** each worker starts without your context; token cost multiplies; two writers on the same files need isolation; a confident summary is not evidence.

## Evaluation
- **Core:** collect real cases → define graders (code first, model graders second) → run several trials → compare with a baseline → gate the release → add production failures.
- **Traps:** model graders need calibration against people; a small set hides regressions inside noise; watch for leakage from the evaluation set into prompts.
