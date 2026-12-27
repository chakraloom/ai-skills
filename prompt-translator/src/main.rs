use prompt_translator::hooks::{on_prompt, on_tool, Agent};
use prompt_translator::lock::Store;
use prompt_translator::{ask_note, check, Outcome};
use std::io::Read;

const USAGE: &str = "Usage:
  prompt-translator hook <claude|codex|antigravity> <prompt|tool>   (event JSON on stdin)
  prompt-translator preview <claude|codex|antigravity> <prompt>     (show what would be added)

Set PROMPT_TRANSLATOR=off to turn the hooks off.";

fn agent(name: &str) -> Option<Agent> {
    match name {
        "claude" => Some(Agent::Claude),
        "codex" => Some(Agent::Codex),
        "antigravity" => Some(Agent::Antigravity),
        _ => None,
    }
}

/// Any failure returns `None`, so the agent carries on as normal.
fn reply(agent: Agent, event: &str) -> Option<serde_json::Value> {
    if std::env::var("PROMPT_TRANSLATOR").is_ok_and(|v| v.eq_ignore_ascii_case("off")) {
        return None;
    }
    let mut raw = Vec::new();
    std::io::stdin().read_to_end(&mut raw).ok()?;
    let input = serde_json::from_slice(raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&raw)).ok()?;
    let store = Store::from_env();
    std::panic::set_hook(Box::new(|_| {}));
    std::panic::catch_unwind(|| match event {
        "prompt" => on_prompt(agent, &input, &store),
        _ => on_tool(agent, &input, &store),
    })
    .ok()?
}

fn hook(agent: Agent, event: &str) {
    match reply(agent, event) {
        Some(value) => println!("{value}"),
        // Antigravity expects a JSON object from every hook.
        None if agent == Agent::Antigravity => println!("{{}}"),
        None => {}
    }
}

fn preview(agent: Agent, prompt: &str) {
    match check(
        prompt,
        &std::env::current_dir().unwrap_or_else(|_| ".".into()),
    ) {
        Outcome::Nothing => println!("(nothing added)"),
        Outcome::Stop(reason) => println!("BLOCKED: {reason}"),
        Outcome::Ask(question) => println!("{}", ask_note(&question, agent.question_tool())),
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    match args.as_slice() {
        ["hook", name, event @ ("prompt" | "tool")] => {
            if let Some(agent) = agent(name) {
                hook(agent, event);
            }
        }
        ["preview", name, prompt] if agent(name).is_some() => {
            if let Some(agent) = agent(name) {
                preview(agent, prompt);
            }
        }
        ["--version"] => println!("prompt-translator {}", env!("CARGO_PKG_VERSION")),
        _ => {
            eprintln!("{USAGE}");
            std::process::exit(2);
        }
    }
}
