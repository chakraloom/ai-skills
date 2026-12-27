> [!NOTE]
> **I built this for myself and share it as open source. Use at your own risk.**
>
> **Work in progress.** This is a side project made for fun, and it may change a lot or be dropped. In our tests it helps with a few short, unclear requests. It does not make prompts or new apps better.
>
> There may well be a better tool out there. If this one is handy for you, enjoy it. It is shared under the [MIT License](../LICENSE) "as is", with no warranty or liability of any kind.

# Prompt Translator

A small add-on for Claude Code, Antigravity and OpenAI Codex that stops the agent from guessing in two cases. Despite its name, it does not rewrite or improve prompts, and it does not make a new app look better. It never calls a model.

- **Nothing to go on:** if the first message is only "fix bug" and there are no uncommitted changes, it stops before any tokens are used and asks for detail.
- **Two possible places:** if the first message is "Add validation" in a repo with a frontend and a backend, the agent must ask which one before it edits.

Everything else gets nothing added, including requests for a new app.

Start a prompt with `*` to skip it once. Set `PROMPT_TRANSLATOR=off` to turn it off.

## Install

**Windows:** download `prompt-translator-<version>-windows-x64.zip` from the repo's [Releases](https://github.com/chakraloom/ai-skills/releases) page, unzip it, and follow the `INSTALL.md` inside. You don't need Rust or Python.

**Other systems:** not tested yet. You can build it yourself (see [Develop](#develop)) and use the folders in `packages/`.

It has been tested live in Claude Code and Antigravity, but not yet in a signed-in Codex session.

## See what it would do

Run this in your project folder, with the path to the program:

```powershell
packages/claude-code/bin/prompt-translator.exe preview claude "Add validation"
```

## Compare on and off

```powershell
python baseline/ab.py layer --runs 3
```

This gives Claude Code the same prompt with the plugin off and on, in fresh copies of a small project, and grades both with checks the agent never sees. It uses your Claude quota. The tests are `layer`, `search`, `clear`, `gallery`, `restaurant`, `tips` and `todo`.

The clear gain is on small, unclear changes to an existing project: about half the cost for "Add validation". Versions up to 0.1.2 also explained phrases such as "production ready" and reminded the agent to ask on any first request. Those were removed in 0.2.0, because they gave little or made new apps smaller.

## Develop

You need [Rust](https://rustup.rs) and Python 3.

```powershell
cargo test --release
```

```powershell
python scripts/build.py
```

`build.py` puts the program in each folder under `packages/`. To try it in Claude Code for one session:

```powershell
claude --plugin-dir packages/claude-code
```

The two checks are in `src/ambiguity.rs`. [ARCHITECTURE.md](ARCHITECTURE.md) explains the design.

To release, set the same version in `Cargo.toml` and the three `plugin.json` files, then push a tag such as `prompt-translator-v0.1.0`. GitHub tests, builds and publishes the zip.

## Contributing

Help is welcome. See [CONTRIBUTING.md](../CONTRIBUTING.md).
