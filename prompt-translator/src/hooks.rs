//! Reads one hook event as JSON and returns the reply each agent expects.
//! `None` means "say nothing". Any missing or odd input also means nothing:
//! a broken hook must never stop the user's work.

use crate::lock::{prompt_hash, Store};
use crate::{ask_note, check, Outcome};
use regex_lite::Regex;
use serde_json::{json, Value};
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Agent {
    Claude,
    Codex,
    Antigravity,
}

impl Agent {
    pub fn question_tool(self) -> &'static str {
        match self {
            Agent::Claude => "AskUserQuestion",
            Agent::Codex => "request_user_input",
            Agent::Antigravity => "ask_question",
        }
    }
}

const MAX_TRANSCRIPT_BYTES: u64 = 1024 * 1024;

fn text<'a>(input: &'a Value, keys: &[&str]) -> &'a str {
    keys.iter()
        .find_map(|k| input[*k].as_str())
        .unwrap_or_default()
}

fn session(agent: Agent, input: &Value) -> Option<String> {
    let id = text(input, &["session_id", "conversationId"]);
    (!id.is_empty()).then(|| format!("{agent:?}-{id}"))
}

fn cwd(input: &Value) -> PathBuf {
    match text(input, &["cwd"]) {
        "" => PathBuf::from(input["workspacePaths"][0].as_str().unwrap_or(".")),
        dir => PathBuf::from(dir),
    }
}

/// Whether the transcript has no assistant reply yet. Unreadable means unknown,
/// so it counts as a later message and the ambiguity checks stay off.
fn is_first_message(transcript: &str) -> bool {
    if transcript.is_empty() {
        return false;
    }
    let path = Path::new(transcript);
    if !path.exists() {
        return true; // Not created until the first message is sent.
    }
    let Ok(file) = File::open(path) else {
        return false;
    };
    let mut bytes = Vec::new();
    let read = file.take(MAX_TRANSCRIPT_BYTES + 1).read_to_end(&mut bytes);
    if read.is_err() || bytes.len() as u64 > MAX_TRANSCRIPT_BYTES {
        return false;
    }
    // Quotes inside message text are escaped, so typed text cannot match.
    let content = String::from_utf8_lossy(&bytes);
    !Regex::new(r#""(?:type|role)"\s*:\s*"assistant""#).is_ok_and(|r| r.is_match(&content))
}

pub fn on_prompt(agent: Agent, input: &Value, store: &Store) -> Option<Value> {
    let prompt = text(input, &["prompt", "user_prompt", "lastUserInput"]);
    if prompt.is_empty() || prompt.trim_start().starts_with("<task-notification") {
        return None;
    }
    let session = session(agent, input);
    let id = session.as_deref();

    let first_turn = if agent == Agent::Antigravity {
        // This hook fires before every model call, and again when background
        // work wakes the agent, so handle each message once.
        if input["invocationNum"].as_u64() != Some(0) {
            return None;
        }
        let last = id.and_then(|s| store.last_prompt(s));
        if last.as_deref() == Some(prompt_hash(prompt).as_str()) {
            return None;
        }
        if let Some(s) = id {
            let _ = store.remember_prompt(s, prompt);
        }
        id.is_some() && last.is_none()
    } else {
        is_first_message(text(input, &["transcript_path"]))
    };
    // A new message is the user's answer to any open question.
    if let Some(s) = id {
        store.unlock(s);
    }

    let attached = input["attachments"]
        .as_array()
        .is_some_and(|a| !a.is_empty());
    if !first_turn || attached {
        return None;
    }

    match check(prompt, &cwd(input)) {
        Outcome::Nothing => None,
        Outcome::Stop(reason) => Some(match agent {
            Agent::Antigravity => json!({
                "injectSteps": [{"errorMessage": {"userMessage": reason}}],
                "terminationBehavior": "terminate"
            }),
            _ => json!({"decision": "block", "reason": reason}),
        }),
        Outcome::Ask(question) => {
            if let Some(s) = id {
                let _ = store.lock(s, &question);
            }
            let note = ask_note(&question, agent.question_tool());
            Some(match agent {
                Agent::Antigravity => json!({
                    "injectSteps": [{"systemMessage": {"systemMessage": note}}]
                }),
                _ => json!({"hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": note
                }}),
            })
        }
    }
}

/// Commands that only look around, so the agent can still investigate while a
/// question is open. Anything not recognised counts as a possible edit.
fn is_read_only(command: &str) -> bool {
    if command.trim().is_empty() || command.contains(['>', '<', ';', '&', '`', '\n', '$', '(', '{'])
    {
        return false;
    }
    command.split('|').all(|part| {
        let words: Vec<&str> = part.split_whitespace().collect();
        let known = match words.as_slice() {
            ["git", "status" | "diff" | "log" | "show", ..] => true,
            [first, ..] => [
                "ls",
                "dir",
                "pwd",
                "cat",
                "type",
                "head",
                "tail",
                "wc",
                "grep",
                "rg",
                "get-content",
                "get-childitem",
                "select-string",
            ]
            .contains(&first.to_lowercase().as_str()),
            [] => false,
        };
        known
            && !words
                .iter()
                .any(|w| w.starts_with("--output") || w.starts_with("--pre"))
    })
}

pub fn on_tool(agent: Agent, input: &Value, store: &Store) -> Option<Value> {
    let session = session(agent, input)?;
    let question = store.locked(&session)?;
    let (tool, args) = match agent {
        Agent::Antigravity => (
            text(&input["toolCall"], &["name"]),
            &input["toolCall"]["args"],
        ),
        _ => (text(input, &["tool_name"]), &input["tool_input"]),
    };
    match tool {
        "AskUserQuestion" | "request_user_input" | "ask_question" => {
            store.unlock(&session);
            return None;
        }
        "Bash" | "PowerShell" | "run_command"
            if is_read_only(text(args, &["command", "CommandLine"])) =>
        {
            return None;
        }
        "Bash"
        | "PowerShell"
        | "run_command"
        | "Edit"
        | "Write"
        | "MultiEdit"
        | "NotebookEdit"
        | "apply_patch"
        | "write_file"
        | "edit_file"
        | "write_to_file"
        | "replace_file_content"
        | "multi_replace_file_content" => {}
        _ => return None,
    }

    let reason = format!("Ask the user first, then stop and wait for the answer: {question}");
    Some(match agent {
        Agent::Antigravity => json!({"decision": "deny", "reason": reason}),
        _ => json!({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason
        }}),
    })
}
