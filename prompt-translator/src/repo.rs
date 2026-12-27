//! Finds a repo's UI and API folders, and whether it has uncommitted work.

use std::fs;
use std::path::Path;
use std::process::{Command, Stdio};

const MAX_ENTRIES: usize = 300;
const UI_NAMES: [&str; 6] = ["frontend", "web", "ui", "client", "webapp", "www"];
const API_NAMES: [&str; 5] = ["backend", "api", "server", "service", "services"];

#[derive(Debug, Default, PartialEq)]
pub struct Layers {
    pub ui: Vec<String>,
    pub api: Vec<String>,
    /// The agent was started inside one layer, so there is no choice to make.
    pub inside_one: bool,
}

fn root(cwd: &Path) -> &Path {
    cwd.ancestors()
        .find(|d| d.join(".git").exists())
        .unwrap_or(cwd)
}

pub fn layers(cwd: &Path) -> Layers {
    let mut found = Layers::default();
    for parent in ["", "apps", "packages"] {
        let base = root(cwd).join(parent);
        for entry in fs::read_dir(&base)
            .into_iter()
            .flatten()
            .take(MAX_ENTRIES)
            .flatten()
        {
            let name = entry.file_name().to_string_lossy().into_owned();
            let lower = name.to_lowercase();
            let ui = UI_NAMES.contains(&lower.as_str());
            let dir = entry.path();
            if !(ui || API_NAMES.contains(&lower.as_str())) || !dir.is_dir() {
                continue;
            }
            found.inside_one |= cwd.starts_with(&dir);
            let label = if parent.is_empty() {
                name
            } else {
                format!("{parent}/{name}")
            };
            if ui {
                found.ui.push(label);
            } else {
                found.api.push(label);
            }
        }
    }
    found.ui.sort();
    found.api.sort();
    found
}

/// Uncommitted work means "fix this" may well point at something.
pub fn has_git_changes(cwd: &Path) -> bool {
    if !root(cwd).join(".git").exists() {
        return false;
    }
    Command::new("git")
        .args(["--no-optional-locks", "status", "--porcelain"])
        .current_dir(cwd)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .is_ok_and(|o| !o.stdout.is_empty())
}
