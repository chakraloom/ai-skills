![chakraloom, tinkerer](chakraloom-banner.png)

> [!NOTE]
> **I built these skills for myself and share them as open source. Use at your own risk.**
>
> They are side projects made for fun, and they may change or stop at any time. Everything here is under the MIT License (see the `LICENSE` file) "as is", with no warranty or liability of any kind. Read a skill's own page and try it somewhere safe first.

# ai-skills

Skills and add-ons for AI coding agents. Each folder here is one skill. They don't depend on each other, so take one, some or all.

| Skill | In short | Works with |
|---|---|---|
| [prompt-translator](prompt-translator/) | **Work in progress.** Stops the agent from guessing on two kinds of unclear request | Claude Code, Antigravity, OpenAI Codex |
| [agent-collab](agent-collab/) | Lets several coding agents share tasks and messages over an encrypted Redis board | Claude Code, Antigravity, OpenAI Codex, Cursor, Windsurf, Copilot, ChatGPT |
| [study-visualizer](study-visualizer/) | **Work in progress.** Turns a short prompt such as "study Raft" into a detailed technical document with animated diagrams | Claude Code, Antigravity, OpenAI Codex |

## prompt-translator

If your first message is only "fix bug", it asks for detail before any tokens are used. If it is "Add validation" in a project with a frontend and a backend, the agent must ask which one before editing. Everything else gets nothing added. It does not rewrite or improve prompts.

- **Type:** hooks plus a small program, about 10 ms per prompt, no model calls
- **Status:** work in progress (0.2.0). Earlier versions were tested on Windows with Claude Code and Antigravity; not yet with a signed-in Codex
- **Install:** [prompt-translator/README.md](prompt-translator/README.md#install)

## agent-collab

Lets coding agents from different vendors work together: assign tasks, share API contracts, reserve files and hand work over. Messages are signed and encrypted before they reach Redis.

- **Type:** a skill (`SKILL.md`) plus a Python command-line tool. Needs Python 3.11 or later, and Redis 7 (a Docker setup is included)
- **Status:** 1.2.0, a side project built for fun; use at your own risk
- **Install:** [agent-collab/README.md](agent-collab/README.md)

## study-visualizer

Researches a topic and builds one offline HTML page and a matching Markdown file: a clickable architecture diagram, an animated workflow, a decision flow, failure cases, troubleshooting and sources. The text is written by an AI agent, so check what you depend on.

- **Type:** a skill (`SKILL.md`) plus a Python script. Needs Python 3.10 or later, no packages
- **Status:** work in progress (0.3.0). Tested on Windows with a Claude agent and Microsoft Edge; not yet in Codex or Antigravity
- **Install:** [study-visualizer/README.md](study-visualizer/README.md#install)

## Contributing

Bug reports, ideas, fixes and new skills are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains how to report a problem, run the tests and add a skill.
