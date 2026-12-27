# Install Prompt Translator (Windows)

Nothing else is needed: the program is included. Put this folder somewhere permanent, open PowerShell in it, and run the commands for the agents you use.

## Claude Code

```powershell
claude plugin marketplace add .\
```

```powershell
claude plugin install prompt-translator@prompt-translator
```

## OpenAI Codex

```powershell
codex plugin marketplace add .\
```

```powershell
codex plugin add prompt-translator@prompt-translator
```

Then start Codex and approve the hooks with `/hooks`. They do not run until you do.

## Antigravity

```powershell
agy plugin install .\antigravity
```

## Check it works

Start a new session and send `fix bug` as the first message, in a folder with no uncommitted changes. You should be asked for more detail.

Start a prompt with `*` to skip it once. Set the environment variable `PROMPT_TRANSLATOR` to `off` to turn it off.
