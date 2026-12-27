# Token Cost Guide

Lessons learned from running a 5-agent / 5-service build: a single multi-day
orchestrator session burned **$100+/day** in 4–6 hours while developer agents
used only 20–30% of their limits. Every turn re-reads the full conversation
history.

## Practices That Keep Costs Low

1. **Fresh session per task or per day.** Before closing, ask the agent to write
   a half-page handoff (decisions, current state, next step) and send it via
   `collab send --type handoff`.
2. **Separate sessions per role/service.** Do not mix orchestration and coding in
   one long chat history.
3. **Use summary keys first.** Run `collab summary --task <id>` to check status
   in one line; read full `data` only when there is a blocker or review.
4. **Manual `/compact` at task boundaries.** Auto-compact fires only near a full
   context—after you have already paid for every oversized turn.
5. **Keep standards in `SKILL.md`.** Fresh sessions load only the skill rules
   they need instead of re-pasting long prompts.
6. **Multi-vendor quota balancing.** When one subscription (e.g., Claude Code or
   Antigravity) nears its 5-hour/weekly quota, post a compact `handoff` message
   and pick up the task in a fresh session on the other vendor.
7. **Never send ciphertext to agents.** The `collab` bridge decrypts before
   printing, so encryption adds zero token overhead.
