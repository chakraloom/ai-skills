> [!NOTE]
> **I built this for myself and share it as open source. Use at your own risk.**
>
> **Work in progress.** This is a side project made for fun, and it may change a lot or be dropped. The documents are written by an AI agent and can contain mistakes, so check anything you depend on in the original sources.
>
> There may well be a better tool out there. If this one is handy for you, enjoy it. It is shared under the [MIT License](../LICENSE) "as is", with no warranty or liability of any kind.

# Study Visualizer

A skill for Claude Code, Antigravity and OpenAI Codex. Type "study Raft", and the agent researches the topic and builds a detailed engineering document with diagrams you can click and play.

You get three files in `study-packs/<topic>/`:

| File | What it is |
|---|---|
| `<topic>-workbench.html` | The document as one page. It works offline: double-click it, or send it to someone. |
| `<topic>-guide.md` | The same content as Markdown with Mermaid diagrams, for a repo or wiki. |
| `<topic>.study.json` | The content itself. The other two files are built from it. |

Every document has:

- an architecture diagram: click a part to see what it owns and what breaks if it fails
- an animated workflow, with a sequence view of the same steps
- a decision flow with every check and where it leads
- the normal case and at least two others, such as a failure, a race or an attack
- common mistakes, troubleshooting, alternatives, terms and sources

## Install

You need Python 3.10 or later. There is nothing else to install.

Copy the folder `skill/study-visualizer` into your agent's skills folder, so that `SKILL.md` ends up at `<skills folder>/study-visualizer/SKILL.md`:

| Agent | For all projects | For one project |
|---|---|---|
| Claude Code | `~/.claude/skills/` | `.claude/skills/` |
| OpenAI Codex | `~/.codex/skills/` | `.agents/skills/` |
| Antigravity | `~/.gemini/config/skills/` | `.agents/skills/` |

For Claude Code on Windows, run this in the `study-visualizer` folder of this repo:

```powershell
Copy-Item -Recurse skill\study-visualizer "$HOME\.claude\skills\study-visualizer"
```

Then start a new session.

## Use

A short request is enough. Type one of these in your agent's chat:

| To learn about | Try |
|---|---|
| Distributed systems | `study Raft` |
| Databases | `study PostgreSQL MVCC` |
| Login and security | `explain SAML login in depth` |
| Networking | `study the TLS 1.3 handshake` |
| Architecture patterns | `explain the saga pattern with failure cases` |
| AI systems | `study how an AI agent uses tools` |
| Your own code (run it in that project) | `document how our payment module works` |

In Claude Code you can also call the skill by name and choose the folder:

```text
/study-visualizer Kafka consumer groups --out-dir docs/kafka
```

After the document is built, keep going in the same chat:

- `add a scenario where the leader crashes after replicating to one node`
- `explain step S4 in more detail`
- `add how our team configures this, from docs/setup.md`

Expect one topic to take several minutes and a lot of tokens, because the agent reads sources, writes the content and then reviews it. One test run took about 12 minutes and 260,000 tokens.

In the page, the controls are at the top right: diagram key, fonts, light and dark. While the workflow is on screen, Space plays, the arrow keys step, and L switches the view.

### Build commands

The agent runs these for you. Use them yourself if you edit the JSON file by hand. Run them in this folder, with the path to your own file:

```powershell
# Build the page and the Markdown file again
python skill/study-visualizer/scripts/compile_study_pack.py study-packs/raft/raft.study.json

# Only check the file, write nothing
python skill/study-visualizer/scripts/compile_study_pack.py study-packs/raft/raft.study.json --validate-only

# List the statements that a person should check
python skill/study-visualizer/scripts/compile_study_pack.py study-packs/raft/raft.study.json --review

# Smaller page without embedded fonts: about 180 to 280 KB instead of 650 to 750 KB
python skill/study-visualizer/scripts/compile_study_pack.py study-packs/raft/raft.study.json --system-fonts
```

## What is checked, and what is not

The build checks the structure: references, the order of checks, state from step to step, and vote counts. It cannot tell whether a statement is true. The agent has to review its own text, and the result is printed at the end of each document, with the points that are still open.

Tested on Windows with Microsoft Edge, on four topics: Raft, Kerberos, SAML and PostgreSQL MVCC. Not tested:

- Firefox, Safari and screen readers
- the skill installed in an agent's skills folder. In the test runs a Claude agent was pointed at the folder
- Codex and Antigravity
- the commands in those four documents, against real systems

## Fonts

IBM Plex Sans, Inter and JetBrains Mono are included under the SIL Open Font License 1.1. The license texts are next to the fonts in `references/fonts/` and inside every page that uses them.

## Contributing

Help is welcome. See [CONTRIBUTING.md](../CONTRIBUTING.md).
