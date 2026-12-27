# Architecture

One Rust program does all the work. Each agent's plugin is a manifest, a hooks file and a copy of that program.

| Path | Role |
|---|---|
| `src/ambiguity.rs` | Decides when to stop or ask |
| `src/repo.rs` | Finds UI and API folders and uncommitted work |
| `src/lock.rs` | Per-session files in the temp folder |
| `src/hooks.rs` | Reads each agent's event and writes the reply it expects |
| `packages/` | The three plugins |
| `baseline/` | On/off comparison |

## Rules it keeps

- **The prompt is read only.** The question sits beside it.
- **Almost always silent.** Only the two cases below get anything. Repo folders are read only when the prompt could be the second case.
- **It fails open.** Bad input or a crash prints nothing and exits 0. Antigravity gets `{}`, because it expects JSON.
- **Prompts are not stored.** The temp folder holds the open question and a hash of the last Antigravity message.

## Stopping and asking

These checks run only on the first message, because a hook cannot see what was said earlier.

| Case | Condition | Result |
|---|---|---|
| Stop | Only "fix bug" or similar; no attachment; no uncommitted changes | The model is not called |
| Ask | Add/create request about a shared feature; the repo has a UI and an API folder; the prompt names neither, nor a file | Edits are held until the agent asks |

The hold ends when the agent uses its question tool, when the user sends another message, or after 30 minutes. If the agent has no question tool, as in `claude -p` or Codex's default mode, it asks in its reply and stops. Simple look-only commands (`ls`, `cat`, `git diff`) still run during a hold. The hold is a reminder for the agent, not a security control.

## What each agent needs

| | Claude Code | Codex | Antigravity |
|---|---|---|---|
| Prompt event | `UserPromptSubmit` | `UserPromptSubmit` | `PreInvocation`, when `invocationNum` is 0 |
| Stop | `decision: block` | `decision: block` | `errorMessage` + `terminationBehavior: terminate` |
| Hold an edit | `permissionDecision: deny` | `permissionDecision: deny` | `decision: deny` |
| Question tool | `AskUserQuestion` | `request_user_input` | `ask_question` |
| First message | No assistant reply in the transcript | Same | No earlier message recorded |
| How the hook starts | Directly, no shell | `cmd` or PowerShell, so the Windows command starts with `cmd /d /c` | `cmd`, in the plugin folder |

Codex runs the tool anyway if a reply has fields it does not support (`suppressOutput`, `continue`), so replies never include them.

## Changes from the original design

The first design used Python. Starting Python took 53 ms on the test PC, over the 15 ms budget by itself; the Rust program takes about 10 ms in total. Also changed: the two checks run on the first message only, git runs only when a prompt is about to be stopped, and the hold covers PowerShell and notebooks but not look-only commands.
