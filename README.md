# Softably Assay

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![Status](https://img.shields.io/badge/status-beta-orange.svg)](#what-it-checks-today)

<!-- mcp-name: io.github.astrix-project/assay -->

**Softably Assay checks AI-written code on your own machine before it is saved.** It compiles C# with the real Roslyn compiler, parses Python, scans for leaked secrets and dangerous calls, and hands the errors back to the AI so it can fix them. No code leaves your computer.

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
git clone https://github.com/astrix-project/astrix-ai.git
cd astrix-ai
pip install .
```

### Turn on the real C# compiler (optional, recommended for C#)

Needs the [.NET 8+ SDK](https://dotnet.microsoft.com/download). One time:

```bash
assay roslyn build     # builds the Roslyn host into ~/.astrix/roslyn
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
assay check .                 # check a folder; exits 1 if there are errors
assay check --staged .        # only the files staged for commit
assay install-hooks           # add the pre-commit hook to this repo
assay audit .                 # security and quality report
assay lsp                     # language server (preview) for editors
```

Skip files with a `.assayignore` file in the repo root (one glob per line, `#` for comments).

### GitHub Action

```yaml
name: Assay
on: [push, pull_request]

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astrix-project/astrix-ai@main   # pin a commit SHA for stability
```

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
| Python | `ast` parsing plus undefined-name analysis. |
| Security | Leaked keys (OpenAI, Anthropic, GitHub, AWS, JWT), `eval`/`exec`, unsafe deserialization, shell and SQL injection patterns. |
| TypeScript / JavaScript | Bracket balance only. No type checking yet. |
| MS SQL | `sys.sp_describe_first_result_set` against a reachable SQL Server; offline fallback otherwise. |
| Sandbox | Docker container (no network, read-only, capped CPU/memory) for `assay synthesize --with-tests`. |
| Editor (LSP) | Preview: diagnostics on open and save. |

Expect false positives and missed errors from the heuristic checks (TypeScript, the C# fallback).

### C# options

Environment variables. The old `ASTRIX_*` names still work.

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

---

## Tests

```bash
python -m pytest tests
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## License

[MIT](LICENSE)
