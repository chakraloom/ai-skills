//! Stops or asks, instead of letting a coding agent guess, in two narrow cases.
//! The user's prompt is only ever read: nothing here returns a changed copy of it.

pub mod ambiguity;
pub mod hooks;
pub mod lock;
pub mod repo;

use std::path::Path;

#[derive(Debug, PartialEq)]
pub enum Outcome {
    /// Say nothing. This is the answer for almost every prompt.
    Nothing,
    /// Nothing to go on: stop before the model is called, and tell the user why.
    Stop(&'static str),
    /// Could mean either layer of the repo: the agent must ask this before editing.
    Ask(String),
}

/// Checks the first message of a session. Later ones have context a hook cannot see.
pub fn check(prompt: &str, cwd: &Path) -> Outcome {
    if prompt.trim_start().starts_with(['*', '!']) {
        return Outcome::Nothing;
    }
    if ambiguity::is_contextless(prompt) && !repo::has_git_changes(cwd) {
        return Outcome::Stop(ambiguity::BLOCK_REASON);
    }
    if ambiguity::topic(prompt).is_none() {
        return Outcome::Nothing; // No file reads.
    }
    ambiguity::layer_question(prompt, &repo::layers(cwd)).map_or(Outcome::Nothing, Outcome::Ask)
}

/// The text added beside the prompt. `tool` is the agent's own question tool.
pub fn ask_note(question: &str, tool: &str) -> String {
    format!(
        "Before editing files, ask the user: {question} Use {tool}, or if it is unavailable ask in \
         your reply and stop. Edits are held until the user answers."
    )
}
