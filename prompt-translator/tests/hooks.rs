mod common;
use common::{Dir, MONOREPO};
use prompt_translator::hooks::{on_prompt, on_tool, Agent};
use prompt_translator::lock::Store;
use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Stdio};

struct Fixture {
    repo: Dir,
    state: Dir,
}

impl Fixture {
    fn new() -> Self {
        Fixture {
            repo: Dir::new(MONOREPO),
            state: Dir::new(&[]),
        }
    }
    fn store(&self) -> Store {
        Store::new(self.state.path().to_path_buf())
    }
    /// The event each agent sends for the first message of a session.
    fn prompt(&self, agent: Agent, prompt: &str) -> Value {
        let cwd = self.repo.path();
        match agent {
            Agent::Antigravity => json!({
                "conversationId": "s1", "invocationNum": 0, "modelName": "Gemini",
                "lastUserInput": prompt, "cwd": cwd
            }),
            _ => json!({
                "session_id": "s1", "prompt": prompt, "cwd": cwd,
                "transcript_path": cwd.join("not-created-yet.jsonl")
            }),
        }
    }
    fn send(&self, agent: Agent, prompt: &str) -> Option<Value> {
        on_prompt(agent, &self.prompt(agent, prompt), &self.store())
    }
    fn tool(&self, agent: Agent, name: &str, command: &str) -> Option<Value> {
        let event = match agent {
            Agent::Antigravity => json!({
                "conversationId": "s1",
                "toolCall": {"name": name, "args": {"CommandLine": command}}
            }),
            _ => json!({"session_id": "s1", "tool_name": name, "tool_input": {"command": command}}),
        };
        on_tool(agent, &event, &self.store())
    }
}

const ALL: [(Agent, &str, &str, &str); 3] = [
    (Agent::Claude, "Edit", "Bash", "AskUserQuestion"),
    (Agent::Codex, "apply_patch", "Bash", "request_user_input"),
    (
        Agent::Antigravity,
        "write_file",
        "run_command",
        "ask_question",
    ),
];

#[test]
fn clear_prompt_is_silent() {
    for (agent, ..) in ALL {
        assert_eq!(
            Fixture::new().send(agent, "Rename foo to bar in a.py"),
            None
        );
    }
}

#[test]
fn block_output_shapes() {
    let f = Fixture::new();
    for agent in [Agent::Claude, Agent::Codex] {
        let out = f.send(agent, "fix bug").unwrap();
        assert_eq!(out["decision"], "block");
        assert_eq!(out.as_object().unwrap().len(), 2);
    }
    let out = f.send(Agent::Antigravity, "fix bug").unwrap();
    assert_eq!(out["terminationBehavior"], "terminate");
    assert!(out["injectSteps"][0]["errorMessage"]["userMessage"].is_string());
}

#[test]
fn ask_output_shapes() {
    for (agent, _, _, tool) in ALL {
        let out = Fixture::new().send(agent, "Add validation").unwrap();
        let note = if agent == Agent::Antigravity {
            &out["injectSteps"][0]["systemMessage"]["systemMessage"]
        } else {
            assert_eq!(
                out["hookSpecificOutput"]["hookEventName"],
                "UserPromptSubmit"
            );
            &out["hookSpecificOutput"]["additionalContext"]
        };
        assert_eq!(out.as_object().unwrap().len(), 1);
        assert!(note.as_str().unwrap().contains(tool));
    }
}

#[test]
fn attachments_count_as_context() {
    let f = Fixture::new();
    let mut event = f.prompt(Agent::Claude, "fix bug");
    event["attachments"] = json!([{"type": "image"}]);
    assert!(on_prompt(Agent::Claude, &event, &f.store()).is_none());
}

#[test]
fn antigravity_handles_each_message_once() {
    let f = Fixture::new();
    assert!(f.send(Agent::Antigravity, "Add validation").is_some());
    assert!(f.send(Agent::Antigravity, "Add validation").is_none());
    let mut later = f.prompt(Agent::Antigravity, "fix bug");
    later["invocationNum"] = json!(1);
    assert!(on_prompt(Agent::Antigravity, &later, &f.store()).is_none());
    assert!(
        f.send(Agent::Antigravity, "fix bug").is_none(),
        "not the first message"
    );
}

#[test]
fn edits_wait_for_the_answer() {
    for (agent, edit, shell, ask) in ALL {
        let f = Fixture::new();
        assert!(f.tool(agent, edit, "").is_none(), "no lock yet");
        assert!(f.send(agent, "Add validation").is_some());

        let denied = f.tool(agent, edit, "").unwrap().to_string();
        assert!(denied.contains("deny") && denied.contains("Should validation go in"));
        for bad in ["suppressOutput", "continue", "updatedInput"] {
            assert!(!denied.contains(&format!("\"{bad}\"")));
        }
        assert!(f.tool(agent, shell, "echo x > a.py").is_some());
        assert!(f.tool(agent, shell, "git status").is_none());
        assert!(f.tool(agent, "read_file", "").is_none());

        assert!(f.tool(agent, ask, "").is_none());
        assert!(f.tool(agent, edit, "").is_none(), "asking lifts the hold");
    }
}

