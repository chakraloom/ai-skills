//! Spots the two cases where an agent would have to guess.

use crate::repo::Layers;
use regex_lite::Regex;

pub const BLOCK_REASON: &str = "This prompt doesn't say what to fix. Add the error message, the \
file, or what you expected to happen. To send it as it is, start it with *";

fn re(pattern: &str) -> Regex {
    Regex::new(&format!("(?i){pattern}")).expect("built-in pattern is valid (covered by tests)")
}

/// True when the prompt has code, quotes, a URL, a path or a file name in it.
fn names_something(prompt: &str) -> bool {
    re(concat!(
        r"`",
        r#"|"[^"\n]*"|“[^”\n]*”"#,
        r"|\bhttps?://\S+",
        r"|[\w.@~-]*[/\\][\w.@~/\\-]+",
        r"|\b[\w-]+\.(?:py|tsx?|jsx?|html?|css|json|toml|ya?ml|md|rs|go|sql|sh|ps1)\b"
    ))
    .is_match(prompt)
}

/// "fix bug", "please fix this issue!" and similar, with nothing else said.
pub fn is_contextless(prompt: &str) -> bool {
    re(concat!(
        r"^\s*(?:please |can you |could you |pls )*",
        r"(?:(?:fix|debug|solve|resolve|repair)(?: (?:the|a|an|this|that|my|some|it|all))*",
        r"(?: (?:bugs?|issues?|errors?|problems?))?",
        r"|make it work|it(?:['’]s| is) broken|it (?:does not|doesn['’]t) work|not working)",
        r"(?: please| pls| now)?[\s.!?]*$"
    ))
    .is_match(prompt)
}

/// The cross-layer feature a change request is about, if any.
pub fn topic(prompt: &str) -> Option<String> {
    if !re(r"\b(?:add|implement|create|build|introduce|set ?up)\b").is_match(prompt)
        || re(r"^\s*(?:why|what|how|where|when|explain|describe|review|should|is|does)\b")
            .is_match(prompt)
    {
        return None;
    }
    re(r"\b(?:validation|authentication|authorization|authorisation|auth|login|caching|error handling|logging|pagination|rate limiting|search|permissions)\b")
        .find(prompt)
        .map(|m| m.as_str().to_lowercase())
}

/// A question to ask when the repo has a UI and an API and the prompt names neither.
pub fn layer_question(prompt: &str, repo: &Layers) -> Option<String> {
    let topic = topic(prompt)?;
    let (ui, api) = (repo.ui.first()?, repo.api.first()?);
    let layer_named = re(concat!(
        r"\b(?:front[- ]?end|back[- ]?end|web|ui|ux|client|browser|server|api|apis|endpoints?|routes?|",
        r"database|db|page|screen|form|button|component|middleware|both|everywhere|full[- ]?stack|",
        r"end[- ]to[- ]end|react|vue|svelte|angular|next|fastapi|django|flask|express|webapp|www|services?)\b"
    ))
    .is_match(prompt);
    if repo.inside_one || layer_named || names_something(prompt) {
        return None;
    }
    Some(format!(
        "Should {topic} go in {ui} (UI), {api} (API), or both?"
    ))
}
