# Softably Assay

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![Status](https://img.shields.io/badge/status-beta-orange.svg)](#what-it-checks-today)

<!-- mcp-name: io.github.Softably/assay -->

**Softably Assay checks AI-written code on your own machine before it is saved.** It compiles C# with the real Roslyn compiler, runs the type checkers and compilers you already have (mypy or pyright, tsc, cargo or rustc, go), scans for leaked secrets and dangerous calls, and hands the errors back to the AI so it can fix them. No code leaves your computer.

You can use it four ways:

- **MCP server** for Claude Code, Cursor and other MCP clients: the AI calls `verify_code` before writing a file.
- **CLI**: `assay check .`
- **Git pre-commit hook**: blocks commits with broken staged files.
- **GitHub Action**: the same check in CI.

Assay is made by [Softably Intelligence](https://ai.softably.tech). Docs: [docs.softably.tech/en/assay](https://docs.softably.tech/en/assay).

---

## Install

```bash
pipx install softably-assay        # or: pip install softably-assay
```

From source:

```bash
git clone https://github.com/softably/assay.git
cd assay
pip install .
```

### Turn on the real C# compiler (optional, recommended for C#)

Needs the [.NET 8+ SDK](https://dotnet.microsoft.com/download). One time:

```bash
assay roslyn build     # builds the Roslyn host into ~/.assay/roslyn
assay roslyn status    # shows whether C# runs on Roslyn or the fallback
```

Without it, C# falls back to pattern checks and the output says so.

---

## Use it with an AI assistant (MCP)

**Claude Code:**

```bash
claude mcp add assay -- assay-mcp
```

**Cursor, Windsurf, Claude Desktop** and other clients that take a JSON config:

```json
{
  "mcpServers": {
    "assay": { "command": "assay-mcp" }
  }
}
```

Without installing first: `uvx softably-assay` starts the same server.

The server speaks MCP over stdio and offers two tools:

| Tool | What it does |
| :--- | :--- |
| `verify_code` | Checks a piece of code before it is saved. Pass `path` (where the file will live) so C# is compiled against its project. |
| `check_path` | Checks a file or folder that is already on disk. |

Ask the assistant to "check your code with Assay before saving", or put that line in your `CLAUDE.md` / rules file.

---

## Command line

```bash
assay doctor .                # which checker runs for each language here, and what to install
assay check .                 # check a folder; exits 1 if there are errors
assay check . --fail-on warning   # also fail on warnings (or: never, to only report)
assay check --staged .        # only the files staged for commit
assay install-hooks           # add the pre-commit hook to this repo
assay audit .                 # security and quality report
assay run-tests .             # run the project's tests, show only the failures
assay-lsp                     # language server for editors (VS Code, Cursor, Zed, Neovim...)
```

### VS Code

The **Softably Assay** extension (in [`vscode-extension/`](vscode-extension)) underlines problems while you type, and adds **Check Workspace**, **Run Tests (show failures)** and **Write Audit Report** commands. It needs `pip install softably-assay`. To build it: `cd vscode-extension && npm install && npx @vscode/vsce package`.

Skip files with a `.assayignore` file in the repo root (one glob per line, `#` for comments).

### Team policy (`.assay.toml`)

Put the rules your team agrees on in `.assay.toml` at the repo root (or `[tool.assay]` in `pyproject.toml`). `assay check`, the hook, the Action and the MCP tools all follow it.

```toml
fail_on = "error"          # "error" (default), "warning", or "never" (report only)
max_warnings = 50          # optional: fail when there are more warnings than this
ignore = ["generated/", "*.Designer.cs"]

[rules]                    # per rule code; globs work
CS8618 = "off"             # "off", "warning" or "error"
"SEC*" = "warning"
```

### Reports: JSON, SARIF and audit

```bash
assay check . --format json -o assay.json      # every file and finding
assay check . --format sarif -o assay.sarif    # GitHub code scanning, IDE SARIF viewers
assay check . --audit audit.json               # audit record (use audit.md for Markdown)
```

The **audit record** says exactly what was checked: tool version, time, git commit (and whether there were uncommitted changes), the policy and its SHA-256, which engine checked each file (for C#: `roslyn` or `pattern`), a SHA-256 of every file, every finding, and a content hash over all files. Keep it with a release or attach it to a PR.

### GitHub Action

```yaml
name: Assay
on: [push, pull_request]

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: softably/assay@v1   # or pin a commit SHA
```

The action writes a SARIF report and uploads it, so the findings show up in GitHub's **Security → Code scanning** tab and as annotations on the pull request. Give the job permission to upload:

```yaml
    permissions:
      contents: read
      security-events: write
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-dotnet@v4   # optional: the real C# compiler (Roslyn)
        with:
          dotnet-version: '8.0.x'
      - uses: softably/assay@v1
        with:
          fail-on: error          # error (default), warning, or never
          audit: assay-audit.md
```

| Input | Default | What it does |
|---|---|---|
| `path` | `.` | File or folder to check |
| `fail-on` | policy (`error`) | `error`, `warning`, or `never` (report only); overrides `.assay.toml` |
| `sarif` | `assay.sarif` | Where to write the SARIF report; empty to skip |
| `upload-sarif` | `true` | Upload it to code scanning; a failed upload only warns |
| `audit` | | Also write an audit record (`.md` for Markdown, else JSON) |
| `pr-review` | `true` | Post a PR comment (needs `GITHUB_TOKEN` and `pull-requests: write`) |
| `python-version` | `3.12` | Python used to run Assay |

Outputs: `passed` (`"true"` or `"false"`) and `sarif` (the report path). The job still fails when the check fails, after the report is uploaded.

### Docker

```bash
docker build -t softably-assay .
docker run --rm -v "$PWD:/workspace:ro" softably-assay
```

---

## What it checks today

| Area | Current state |
| :--- | :--- |
| C# | Real Roslyn compilation (Microsoft.CodeAnalysis 4.12, C# 13): syntax, binding, type and nullable errors. Inside a project it reads the nearest `.csproj` (target framework, implicit usings, NuGet packages via `obj/project.assets.json`, project references) and compiles the file together with the other project sources, so it does not report false "type not found" errors. Source generators are not run yet. |
| Python | `ast` parsing plus undefined-name analysis, always. Type errors from **mypy** or **pyright** when the project configures one (`mypy.ini`, `[tool.mypy]`, `[tool.pyright]`, `pyrightconfig.json`, `setup.cfg [mypy]`) and it is installed; code without a path (MCP `verify_code`) uses mypy, else pyright, if installed. Projects that never chose a type checker are not held to one. |
| Security | Leaked keys (OpenAI, Anthropic, GitHub, AWS, JWT), `eval`/`exec`, unsafe deserialization, shell and SQL injection patterns. |
| TypeScript / JavaScript | With **tsc** installed (the project's `node_modules/.bin` first, then PATH): real compiler errors, using the project's `tsconfig.json`/`jsconfig.json`, or strict defaults for a single file. Plain JS gets syntax errors only unless the project turns on `checkJs`. Without tsc: bracket balance only. |
| Rust | With **cargo**: `cargo check` for the whole crate. Outside a crate, **rustc** on the single file. Plus a warning for `.unwrap()`. Without them: bracket balance only. |
| Go | With **go**: `go build` (all compile errors) and then `go vet` for the module, or for the single file. Plus a warning for `panic()`. Without go: bracket balance only. |
| SQL | Any dialect, per statement, ignoring strings and comments: unbalanced parentheses, JOIN without ON/USING, UPDATE/DELETE without WHERE, a comma before FROM/WHERE. Optional live check against your SQL Server (T-SQL): set `ASSAY_SQL_CONNECTION` to an ODBC connection string and install `softably-assay[database]`; batches are compiled with `SET NOEXEC ON` and SELECTs described with `sp_describe_first_result_set`, nothing is executed. No connection is made without the setting. |
| Sandbox | Docker container (no network, read-only, capped CPU/memory) for `assay synthesize --with-tests`. |
| Editor (LSP) | `assay-lsp`: diagnostics while typing (debounced), on open and save; follows `.assay.toml`. Used by the VS Code extension; works with any LSP editor. |

Expect false positives and missed errors from the built-in fallbacks (bracket checks when tsc, cargo/rustc or go is missing; the C# pattern fallback). The JSON/SARIF/audit report names the engine each file was checked with (`roslyn`, `mypy`, `tsc`, `cargo`, `go`, `brackets`, ...).

Code that is not saved yet (an MCP `verify_code` call, an editor buffer) is checked in a temp folder, where imports only the project can resolve are warnings, not errors. mypy checks unsaved buffers in place; tsc, cargo and go read files from disk, so inside such a project an unsaved buffer is compiled on its own (with an info note) and gets the full project check on save. `assay check` runs each tool once per project, not once per file.

### Type checker and compiler options

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `ASSAY_PYTHON_TYPECHECK` | `auto` | `auto` (as above), `mypy` or `pyright` (run on every file), `off` |
| `ASSAY_TS_TYPECHECK` | `auto` | `off` uses the bracket check only |
| `ASSAY_RUST_CHECK` | `auto` | `off` uses the bracket check only |
| `ASSAY_GO_CHECK` | `auto` | `off` uses the bracket check only |
| `ASSAY_TOOL_TIMEOUT` | `300` | Seconds a tool run may take |
| `ASSAY_SQL_CONNECTION` | | ODBC connection string for the live SQL Server check |

Rules from these tools can be tuned in `.assay.toml` like any other, for example `"mypy:*" = "warning"` or `TS7006 = "off"`.

### C# options

Environment variables.

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `ASSAY_CSHARP_ENGINE` | `auto` | `auto` (Roslyn, else fallback), `roslyn` (fail if unavailable), `pattern` |
| `ASSAY_CSHARP_PROJECT` | `1` | `0` turns off project mode and checks each file on its own |
| `ASSAY_CSHARP_RESTORE` | `auto` | `never` skips the one-time `dotnet restore` when `project.assets.json` is missing |
| `ASSAY_CSHARP_IMPLICIT_USINGS` | `0` | Outside a project: add the SDK's implicit global usings |
| `ASSAY_CSHARP_NULLABLE` | `enable` | Outside a project: `enable`, `warnings`, `annotations` or `disable` |
| `ASSAY_CSHARP_REFERENCES` | | Extra reference DLLs, separated by the OS path separator |
| `ASSAY_ROSLYN_HOST` / `ASSAY_ROSLYN_HOME` | | Explicit host DLL / build cache directory |

---

## Generate code with the repair loop

`assay synthesize` asks a model for code, checks it, and sends the errors back until it passes (or the retry limit is hit).

```bash
assay synthesize --prompt "Async JWT verification service" -l python --with-tests --provider ollama
```

| `--provider` | Backend |
| :--- | :--- |
| `ollama` | Local model through Ollama |
| `generic` | Any OpenAI-compatible endpoint (`--base-url`) |
| `openai`, `anthropic`, `gemini` | Hosted APIs (your own key) |
| `mock` | Offline tests |

With `--test-project`, each candidate that compiles is written to `--output` and the project's own tests run on it (pytest/unittest, `dotnet test` or `npm test`, as in `assay run-tests`). Failing test names, messages and short traces go back to the model with the compiler errors. If no candidate passes, the file is put back as it was.

```bash
assay synthesize -l python --provider ollama \
  --prompt "Implement apply_discount in shop/discounts.py" \
  --output shop/discounts.py --test-project . --test-filter discounts
```

---

## Tests

```bash
python -m pytest tests
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## License

[MIT](LICENSE)
