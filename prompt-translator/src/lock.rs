//! Small per-session files in the temp folder: the "ask first" lock, and the
//! last prompt seen (for agents whose hook can fire twice for one message).

use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

const LOCK_TTL: Duration = Duration::from_secs(30 * 60);
const STATE_TTL: Duration = Duration::from_secs(7 * 24 * 60 * 60);

pub struct Store {
    dir: PathBuf,
}

fn age(path: &Path) -> Option<Duration> {
    let modified = fs::metadata(path).ok()?.modified().ok()?;
    Some(
        SystemTime::now()
            .duration_since(modified)
            .unwrap_or_default(),
    )
}

impl Store {
    pub fn new(dir: PathBuf) -> Self {
        Store { dir }
    }

    pub fn from_env() -> Self {
        let dir = std::env::var_os("PROMPT_TRANSLATOR_STATE_DIR")
            .map(PathBuf::from)
            .unwrap_or_else(|| std::env::temp_dir().join("prompt-translator"));
        Store::new(dir)
    }

    fn path(&self, session: &str, ext: &str) -> PathBuf {
        let safe: String = session
            .chars()
            .take(120)
            .map(|c| {
                if c.is_ascii_alphanumeric() || c == '-' {
                    c
                } else {
                    '_'
                }
            })
            .collect();
        self.dir.join(format!("{safe}.{ext}"))
    }

    fn write(&self, path: &Path, text: &str) -> io::Result<()> {
        fs::create_dir_all(&self.dir)?;
        let tmp = path.with_extension(format!("tmp{}", std::process::id()));
        fs::write(&tmp, text)?;
        fs::rename(&tmp, path)
    }

    pub fn lock(&self, session: &str, question: &str) -> io::Result<()> {
        self.prune();
        self.write(&self.path(session, "lock"), question)
    }

    /// The open question, while the session is locked.
    pub fn locked(&self, session: &str) -> Option<String> {
        let path = self.path(session, "lock");
        let question = fs::read_to_string(&path).ok()?;
        (age(&path)? < LOCK_TTL).then_some(question)
    }

    pub fn unlock(&self, session: &str) {
        let _ = fs::remove_file(self.path(session, "lock"));
    }

    pub fn last_prompt(&self, session: &str) -> Option<String> {
        fs::read_to_string(self.path(session, "seen")).ok()
    }

    /// Stores a hash, never the prompt itself.
    pub fn remember_prompt(&self, session: &str, prompt: &str) -> io::Result<()> {
        self.prune();
        self.write(&self.path(session, "seen"), &prompt_hash(prompt))
    }

    fn prune(&self) {
        for entry in fs::read_dir(&self.dir).into_iter().flatten().flatten() {
            let path = entry.path();
            let ours = path.extension().is_some_and(|e| {
                e == "lock" || e == "seen" || e.to_string_lossy().starts_with("tmp")
            });
            if ours && age(&path).is_some_and(|a| a > STATE_TTL) {
                let _ = fs::remove_file(path);
            }
        }
    }
}

/// FNV-1a: stable between runs, which std's hasher does not promise.
pub fn prompt_hash(prompt: &str) -> String {
    let hash = prompt.bytes().fold(0xcbf2_9ce4_8422_2325_u64, |h, b| {
        (h ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3)
    });
    format!("{hash:016x}")
}
