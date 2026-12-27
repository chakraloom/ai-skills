# Content review

A document can pass every automatic check and still teach something false. This phase looks for that. It is required, and its result is stored in `review`.

1. How to review
2. The nine questions
3. Simple without being wrong
4. Facts, lifecycles and the running example
5. What is checked by whom

---

## 1. How to review

Do this after the document builds, not while you write it. Build the first version with `--draft`, which works without a `review`. Never fill in placeholder answers.

1. Read the generated `<slug>-guide.md` from top to bottom. Read it as a senior engineer who has run this system for years and is looking for mistakes.
2. Walk through each scenario with the state written down. At every step, compare the values with the step before. Check names, ids, times, versions and counts. Check badges and lists too: a value stays until a step changes it, so an old one is easy to miss.
3. Answer the nine questions in section 2. Look for a problem before you answer "clear".
4. Run the compiler with `--review` and judge each point. Most points are harmless. Your own reading in steps 1 to 3 finds the serious mistakes. Correct it, or give the reason in `review.absolutes`.
5. Open the source again for each number, error code, default and command that a reader might act on.
6. Correct the JSON, build again, and read the changed parts once more. A correction often breaks a sentence somewhere else.

If you can start a second agent, let it do steps 1 to 3 with only the manual and the sources. A reader who did not write the text finds more.

## 2. The nine questions

| `question` | Ask | Typical finding |
|---|---|---|
| `intro-still-true` | Is the simple explanation still correct after the advanced sections? | "Only the receiver has the key", but the issuer has it too |
| `lost-conditions` | Did simplifying drop a condition that matters? | "Stateless", but the server keeps a cache of recent requests |
| `contradictions` | Does any section contradict another? | A record is closed in one step and still open two steps later |
| `guarantee-assumptions` | Does every guarantee state what it depends on? | "Used once" is true only if all servers share one store |
| `exceptions` | Are exceptions kept apart from normal behaviour? | A vendor extension described as part of the protocol |
| `examples-prove-claims` | Do commands and examples show exactly what the text claims? | The text says two changes are atomic, the command makes one |
| `implementation-specific` | Is product behaviour presented as a universal rule? | One product's default written as a requirement |
| `safe-advice` | Could the advice cause an outage, data loss or exposure? | "Turn off the old cipher" without first checking who uses it |
| `specialist-challenge` | What would a specialist challenge? | "Rotating the key ends all access", but issued credentials live on |

Each answer is `clear`, `fixed` or `open`, with a note that says what you found. "Looks good" is not a note.

## 3. Simple without being wrong

Explain each central idea in three layers:

1. **Simple** (`mentalModel`): the picture a newcomer keeps.
2. **Precise** (`precise`): the same idea with the real parts and conditions.
3. **Limits** (`limits`): where the picture stops being accurate.

A simple sentence may leave things out. It may not say something the precise layer has to take back.

Words such as *always, never, only, immediately, guarantee, stateless* and *zero* claim that no exception exists. For each one, find the exception. If there is one, name it or choose a weaker word. If there is none, keep the word and note why.

Order the document so that a reader can stop early and still be right: the idea, the simplified architecture, the normal flow, then internals, failures and operations.

## 4. Facts, lifecycles and the running example

**Facts (`facts`).** Write the register before the prose. The rest of the document may not contradict it. Give each entry its kind: `requirement`, `guarantee` (with `holdsWhen`), `non-guarantee`, `assumption` or `implementation`. Cite a source where you have one.

**Lifecycles (`lifecycles`).** List everything with its own lifetime: credentials, sessions, locks, leases, log entries, caches, keys. For each, say who creates it, where it is stored, when it ends, what ends it early, and **what survives that**. The last column prevents the most common mistake: believing that ending one thing ends all the others.

**Running example.** Use one set of names, ids and times in the whole document. Each scenario says what is true when it begins (`startsWith`, `startStates`). If a scenario is a separate history, say so. Write ids in full everywhere.

**Troubleshooting (`troubleshooting`).** Start from what a person sees. Say what already works, what is still uncertain, where to look, which evidence settles it, and the safest next action.

**Checkpoints (`checkpoints`).** Ask what would happen in a situation the text did not describe. Do not ask for definitions.

## 5. What is checked by whom

| Checked by the compiler | Judged by you | Needs a specialist |
|---|---|---|
| Structure, types, ids, references | Whether a claim is true | Whether the design fits a real environment |
| A lost message is not accepted or rejected | Whether the outcome is described fairly | Behaviour of a certain product version |
| State a step needs is the state the earlier steps left | Whether the state itself is realistic | Load, timing and scale effects |
| A path takes the exit that the tracked state gives (gates with `reads`) | Whether the gates are in the real order | Security review of an actual deployment |
| Vote counts and thresholds add up | Whether the threshold is the right one | |
| Guarantees have a condition, the nine answers exist | Whether condition and answers are right | Anything in `openPoints` |
| Absolute words and shortened ids are listed | Whether each one is justified | |

Tell the reader which is which. The page prints this record under "How this document was checked".
