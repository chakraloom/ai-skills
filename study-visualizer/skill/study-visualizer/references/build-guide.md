# Build guide

The contract between the author (you) and the compiler. You write meaning. The compiler and page decide position, color and layout.

1. Page and visual system
2. Signature shapes, connectors and badges
3. JSON schema
4. Rules for each diagram
5. Markdown manual
6. Themes and typography
7. Building without Python
8. Testing a change to this skill

---

## 1. Page and visual system

The output is a **document**, not a dashboard. It reads top to bottom, with a contents list on the left and one column of text and figures.

| Element | Rule |
|---|---|
| Top bar | Title on the left. Diagram key, typography, theme and Light/Dark always at the **top right**, as icons with a tooltip. |
| Section order | Understand it (idea, architecture), See it work (workflow, decisions), Look inside (facts, lifetimes, deep dives), When it goes wrong (traps, failures, finding the cause), Run it (alternatives, production checks), Check and look up (questions, terms, sources, review) |
| Type | Sizes, weights and fonts come from a typography preset. Default: IBM Plex Sans for headings, Inter for text and diagrams, JetBrains Mono for code, embedded in the page. |
| Architecture | Opens as a simplified overview. "Every part" shows sub-modules. |
| Icons | One outline set (`ICONS` in the page). A button without words has an `aria-label` and a tooltip. Words stay where an icon alone would be unclear. |
| Look | Drafting sheet: thin ink lines, a light grid behind figures only, custom silhouettes. No decorative cards, gradients or glow. |
| Color | Has meaning: accent = active or selected, green = pass, amber = caution, red = stopped or attack, violet = encrypted. |
| Offline | No external scripts, styles, fonts or images. Source links are the only outside URLs. |

## 2. Signature shapes, connectors and badges

These are fixed. They appear in every document, in the page key and in the Markdown key table.

### Shapes

| `shape` | Silhouette | Use for |
|---|---|---|
| `principal` | Angled shoulders with a shield tab below | User, client, browser, initiator, attacker |
| `authority` | Double-walled octagon | KDC, IdP, CA, elected leader, control plane |
| `service` | UML component: module with two connector lugs on the left | Application, worker, engine, internal module |
| `datastore` | Banded drum | Database, cache, log, key store, queue |
| `gateway` | Chevron airlock | Proxy, firewall, ingress, verifier, filter |
| `decision` | Diamond with exit marks | A check with a yes and a no |
| `envelope` | Sheet with a folded corner | Ticket, token, assertion, message |
| `terminal` | Pill when granted, hexagonal badge when stopped | Final outcome (flow diagram only) |

Actors (`nodes`) may use any shape except `decision` and `terminal`. Blocks may use any except `terminal`.

Text never clips: the page measures the text and grows the silhouette around it. Keep names short anyway, two to four words.

### Connectors (`connections[].kind`)

| `kind` | Line | Use for |
|---|---|---|
| `rpc` | Solid, filled arrow | Request on the wire, caller waits |
| `async` | Dashed, open arrow | Browser redirect, event, out-of-band delivery |
| `envelope` | Double tube | Sealed data the carrier cannot read |
| `local` | Dotted, round end | Memory, key derivation, disk on the same machine |
| `attack` | Dash-dot red, barred arrow | Path an adversary takes |

### Badges

Every zone and layer has exactly one of these. Trust (`trustLevel`): `untrusted`, `dmz`, `high`, `critical`. Other boundaries (`boundary`): `network` (messages can be lost), `failure` (fails together), `process` (memory is lost), `storage` (survives a crash), `transaction`, `runtime` (sandbox), `ownership` (another team). Choose the one that explains the topic. A consensus protocol is about failure domains, not trust.

Protection: `encrypted`, `signed`, `cleartext`, `internal`.

## 3. JSON schema

Every key below is required unless marked optional. Text fields accept `` `code` `` and `**bold**` and nothing else.

