# Softably Assay for VS Code

Checks your code **while you type**, on your own machine, and shows the problems in the editor and the **Problems** panel. Built for code written with AI assistants, useful for any code.

- **C#:** real Roslyn compilation. Inside a project, the file is compiled with the project's other files and NuGet packages, so there are no false "type not found" errors.
- **Python:** syntax and undefined names, plus type errors from mypy or pyright when the project uses one.
- **TypeScript / JavaScript:** real compiler errors from `tsc`, using the project's `tsconfig.json`.
- **Go:** `go build` and `go vet`. **Rust:** `cargo check`, or `rustc` for a single file.
- **SQL:** unbalanced parentheses, JOIN without ON, UPDATE/DELETE without WHERE; optionally compiled against your own SQL Server.
- **Security:** leaked keys, `eval`/`exec`, string-built SQL, unsafe deserialization, shell injection.

No code leaves your computer.

## Requirements

1. Python 3.9+ with Assay 1.5.0 or newer (1.4 works, without the TypeScript, Go, Rust and type checks):

   ```bash
   pip install -U softably-assay
   ```

2. For C# (recommended): the [.NET 8+ SDK](https://dotnet.microsoft.com/download), then once:

   ```bash
   assay roslyn build
   ```

3. For the other languages, the tools you already use: `tsc` (the project's `node_modules` is enough), `go`, `cargo`/`rustc`, and `mypy` or `pyright` for Python type checks. A language whose tool is missing gets a basic bracket check only.

If the extension can't find the package, it shows the install command. If you use a virtual environment, set `assay.pythonPath` to its interpreter.

## Commands

`Ctrl+Shift+P` / `Cmd+Shift+P`:

| Command | What it does |
| :--- | :--- |
| **Assay: Check Workspace** | Checks every supported file and lists the problems. |
| **Assay: Run Tests (show failures)** | Runs the project's tests (pytest/unittest, `dotnet test`, `npm test`) and puts each failure on its line. |
| **Assay: Write Audit Report** | Writes `assay-audit.md`: what was checked, by which engine, file hashes and findings. |
| **Assay: Restart Language Server** | Restarts the checker, e.g. after `assay roslyn build`. |

## Team policy

A `.assay.toml` at the repo root changes rule levels or turns rules off; the extension follows it. See the [docs](https://docs.softably.tech/en/assay).

## Settings

| Setting | Default | Description |
| :--- | :--- | :--- |
| `assay.pythonPath` | `""` | Interpreter with `softably-assay` installed. Empty uses `python` on Windows, `python3` elsewhere. |
| `assay.liveChecks` | `true` | Check while typing. When off, files are checked on open and save. |
| `assay.debounceMs` | `500` | Pause in typing before a live check runs. |
| `assay.scanSecrets` | `true` | Run the security scan (never on test files). |

## Also available

The same checks work as an MCP server for Claude Code and Cursor (`claude mcp add assay -- assay-mcp`), a git pre-commit hook and a GitHub Action. See the [docs](https://docs.softably.tech/en/assay).

## Support

- Docs: [docs.softably.tech/en/assay](https://docs.softably.tech/en/assay)
- Issues: [github.com/softably/assay/issues](https://github.com/softably/assay/issues)
- Email: [support@softably.tech](mailto:support@softably.tech)