#[test]
fn a_reply_lifts_the_hold() {
    for (agent, edit, ..) in ALL {
        let f = Fixture::new();
        f.send(agent, "Add validation");
        assert!(f.tool(agent, edit, "").is_some());
        f.send(agent, "backend");
        assert!(f.tool(agent, edit, "").is_none());
    }
}

#[test]
fn holds_are_per_session() {
    let f = Fixture::new();
    f.send(Agent::Claude, "Add validation");
    let other = json!({"session_id": "s2", "tool_name": "Edit"});
    assert!(on_tool(Agent::Claude, &other, &f.store()).is_none());
}

#[test]
fn only_plain_lookups_run_while_held() {
    let f = Fixture::new();
    f.send(Agent::Claude, "Add validation");
    for ok in [
        "ls -la",
        "cat a.py | head -5",
        "git diff HEAD",
        "rg foo src",
    ] {
        assert!(f.tool(Agent::Claude, "Bash", ok).is_none(), "{ok}");
    }
    for no in [
        "",
        "rm a",
        "cat a > b",
        "ls; rm a",
        "ls && rm a",
        "cat <<EOF > a\nx\nEOF",
        "sed -i s/a/b/ f",
        "echo $(rm a)",
        "git checkout .",
        "git diff --output=a.py",
        "ls | tee a",
        "rg --pre evil x",
        "ls || rm a",
        "python x.py",
    ] {
        assert!(f.tool(Agent::Claude, "Bash", no).is_some(), "{no}");
    }
    assert!(f
        .tool(Agent::Claude, "PowerShell", "Set-Content a.py x")
        .is_some());
    assert!(f.tool(Agent::Claude, "NotebookEdit", "").is_some());
}

#[test]
fn a_transcript_with_a_reply_means_not_first() {
    let f = Fixture::new();
    for (line, blocked) in [
        (r#"{"type":"user","message":"x"}"#, true),
        (
            r#"{"type":"user","message":"\"type\":\"assistant\""}"#,
            true,
        ),
        (r#"{"type":"assistant","message":"x"}"#, false),
        (
            r#"{"type":"response_item","payload":{"type":"message","role":"assistant"}}"#,
            false,
        ),
    ] {
        let transcript = f.repo.path().join("t.jsonl");
        std::fs::write(&transcript, line).unwrap();
        let mut event = f.prompt(Agent::Claude, "fix bug");
        event["transcript_path"] = json!(transcript);
        assert_eq!(
            on_prompt(Agent::Claude, &event, &f.store()).is_some(),
            blocked,
            "{line}"
        );
    }
}

#[test]
fn state_files_never_hold_the_prompt() {
    let f = Fixture::new();
    f.send(Agent::Antigravity, "Add validation for SECRET-123");
    for entry in std::fs::read_dir(f.state.path()).unwrap() {
        let text = std::fs::read_to_string(entry.unwrap().path()).unwrap();
        assert!(!text.contains("SECRET-123"));
    }
}

#[test]
fn session_ids_cannot_escape_the_folder() {
    let f = Fixture::new();
    f.store().lock("../../evil", "q").unwrap();
    assert_eq!(std::fs::read_dir(f.state.path()).unwrap().count(), 1);
}

fn exe(args: &[&str], stdin: &[u8], off: bool) -> (String, bool) {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_prompt-translator"));
    cmd.args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    if off {
        cmd.env("PROMPT_TRANSLATOR", "off");
    }
    let mut child = cmd.spawn().unwrap();
    let _ = child.stdin.take().unwrap().write_all(stdin);
    let out = child.wait_with_output().unwrap();
    (String::from_utf8(out.stdout).unwrap(), out.status.success())
}

#[test]
fn program_fails_open() {
    for bad in [&b""[..], b"not json", b"[]", b"null", b"{}", b"\xff\xfe"] {
        assert_eq!(
            exe(&["hook", "claude", "prompt"], bad, false),
            (String::new(), true)
        );
        assert_eq!(
            exe(&["hook", "codex", "tool"], bad, false),
            (String::new(), true)
        );
        assert_eq!(
            exe(&["hook", "antigravity", "prompt"], bad, false),
            ("{}\n".into(), true)
        );
    }
}

#[test]
fn program_accepts_a_bom_and_can_be_turned_off() {
    let event =
        b"\xef\xbb\xbf{\"prompt\":\"fix bug\",\"cwd\":\"/\",\"transcript_path\":\"new.jsonl\"}";
    assert!(exe(&["hook", "claude", "prompt"], event, false)
        .0
        .contains("block"));
    assert_eq!(exe(&["hook", "claude", "prompt"], event, true).0, "");
}