```json
{
  "schemaVersion": "0.3.0",
  "meta": {
    "slug": "kebab-case", "title": "Short title", "subtitle": "One plain sentence saying what the reader will understand",
    "archetype": "Subject area, e.g. Authentication and wire protocols",
    "tags": ["RFC 4120"], "estimatedStudyMinutes": 25,
    "theme": "optional theme id"
  },
  "firstPrinciples": {
    "fundamentalProblem": "The constraint that makes the obvious solution fail",
    "mentalModel": "2 to 4 sentences the reader will remember",
    "precise": "The same idea with the real parts and conditions", "limits": ["Where the simple picture stops being accurate"],
    "invariants": ["3 to 5"], "nonGoals": ["2 to 4"]
  },
  "keyNumbers": [ { "label": "Clock skew", "value": "300 s", "note": "Why it matters", "basis": "optional: required | implementation | default | example" } ],

  "zones": [ { "id": "z1", "label": "Browser", "sublabel": "optional", "trustLevel": "untrusted   (or \"boundary\": \"failure\")", "col": 1 } ],
  "nodes": [ { "id": "client", "label": "Client", "role": "What it is here", "shape": "principal", "zone": "z1", "row": 1, "persistent": ["names of vars that survive a restart"] } ],

  "blockDiagram": {
    "summary": "What to notice in the structure",
    "layers": [ { "id": "l1", "label": "Workstation", "sublabel": "optional", "trustLevel": "untrusted" } ],
    "blocks": [ {
      "id": "cache", "label": "Ticket cache", "role": "optional short line", "shape": "datastore", "layer": "l1",
      "parent": "optional id of the containing block, one level only",
      "detail": "What it does, 1 to 3 sentences",
      "ownedState": ["State it owns"], "secrets": ["Keys it holds"],
      "interfaces": ["Port, function or endpoint"], "blastRadius": "What breaks or is exposed if it fails or is taken over"
    } ],
    "connections": [ { "id": "c1", "from": "cache", "to": "verifier", "kind": "envelope", "protection": "encrypted", "label": "<= 24 characters" } ]
  },

  "flowDiagram": {
    "summary": "What the flow decides",
    "phases": [ { "id": "p1", "label": "1. Log in" } ],
    "nodes": [ {
      "id": "g_skew", "phase": "p1", "shape": "decision", "label": "Clock within 300 s?", "sub": "optional short line",
      "detail": "Why this check exists", "check": "abs(now - ctime) <= 300", "stepRefs": ["happy-path/S6"],
      "reads": { "node": "server", "key": "clock", "yes": ["in sync"] },
      "outcome": "terminals only: grant | reject | skip | retry | bypass"
    } ],
    "edges": [ { "id": "e1", "from": "g_skew", "to": "err_skew", "branch": "next | yes | no | retry | bypass", "result": "yes/no edges only: pass | fail", "label": "optional, <= 24" } ],
    "highlightPaths": [ { "id": "ok", "label": "Happy path", "kind": "any scenario kind", "summary": "What this path teaches", "edges": ["e0", "e1"], "atStep": "happy-path/S6" } ]
  },

  "scenarios": [ {
    "id": "happy-path", "label": "1. Happy path: ...", "kind": "happy | alternative | recovery | failover | race | timeout | degradation | failure | attack",
    "result": "goal-reached | stopped-safely | harm-done", "summary": "1 to 2 sentences",
    "startsWith": "What is true before step 1", "startStates": { "server": { "badge": "Idle", "vars": { "clock": "in sync" } } },
    "groups": [ { "id": "votes", "label": "replies travel back", "join": { "node": "server", "label": "Votes", "need": 2, "of": 3, "start": 1, "result": "reached | missed" } } ],
    "steps": [ {
      "id": "S1", "title": "Action", "from": "client", "to": "server", "protocol": "TCP 88, ASN.1", "boundaryCrossed": "LAN to KDC",
      "packetLabel": "<= 24 characters", "group": "optional group id", "wait": "optional, e.g. election timeout",
      "outcome": { "delivery": "delivered | delayed | lost | intercepted | local", "check": "accepted | rejected | waiting | none", "impact": "expected | degraded | harmful" },
      "invariantHolds": true, "expects": { "server": { "clock": "in sync" } },
      "outcomeLabel": "optional tag shown instead of REJECTED, e.g. ATTACKER IN",
      "narrative": "What happens and why", "invariantCheck": "What this step guarantees", "whatCouldGoWrong": "If the check is weak or missing",
      "cliVerify": "Command that shows this step", "cliKind": "live | lab | study-data | pseudocode",
      "refs": [ { "source": "rfc4120", "section": "section 3.2.3" } ],
      "nodeStates": { "client": { "badge": "Has ticket", "vars": { "key": "value" } } },
      "payload": { "format": "KRB_AS_REQ", "summary": "One line", "fields": [ { "name": "field", "value": "realistic value", "protection": "cleartext | encrypted | signed | internal", "keyOrAuthority": "Key that protects it", "note": "Why it is there" } ] }
    } ]
  } ],

  "deepDives": [ { "id": "key-hierarchy", "title": "How the keys relate", "summary": "Why read this section", "body": [
    { "type": "text", "text": "Paragraph" }, { "type": "list", "items": ["..."] }, { "type": "steps", "items": ["..."] },
    { "type": "table", "columns": ["A", "B"], "rows": [["1", "2"]] },
    { "type": "code", "lang": "ini", "caption": "optional", "text": "..." }, { "type": "note", "text": "Caution" }
  ] } ],

  "nuances": [ { "title": "", "trap": "", "reality": "", "implication": "" } ],
  "failureModes": [ { "vector": "", "violatedInvariant": "", "detection": "", "mitigation": "" } ],
  "tradeoffs": { "columns": ["Question", "This", "Alternative"], "rows": [["When to choose it", "", ""]] },
  "readinessChecklist": [ { "category": "Security | Reliability | Operations | Observability", "item": "", "why": "" } ],
  "glossary": [ { "term": "", "meaning": "" } ],
  "facts": [ { "id": "f1", "kind": "requirement | guarantee | non-guarantee | assumption | implementation", "statement": "", "holdsWhen": "required for a guarantee", "refs": [] } ],
  "lifecycles": [ { "object": "", "createdBy": "", "storedIn": "", "usedBy": "", "validUntil": "", "invalidatedBy": "", "survives": "What is still valid after that" } ],
  "troubleshooting": [ { "symptom": "", "proven": "", "uncertain": "", "inspect": "", "evidence": "", "safeAction": "" } ],
  "checkpoints": [ { "question": "What would happen if ...", "answer": "" } ],
  "review": { "checks": [ { "question": "one of the nine keys", "result": "clear | fixed | open", "note": "" } ], "absolutes": [ { "path": "$.json.path", "why": "" } ], "openPoints": [""] },
  "depthExceptions": [ { "gate": "sources", "reason": "At least 30 characters" } ],
  "sources": [ { "id": "rfc4120", "checked": true, "title": "RFC 4120", "url": "https://...", "covers": "What it is good for" } ]
}
```

