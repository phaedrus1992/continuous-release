# continuous-release

The `cr` tool and the reusable workflows that release a project every week.

- Run the full gate before a commit: `uv run pytest -q && uv run ruff check && uv run ruff format --check && uv run ty check`.
- Run `uv run actionlint` and `uv run zizmor .` after a workflow change.
- `plan.py` is a pure function. It never reads the clock, git, or the network.
- `release.py` reads the state before each write, so a second run continues a stopped run. A new step keeps that property, and `tests/test_release_resume.py` stops after it.
- Only `forge.py` talks to the GitHub API, except for the alert job of `release.yml`, which must work when `cr` is not installed. Tests use `tests/fake_forge.py`.
- A workflow passes untrusted text through `env`, and never puts it into a script through `${{ }}`.
- Each error names the operation, the input, and the fix.
- Commit messages are conventional commits: `type(scope): subject`.
