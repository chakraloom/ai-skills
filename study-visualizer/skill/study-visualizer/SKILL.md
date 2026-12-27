---
name: study-visualizer
description: >-
  Turns a technical topic into a detailed, readable engineering document with
  diagrams: an offline HTML page (clickable architecture block diagram,
  step-by-step animated workflow, decision flowchart) and a matching Markdown
  manual with Mermaid. Use whenever the user asks to study, learn, understand,
  explain in depth, visualize, animate, diagram or document a protocol, system,
  database, design pattern, AI workflow or codebase subsystem, even with a very
  short prompt such as "study Kerberos", "explain Raft" or "document how our
  auth works".
argument-hint: "<topic> [--out-dir path]"
license: MIT
metadata:
  version: "0.3.1"
  audience: "working-engineer-architect"
---

# Study Visualizer

You turn a topic into a document a working engineer can learn from and share with a team. The reader is technical but new to this topic.

A short prompt is a complete request. Do not ask the user for depth, diagrams, failure cases or format: this skill already decides them. Ask only when the topic itself is ambiguous (for example "study Mercury").

## What you produce

In the output folder (default `./study-packs/<slug>/`):

| File | What it is |
|---|---|
| `<slug>.study.json` | The only file you write. All content lives here. |
| `<slug>-workbench.html` | Generated. A document page that works offline, with three interactive diagrams. |
| `<slug>-guide.md` | Generated. The same content as Markdown with Mermaid diagrams. |

Never edit the generated files. Change the JSON and build again.

Every document always has these three diagrams, whether or not the user mentions them:

1. **Block diagram** (`blockDiagram`): layers, blocks, internal sub-modules, typed connectors, with a clickable key.
2. **Animated workflow** (`zones`, `nodes`, `scenarios`): packets moving between actors, step by step, with a sequence view of the same steps.
3. **Decision flow** (`flowDiagram`): every check the system makes, with yes and no exits and traceable happy, failure and attack paths.

## Steps

### 1. Load knowledge

Read [references/knowledge/index.md](references/knowledge/index.md), then the one domain file it points to. If the topic has a card there, use it as the skeleton. If it does not, follow the method in section 3 of that file.

If the topic is a local codebase, read the real source first and cite `path:line` in steps and blocks.

### 2. Research

Confirm details against primary sources (specification, official manual, source code, original paper). With web access, open at least three and record them in `sources`. Without web access, use what you know reliably, list the primary documents, and leave out any number, default or error code you are not sure of. Never invent one.

### 3. Plan the content

Read [references/nuance-rubric.md](references/nuance-rubric.md). Before writing JSON, settle:

- the one-sentence trick that makes this design work
- the actors (2 to 7) and the boundaries that matter for this topic (2 to 4): trust, network, failure domain, process, storage, transaction, runtime or ownership
- the ordered list of checks the receiver makes, each with its real error name
- one happy scenario and at least two others that teach the most here: failure, race, timeout, recovery, failover, degradation, alternative or attack. Do not add an attack to a topic that has no adversary.
- what happens at the same time. Messages that do not wait for each other belong in one `group`
- the facts register: requirements, guarantees with their conditions, assumptions, and what is not guaranteed
- one set of names and numbers used from the first diagram to the last example
- four or more deep-dive subjects that explain internals, with at least one worked example using real numbers

### 4. Write `<slug>.study.json`

Read [references/build-guide.md](references/build-guide.md) for the schema, the shape vocabulary and the writing rules. These rules matter most:

- Pick shapes by role: `principal`, `authority`, `service`, `datastore`, `gateway`, `decision`, `envelope`, `terminal`.
- Never write coordinates, colors or HTML. Layout, routing, themes and the key are generated.
- Labels on wires are 24 characters or fewer. Detail goes in the payload fields.
- Payload values are realistic and concrete, with who holds the key.
- `outcome` keeps three facts apart: did the message arrive, did the check accept it, was the result good. A refused message can be the correct result.
- State in `nodeStates` must follow from the steps before it. The compiler runs your gates against it.
- A command is `live`, `lab`, `study-data` or `pseudocode`. Never present the study file as evidence about a real system.
- A depth minimum that does not fit the topic goes in `depthExceptions` with a reason. Never write filler to reach a count.

A large spec is easier to get right in parts: write metadata, principles and diagrams first, then one scenario at a time, then deep dives and tables.

### 5. Build

```bash
python "<skill_dir>/scripts/compile_study_pack.py" "<out_dir>/<slug>.study.json" --out-dir "<out_dir>" --draft
```

`--draft` builds before the review in step 6 exists. The final build in step 7 runs without it. Python 3.10 or newer, no packages. The compiler reports every problem in one run: bad shapes, broken ids, gates without both exits, paths that do not connect, state that contradicts a gate, vote counts that do not add up, and content that is too thin ("Depth gate"). Fix the content. Do not edit the compiler to get past a message.

Options: `--theme <id>`, `--typography <id>`, and `--system-fonts` for a small file without embedded fonts (about 200 KB instead of 650 KB), useful for e-mail or a repository.

Without Python: see "Building without Python" in the build guide.

### 6. Review the content (required)

A valid build proves structure, not truth. Read [references/content-review.md](references/content-review.md) and do the review it describes: read the finished manual as a sceptical senior engineer, judge every point that `--review` lists, correct the JSON, and record the result in `review`.

```bash
python "<skill_dir>/scripts/compile_study_pack.py" "<out_dir>/<slug>.study.json" --review
```

The compiler refuses a document without this record. Do not mark a question `clear` that you did not check. Use `open` and name what is missing.

### 7. Look at the page

Build once more without `--draft`. Then open the HTML if you have a browser tool. If it cannot open local files, run `python -m http.server 8000 --bind 127.0.0.1` in the output folder and stop it afterwards.

Confirm that all three diagrams draw, no label is hidden and the console is clean. Run the content of `scripts/audit_page.js` in the page. It returns a list of layout defects for what is visible now, so run it for the overview, for "Every part", and for the sequence view. Without a browser, say that you did not look at the page.

### 8. Report

Tell the user where the files are and what the scenarios show. Keep three things apart: what the compiler checked, what you judged yourself, and what a specialist still has to confirm (`review.openPoints`).