### Minimums the compiler enforces

Blocks 6, connections 6 with 3 kinds, one block with sub-modules. Decision gates 3. Happy scenario 6 steps, others 3. Key numbers 5, deep dives 4, nuances 4, failure modes 4, production checks 6, glossary 8, sources 3.

Schema 0.3 also needs facts 6, lifecycles 3, troubleshooting 3, checkpoints 3 and the nine review answers.

These are floors, not targets. If a topic truly needs less, add a `depthExceptions` entry with the gate named in the message and a real reason. An honest exception is better than filler.

`refs` may stand on steps, blocks, gates, deep dives, facts, nuances and key numbers. `checked` on a source means you opened it and it says what you claim.

Schema 0.2 files still build. Their single `status` word is translated: `ok` is delivered and accepted, `warn` is delivered with a degraded result, `error` is delivered and rejected, `intercepted` never arrived. Write new files in 0.3.

## 4. Rules for each diagram

**Block diagram**
- Layers stack top to bottom in the order you list them. Put the layer that talks to both others in the middle, so wires stay short.
- Blocks in a layer sit left to right in list order. Put blocks that talk to each other side by side.
- Use `parent` to show internals of the two or three blocks that matter. The parent is drawn as a large silhouette around its children.
- Connect sub-modules, not containers, when you know which module is involved.
- 12 to 18 connections is the readable range.
- Wires that end inside a container have little room. Keep those labels under 12 characters.
- Say something with absence too. If two blocks never talk, mention it in `summary`.

**Animated workflow**
- Zones are columns in `col` order. Actors stack by `row`.
- A step with the same `from` and `to` is work inside one actor. Use it for crypto, validation and disk writes.
- `outcome` has three separate facts. A `lost` or `intercepted` message stops halfway and has `check: none`. A `rejected` one arrives and is refused. `impact` says whether the result was good for the system.
- `waiting` means it arrived and is blocked, for example on a lock. Show the end of the wait in a later step.
- A refusal is often right. A server that refuses a second vote is `delivered`, `rejected`, `expected`.
- A successful attack is `delivered`, `accepted`, `harmful` with `invariantHolds: false`. Set `outcomeLabel` if the reader needs a clearer tag, such as ATTACKER IN.
- Keep `vars` to three or four short values per actor. They persist until changed. List the ones on disk in `persistent`.

