mod common;
use common::{Dir, MONOREPO};
use prompt_translator::{ask_note, check, Outcome};

fn run(prompt: &str, files: &[(&str, &str)]) -> Outcome {
    check(prompt, Dir::new(files).path())
}

#[test]
fn new_apps_and_ordinary_requests_add_nothing() {
    for prompt in [
        "I need a app with good ui photostyle ui for the find places on search where users can go for dates",
        "make a website for my restaurant where people can book table and order food, good ui",
        "Create a shop with login, search and permissions",
        "Rename getUser to fetchUser in src/api.ts",
        "Make the export production ready",
        "write clean code by web standards",
        "fix the bug where the cart total ignores discounts",
        "Fix this: TypeError: x is undefined",
        "एक दुकान की वेबसाइट बनाओ",
        "",
    ] {
        assert_eq!(run(prompt, &[]), Outcome::Nothing, "{prompt}");
    }
}

#[test]
fn a_star_skips_the_checks() {
    for prompt in ["* fix bug", "  *fix bug", "!fix bug", "* Add validation"] {
        assert_eq!(run(prompt, MONOREPO), Outcome::Nothing, "{prompt}");
    }
}

#[test]
fn a_prompt_with_nothing_to_go_on_is_stopped() {
    for prompt in [
        "fix bug",
        "Fix the bug!",
        "please fix this",
        "debug it",
        "it's broken",
        "make it work",
    ] {
        let Outcome::Stop(reason) = run(prompt, &[]) else {
            panic!("{prompt}");
        };
        assert!(reason.contains('*'));
    }
}

#[test]
fn uncommitted_changes_count_as_context() {
    let dir = Dir::new(&[("a.py", "")]);
    let git = std::process::Command::new("git")
        .args(["init", "-q"])
        .current_dir(dir.path())
        .status();
    assert!(git.unwrap().success());
    assert_eq!(check("fix bug", dir.path()), Outcome::Nothing);
}

#[test]
fn a_choice_of_layer_is_asked() {
    for (prompt, topic) in [("Add validation", "validation"), ("add search", "search")] {
        let question = format!("Should {topic} go in frontend (UI), backend (API), or both?");
        assert_eq!(run(prompt, MONOREPO), Outcome::Ask(question));
    }
    let nested = [("apps/web/a", ""), ("packages/api/a", "")];
    assert_eq!(
        run("Add login", &nested),
        Outcome::Ask("Should login go in apps/web (UI), packages/api (API), or both?".into())
    );
    assert!(ask_note("Which?", "ask_question").contains("Which? Use ask_question"));
}

#[test]
fn a_settled_layer_is_not_asked() {
    for prompt in [
        "Add validation to the backend",
        "Add validation to the signup form",
        "Add validation in both",
        "Add validation to users.py",
        "Add validation to `create_user`",
        "Add validation in lib/users",
        "Add end-to-end validation",
        "How do I add validation?",
        "Explain the validation",
    ] {
        assert_eq!(run(prompt, MONOREPO), Outcome::Nothing, "{prompt}");
    }
    assert_eq!(
        run("Add validation", &[("backend/a.py", "")]),
        Outcome::Nothing
    );

    let repo = Dir::new(MONOREPO);
    assert_eq!(
        check("Add validation", &repo.path().join("backend")),
        Outcome::Nothing
    );
}

#[test]
fn odd_input_does_not_panic() {
    for prompt in ["é add search", "\u{0}", "``` ", "\"", "👩‍💻 add login “"] {
        run(prompt, MONOREPO);
    }
    run(&"add validation and types ".repeat(5000), MONOREPO);
}
