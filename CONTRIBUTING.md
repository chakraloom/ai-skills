# Contributing

Thanks for your interest. I built these skills for myself and look after them in my spare time, so replies may be slow and I may say no to some ideas. Please don't take it personally. You are always free to fork the repo and take it your own way.

## Ways to help

- **Report a bug:** open an issue with what you did, what you expected, what happened, and your system and agent versions.
- **Suggest an idea:** open an issue before you write a lot of code, so your time isn't wasted.
- **Fix something:** small fixes and better docs can go straight to a pull request.
- **Share test results:** results from other agents or systems are useful, including bad ones.

## Make a change

1. Fork the repo and create a branch.
2. Change one thing at a time, inside one skill's folder where you can.
3. Run that skill's tests (below), and add a test if you change what it does.
4. Update its `README.md` if people will notice the change.
5. Open a pull request that says what changed, why, and how you tested it.

## Run the tests

**prompt-translator** needs [Rust](https://rustup.rs). In the `prompt-translator` folder:

```bash
cargo test --release
```

**agent-collab** needs Python 3.11 or later. In the `agent-collab` folder, on Windows:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest -q
```

On macOS or Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

Some of its tests start temporary Redis containers, and are skipped if Docker is not installed.

## Add a skill

1. Create a folder at the top level, named after the skill. Everything it needs goes inside.
2. Give it a `README.md` with the same "use at your own risk" note as the main page, what it does and how to install it. If it is an instruction skill, add its `SKILL.md` too.
3. Add a row and a short section to the main [README.md](README.md).

## Before you send it

- **No secrets or private data:** no passwords, keys, tokens, `.env` files, agent chat logs or personal details, including in tests and screenshots. Use made-up values.
- **Be honest about results:** if a change makes something slower, costlier or worse, say so.
- **AI-written code is welcome,** but read it, test it and be ready to explain it.
- **Be kind.**

## Security problems

Please don't post the details in a public issue. Use **Report a vulnerability** on the repo's Security tab. If you don't see it, open an issue that only asks for a private way to get in touch.

## License

By contributing, you agree that your work is shared under the MIT License of the folder you change.