**Things that happen at the same time**
- Give steps the same `group` when none waits for another: a request to every peer, replies crossing on the network, two servers timing out together. They must stand next to each other. They play together and get a parallel frame in the sequence view and in Mermaid.
- Two steps in one group may not write the same variable.
- Add `join` when someone counts replies. `start` is what the counter has before (a candidate's own vote). The compiler counts the accepted deliveries and rejects a wrong `result`.
- Use `wait` for a timeout, and `delivery: delayed` for a message that arrives late.

**State that proves the story**
- `startStates` sets the scene. `expects` says which values a step relies on. The compiler replays the steps and rejects a value that cannot be there.
- `reads` connects a gate to a tracked value, and `atStep` names the step at which a path runs. Gates see the state **before** that step. The compiler then checks that the path takes the exit this value gives. If a path spans a wait, its gates need values from two moments, so leave `reads` off the gate whose value changes. `reads` compares exact text and cannot do arithmetic. This catches a replay that passes a check which its first use has already closed.

**Decision flow**
- `phases` become columns, left to right, at most four. Three columns of 4 to 9 nodes is comfortable.
- Within a phase the main line runs down and rejected outcomes sit beside the gate that caused them.
- List gates in the order the system really checks them.
- A gate can pass on "no" ("Seen before?" → No → continue). Set `result` to `pass` or `fail`; color follows `result`.
- Use `bypass` for an edge that skips a check, and end attack paths on a terminal with outcome `bypass`.
- Use a terminal with outcome `skip` when stopping is a normal result, such as a row that is not visible. `reject` is for a refusal, and its path must point at a step whose check is `rejected`.
- If the topic has several procedures, show the one that explains it best. Put another one in its own phase with its own entry, or in a deep dive.
- Use `retry` for edges that go back. They are the only edges allowed to leave a terminal.
- Link gates to the animation with `stepRefs`.

## 5. Markdown manual

Generated from the same JSON, with the same section order and step ids. It contains three kinds of Mermaid diagram (block, one sequence per scenario, decision flow), the full key as a table, and everything the page shows on click.

| Shape | Mermaid | Shape | Mermaid |
|---|---|---|---|
| principal | `[/"text"\]` | gateway | `[/"text"/]` |
| authority | `{{"text"}}` | decision | `{"text"}` |
| service | `[["text"]]` | envelope | `>"text"]` |
| datastore | `[("text")]` | terminal | `(["text"])` |

The compiler prefixes ids (`b_`, `f_`, `n_`), quotes labels and escapes `#`, `<`, `>`, `|` and `;`. Write normal text.

## 6. Themes and typography

Color and type are independent. The reader can combine any theme with any typography, and both choices are remembered.

### Color themes

A theme is one JSON file in `references/themes/`. Adding a file adds the theme to the picker at the top right of every page built afterwards. No code changes.

1. Copy `drafting.json`, then change `id`, `label` and `order` (the lowest opens first).
2. Set every token for `light` and `dark` as `#rrggbb`.
3. Build. The compiler rejects missing tokens and low contrast. Reading text needs WCAG AAA (7:1), accents and badges need AA (4.5:1).

A theme changes color. It does not change shapes, connector patterns or layout: those are the identity of this skill. Never write a literal color in `workbench-shell.html`.

To open a document in a certain theme, set `meta.theme` or pass `--theme <id>`. The reader's own choice is remembered.

### Typography presets

A preset is one JSON file in `references/typography/`. Two are included: `engineering` (default) and `system`.

1. Copy `system.json`, then change `id`, `label`, `description` and `order`.
2. Set four font stacks in `fonts`: `display`, `body`, `ui`, `mono`. End each with system fonts and a generic family, because a strict viewer can block embedded fonts.
3. Set every size and weight in `tokens`. The page uses only these tokens (`--type-body`, `--type-diagram` and so on).
4. To embed fonts, put WOFF2 files in `references/fonts/<family>/` with the licence as `OFL.txt`, and list them in `faces`. Each font adds a third to its size, because it is stored as text.

The page waits for the fonts, then measures text and routes wires. Switching fonts measures again and keeps the reading position, step and view.

IBM Plex reserves its name, so it is embedded complete: do not subset it. Inter and JetBrains Mono are reduced to Latin, punctuation, arrows and technical symbols. Other scripts use the system font.

`--system-fonts` builds a page without embedded fonts, and offers only presets that need none.

## 7. Building without Python

The page needs computed state and embedded fonts, so do not build the HTML by hand. Write the JSON, then write `<slug>-guide.md` by hand in the section order above. Tell the user that nothing was validated, and give them the build command to run later.

## 8. Testing a change to this skill

Build a document that you know well before and after the change, and compare the pages in light and dark, at a wide and a narrow width, and in both typography presets. In a page, `scripts/audit_page.js` returns a list of layout defects.
