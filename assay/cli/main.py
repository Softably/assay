"""
Softably Assay - Local-First Unified CLI & Server Entry Point

Commands:
  assay check [path]        Executes local CPU AST & compiler check (0 server cost)
  assay synthesize [prompt] Runs the AI determinism loop (Ollama / Local LLM / Claude / OpenAI)
  assay serve               Launches local API server for Web / VS Code Extension
  assay lsp                 Starts universal Language Server Protocol (LSP) for Cursor/Windsurf/VSCode
  assay pr-bot              Executes automated GitHub Pull Request Reviewer bot
  assay dataset             Manages fine-tuning dataset export (Alpaca, ShareGPT, HuggingFace)
  assay init                Generates .assayrc.json configuration file
  assay install-hooks       Installs local Git pre-commit hook
"""

from assay.env import env as assay_env
import argparse
import json
import logging
import os
import sys

from assay.agent.generator import AssayCodeGenerator
from assay.agent.llm_provider import get_provider
from assay.agent.test_synthesizer import AssayTestSynthesizer
from assay.agent.consensus_arbiter import AssayConsensusArbiter
from assay.compiler.base import CompilationResult
from assay.compiler.performance_auditor import AssayPerformanceAuditor
from assay.core.config import AssayConfig
from assay.core.correction_loop import AssayDeterminismLoop, AssayDeterminismResult
from assay.core.dataset_collector import AssayDatasetCollector
from assay.core.dependency_graph import AssayDependencyGraph
from assay.core.snapshot_manager import AssaySnapshotManager
from assay.cli.formatters import render_banner, print_iteration_status, print_final_safe_output
from assay.cli.checker import run_local_code_check


def _license_required(feature: str, tier: str) -> None:
    """Print why a gated feature is unavailable. Only reachable when license enforcement is on."""
    print(f"\n{feature} needs a {tier} license.", file=sys.stderr)
    print("Activate one with: assay license activate <LICENSE_KEY>", file=sys.stderr)
    print("More information: https://ai.softably.tech\n", file=sys.stderr)


def setup_logging(verbose: bool):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S"
    )


def run_roslyn_cmd(args) -> int:
    from assay.compiler import roslyn_client as rc

    if args.ros_action == "build":
        try:
            path = rc.build_host(force=args.force, log=print)
        except rc.RoslynUnavailableError as exc:
            print(f"[x] {exc}")
            return 1
        print(f"[+] Roslyn host ready: {path}")
        args.ros_action = "status"

    dotnet = rc.find_dotnet()
    host = rc.locate_host()
    mode = assay_env("CSHARP_ENGINE", "auto")
    print(f"[*] ASSAY_CSHARP_ENGINE  : {mode}")
    print(f"[*] dotnet               : {dotnet or 'not found'}")
    print(f"[*] Roslyn host          : {host or 'not built (run: assay roslyn build)'}")
    if not (dotnet and host):
        print("[!] C# checks use the heuristic pattern fallback.")
        return 1
    try:
        info = rc.RoslynHost.shared().ping()
    except rc.RoslynUnavailableError as exc:
        print(f"[x] Roslyn host failed to start: {exc}")
        return 1
    print(f"[+] Roslyn {info.get('roslynVersion')} on .NET {info.get('runtime')}, C# {info.get('languageVersion')}")
    return 0


def run_check_cmd():
    path = sys.argv[1] if len(sys.argv) > 1 else "."
    is_clean, scanned, errors, _ = run_local_code_check(path)
    sys.exit(0 if is_clean else 1)


def main():
    parser = argparse.ArgumentParser(
        prog="assay",
        description="Softably Assay - verify AI-written code on your own machine"
    )
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    # Command 1: assay check
    check_parser = subparsers.add_parser("check", help="Run local AST, compiler, and Security Sentry checks on CPU")
    check_parser.add_argument("path", type=str, nargs="?", default=".", help="Path to file or directory to scan")
    check_parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logs")
    check_parser.add_argument("--staged", action="store_true", help="Check only the files staged for the next git commit")
    check_parser.add_argument("--format", choices=["text", "json", "sarif"], default="text", help="Output format (json/sarif go to --output, or stdout)")
    check_parser.add_argument("-o", "--output", default=None, help="File for --format json/sarif (default: stdout)")
    check_parser.add_argument("--audit", default=None, metavar="FILE", help="Also write an audit record (file hashes, engines, policy, git commit); .md for Markdown, else JSON")
    check_parser.add_argument("--policy", default=None, metavar="FILE", help="Policy file (default: nearest .assay.toml or [tool.assay] in pyproject.toml)")
    check_parser.add_argument("--fail-on", choices=["error", "warning", "never"], default=None,
                              help="Override the policy: fail on errors (default), on warnings too, or never")

    # Command 2: assay synthesize
    syn_parser = subparsers.add_parser("synthesize", help="Synthesize clean code via local AI determinism loop")
    syn_parser.add_argument("-p", "--prompt", type=str, required=True, help="Prompt description of target code")
    syn_parser.add_argument("-l", "--language", type=str, default="csharp", help="Target language (csharp, python, typescript, sql)")
    syn_parser.add_argument("--provider", type=str, default="ollama", help="LLM provider (ollama, mock, openai, generic, anthropic, gemini)")
    syn_parser.add_argument("--model", type=str, default=None, help="Model ID (default: qwen2.5-coder:1.5b for ollama, claude-opus-5-6 for anthropic; required for openai/gemini/generic)")
    syn_parser.add_argument("--base-url", type=str, default=None, help="Custom endpoint URL for OpenAI-compatible providers (vLLM, DeepSeek, LocalAI)")
    syn_parser.add_argument("-r", "--max-retries", type=int, default=5, help="Max self-correction retries")
    syn_parser.add_argument("-o", "--output", type=str, default=None, help="Save verified code to file")
    syn_parser.add_argument("--with-tests", action="store_true", help="Auto-synthesize unit tests and verify in Dynamic Sandbox")
    syn_parser.add_argument("--test-project", default=None, metavar="DIR",
                            help="Also run this project's own tests on each candidate (written to --output) "
                                 "and send failing tests back to the model")
    syn_parser.add_argument("--test-filter", default=None, help="Only these tests with --test-project (pytest -k / dotnet --filter)")

    # Command 3: assay serve
    serve_parser = subparsers.add_parser("serve", help="Launch background API server")
    serve_parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default: 8000)")

    # Command 4: assay lsp
    subparsers.add_parser("lsp", help="Start Universal Language Server Protocol (LSP) for Cursor, Windsurf, VS Code")

    # Command 5: assay pr-bot
    subparsers.add_parser("pr-bot", help="Run GitHub Pull Request Reviewer and Security Sentry bot")

    # Command 6: assay dataset
    ds_parser = subparsers.add_parser("dataset", help="Manage fine-tuning dataset collected from self-correction loops")
    ds_sub = ds_parser.add_subparsers(dest="ds_action", help="Dataset action")
    ds_sub.add_parser("stats", help="Show dataset statistics")
    ds_exp = ds_sub.add_parser("export", help="Export dataset for fine-tuning")
    ds_exp.add_argument("--format", type=str, default="alpaca", choices=["alpaca", "sharegpt", "huggingface"], help="Format")
    ds_exp.add_argument("--out", type=str, default="assay_finetune.json", help="Output file path")

    # Command 7: assay init
    subparsers.add_parser("init", help="Generate .assayrc.json configuration file")

    # Command 8: assay install-hooks
    subparsers.add_parser("install-hooks", help="Install local Git pre-commit hook")

    # Command 9: assay undo (Atomic Snapshot Revert)
    subparsers.add_parser("undo", help="Revert the last AI-modified file snapshot")

    # Command 10: assay snapshots
    snap_parser = subparsers.add_parser("snapshots", help="List atomic time-travel file snapshots")
    snap_parser.add_argument("--clear", action="store_true", help="Clear snapshot history")

    # Command 11: assay graph (Cross-File Dependency & Symbol Graph)
    graph_parser = subparsers.add_parser("graph", help="Analyze cross-file AST dependencies and blast radius")
    graph_parser.add_argument("path", type=str, nargs="?", default=".", help="Root directory of workspace")
    graph_parser.add_argument("--impact", type=str, default=None, help="Calculate files impacted by modifying this target file")

    # Command 12: assay audit (Deterministic Performance & Anti-Pattern Auditor)
    audit_parser = subparsers.add_parser("audit", help="Audit code for O(N^2) loops, N+1 SQL queries, and async leaks")
    audit_parser.add_argument("path", type=str, nargs="?", default=".", help="File or directory to audit")

    # Command 13: assay test (Automated Regression Test Suite Synthesizer)
    test_parser = subparsers.add_parser("test", help="Synthesize and verify standalone regression unit tests")
    test_parser.add_argument("--target", type=str, required=True, help="Target source file to generate tests for")
    test_parser.add_argument("--out", type=str, default=None, help="Output test file path")
    test_parser.add_argument("--provider", type=str, default="ollama", help="LLM provider")
    test_parser.add_argument("--model", type=str, default=None, help="Model ID (default: qwen2.5-coder:1.5b for ollama, claude-opus-5-6 for anthropic; required for openai/gemini/generic)")

    # Multi-LLM Consensus on synthesize
    syn_parser.add_argument("--consensus", action="store_true", help="Run Multi-LLM Compiler Arbiter across models")
    syn_parser.add_argument("--consensus-with", action="append", default=[], metavar="PROVIDER[:MODEL]",
                            help="Extra model to compare in --consensus, e.g. anthropic:claude-opus-5-6 (repeatable)")

    # Command 14: assay license (Cryptographic License Management)
    lic_parser = subparsers.add_parser("license", help="Manage the Assay license (activate, status, verify)")
    lic_sub = lic_parser.add_subparsers(dest="lic_action", help="License action")
    act_p = lic_sub.add_parser("activate", help="Activate a purchased license key")
    act_p.add_argument("key", type=str, help="License key")
    lic_sub.add_parser("status", help="Show active license status and features")
    ver_p = lic_sub.add_parser("verify", help="Verify any license key offline/online")
    ver_p.add_argument("key", type=str, help="License key to verify")

    # Command 15: assay roslyn (real C# compiler backend)
    ros_parser = subparsers.add_parser("roslyn", help="Build or inspect the Roslyn C# compiler backend")
    ros_sub = ros_parser.add_subparsers(dest="ros_action", help="Roslyn action")
    ros_build = ros_sub.add_parser("build", help="Build the Roslyn host into the user cache (needs .NET 8+ SDK)")
    ros_build.add_argument("--force", action="store_true", help="Rebuild even if a build already exists")
    ros_sub.add_parser("status", help="Show whether C# checks run on Roslyn or the pattern fallback")

    # Command 16: assay run-tests (the project's own tests, failures only)
    doc_parser = subparsers.add_parser("doctor", help="Show which checker runs for each language in a project and what to install")
    doc_parser.add_argument("path", nargs="?", default=".", help="Project folder (default: current folder)")
    doc_parser.add_argument("--all", action="store_true", help="Show every language, not only the ones found")
    doc_parser.add_argument("--json", action="store_true", help="Print the report as JSON")

    rt_parser = subparsers.add_parser("run-tests", help="Run the project's own tests (pytest/unittest, dotnet test, npm test) and show only the failures")
    rt_parser.add_argument("path", nargs="?", default=".", help="File or folder inside the project (default: current folder)")
    rt_parser.add_argument("-k", "--filter", dest="test_filter", default=None, help="Only these tests (pytest -k / dotnet --filter)")
    rt_parser.add_argument("--timeout", type=int, default=None, help="Seconds before the run is stopped (default 300)")
    rt_parser.add_argument("--framework", choices=["python", "dotnet", "npm"], default=None, help="Force a runner instead of detecting it")
    rt_parser.add_argument("--json", action="store_true", help="Print the result as JSON")

    args = parser.parse_args()

    if not args.command:
        run_check_cmd()
        return

    if args.command == "check":
        files = None
        if args.staged:
            from assay.cli.checker import staged_files
            files = staged_files(args.path)
            if files is None:
                print("[x] --staged needs a git repository.")
                sys.exit(2)
            if not files:
                print("[*] No staged files to check.")
                sys.exit(0)
        from assay.cli.checker import run_check
        from assay.core import report as report_mod
        from assay.core.policy import PolicyError
        import contextlib
        machine_to_stdout = args.format != "text" and args.output in (None, "-")
        try:
            # json/sarif on stdout: the progress lines go to stderr so stdout stays valid JSON.
            with contextlib.redirect_stdout(sys.stderr) if machine_to_stdout else contextlib.nullcontext():
                rep = run_check(args.path, verbose=args.verbose, files=files, policy_path=args.policy, fail_on=args.fail_on)
        except PolicyError as exc:
            print(f"[x] Policy error: {exc}")
            sys.exit(2)
        if args.format == "json":
            report_mod.write(report_mod.to_json(rep), args.output)
        elif args.format == "sarif":
            report_mod.write(report_mod.to_sarif(rep), args.output)
        if args.audit:
            audit = report_mod.to_audit(rep)
            report_mod.write(report_mod.to_markdown(audit) if args.audit.lower().endswith(".md") else audit, args.audit)
            print(f"[*] Audit written: {args.audit}", file=sys.stderr if machine_to_stdout else sys.stdout)
        sys.exit(0 if rep.passed else 1)

    elif args.command == "lsp":
        from assay.core.license_manager import AssayLicenseManager
        if not AssayLicenseManager.has_pro_access():
            _license_required("The Assay LSP server", "Pro")
            sys.exit(1)
        from assay.cli.lsp_server import run_lsp_server
        run_lsp_server()

    elif args.command == "pr-bot":
        from assay.core.license_manager import AssayLicenseManager
        if not AssayLicenseManager.has_team_access():
            _license_required("The PR bot", "Team")
            sys.exit(1)
        from assay.cli.pr_bot import run_pr_bot
        sys.exit(run_pr_bot())

    elif args.command == "dataset":
        collector = AssayDatasetCollector()
        if args.ds_action == "stats" or not args.ds_action:
            stats = collector.get_statistics()
            print("\n📊 ASSAY FINE-TUNING DATASET STATISTICS")
            print("========================================")
            print(f"[*] Total Logged Correction Pairs: {stats['total_samples']}")
            print(f"[*] File Size: {stats['file_size_kb']} KB")
            print("[*] Languages Breakdown:")
            for l, c in stats.get("languages", {}).items():
                print(f"    - {l}: {c} sample(s)")
            print("")
            sys.exit(0)
        elif args.ds_action == "export":
            count = collector.export_dataset(output_path=args.out, export_format=args.format)
            print(f"[✔] Successfully exported {count} self-correction samples to '{args.out}' in [{args.format.upper()}] format.")
            sys.exit(0)

    elif args.command == "install-hooks":
        from assay.core.license_manager import AssayLicenseManager
        if not AssayLicenseManager.has_pro_access():
            _license_required("The pre-commit hook", "Pro")
            sys.exit(1)
        git_dir = os.path.join(os.getcwd(), ".git")
        if not os.path.exists(git_dir):
            print("[!] Error: No .git directory found in current path.")
            sys.exit(1)
        hooks_dir = os.path.join(git_dir, "hooks")
        os.makedirs(hooks_dir, exist_ok=True)
        hook_path = os.path.join(hooks_dir, "pre-commit")
        py_bin = sys.executable.replace("\\", "/")
        hook_content = (
            "#!/bin/sh\n"
            "# Softably Assay pre-commit hook\n"
            f'"{py_bin}" -m assay.cli.main check --staged .\n'
            "if [ $? -ne 0 ]; then\n"
            "    echo '✘ Assay check failed: commit blocked.'\n"
            "    exit 1\n"
            "fi\n"
        )
        with open(hook_path, "w", encoding="utf-8") as f:
            f.write(hook_content)
        try:
            os.chmod(hook_path, 0o755)
        except Exception:
            pass
        print(f"[✔] Installed Git pre-commit hook: {hook_path}")
        sys.exit(0)

    elif args.command == "init":
        config_path = os.path.join(os.getcwd(), ".assayrc.json")
        default_config = {
            "version": "1.0",
            "provider": "ollama",
            "model": "qwen2.5-coder:1.5b",
            "maxRetries": 5,
            "security": {
                "blockSecrets": True,
                "blockDangerousEval": True,
                "blockSqlInjection": True
            },
            "sandbox": {
                "enabled": True,
                "timeoutSeconds": 3.0
            }
        }
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(default_config, f, indent=2)
        print(f"[✔] Created Assay configuration file: {config_path}")
        sys.exit(0)

    elif args.command == "undo":
        manager = AssaySnapshotManager()
        success, msg = manager.revert_last_snapshot()
        if success:
            print(f"[✔] {msg}")
            sys.exit(0)
        else:
            print(f"[✘] {msg}")
            sys.exit(1)

    elif args.command == "snapshots":
        manager = AssaySnapshotManager()
        if args.clear:
            manager.clear_snapshots()
            print("[✔] Cleared all atomic snapshots.")
            sys.exit(0)
        snaps = manager.list_snapshots()
        print(f"\n📸 ASSAY SNAPSHOTS ({len(snaps)} total)")
        print("========================================")
        if not snaps:
            print("  (No snapshots recorded yet. Snapshots are created automatically before file mutations)")
        for s in snaps[:15]:
            import datetime
            dt = datetime.datetime.fromtimestamp(s["timestamp"]).strftime("%Y-%m-%d %H:%M:%S")
            print(f"  • [{s['snapshot_id']}] {dt} - {s['relative_path']} ({s['description']})")
        print("")
        sys.exit(0)

    elif args.command == "graph":
        graph = AssayDependencyGraph(root_dir=args.path)
        if args.impact:
            impacted = graph.analyze_impact(args.impact)
            print(f"\n💥 ASSAY BLAST-RADIUS IMPACT ANALYSIS for [{args.impact}]")
            print("=========================================================")
            if not impacted:
                print(f"[✔] Isolated module: No upstream files depend on '{args.impact}'. Safe to refactor!")
            else:
                print(f"[!] Warning: Modifying '{args.impact}' affects {len(impacted)} upstream file(s):")
                for f in impacted:
                    print(f"    └── ⚠️  {f}")
            print("")
        else:
            print(graph.render_ascii_graph())
        sys.exit(0)

    elif args.command == "audit":
        auditor = AssayPerformanceAuditor()
        if os.path.isfile(args.path):
            issues = auditor.audit_file(args.path)
        else:
            issues = auditor.audit_workspace(args.path)

        print(f"\n🔍 ASSAY CODE HEALTH & PERFORMANCE AUDIT: [{args.path}]")
        print("=========================================================")
        if not issues:
            print("[✔] 100% Clean! No O(N^2) loops, N+1 queries, async blocking calls, or SQL leaks found.")
        else:
            crit_count = sum(1 for i in issues if i.severity == "CRITICAL")
            perf_count = sum(1 for i in issues if i.severity == "PERF")
            warn_count = sum(1 for i in issues if i.severity == "WARNING")
            print(f"[*] Found {len(issues)} issue(s) ({crit_count} Critical, {perf_count} Performance, {warn_count} Warnings):\n")
            for i in issues:
                icon = "🔥" if i.severity == "CRITICAL" else "⚡" if i.severity == "PERF" else "⚠️"
                print(f"{icon} [{i.rule_code}] {i.severity}: {i.title}")
                print(f"   Location: {i.file_path}:{i.line_number}:{i.column}")
                print(f"   Smell: {i.description}")
                print(f"   Fix: {i.suggested_fix}\n")
        sys.exit(0)

    elif args.command == "roslyn":
        sys.exit(run_roslyn_cmd(args))

    elif args.command == "doctor":
        from assay.cli.doctor import run_doctor
        sys.exit(run_doctor(args.path, all_languages=args.all, as_json=args.json))

    elif args.command == "run-tests":
        from assay.core.test_runner import format_report, run_tests
        run = run_tests(args.path, test_filter=args.test_filter, timeout=args.timeout, framework=args.framework)
        if args.json:
            print(json.dumps(run.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(format_report(run))
        sys.exit(0 if run.ok else 1)

    elif args.command == "license":
        from assay.core.license_manager import AssayLicenseManager
        if args.lic_action == "activate":
            res = AssayLicenseManager.activate(args.key)
            if res.get("valid"):
                print("\n[✔] ASSAY LICENSE ACTIVATED SUCCESSFULLY!")
                print("==========================================")
                print(f"[*] Tier:         {res.get('tier')}")
                print(f"[*] Expires At:   {res.get('expires_at')}")
                print(f"[*] Key:          {args.key}")
                print(f"[*] Saved To:     {res.get('saved_to')}")
                print("[*] Active Features:")
                for feat in res.get("features", []):
                    print(f"    ✔ {feat}")
                print("")
                sys.exit(0)
            else:
                print(f"\n[✘] LICENSE ACTIVATION FAILED: {res.get('message', 'Invalid key')}\n")
                sys.exit(1)

        elif args.lic_action == "status" or not args.lic_action:
            lic = AssayLicenseManager.get_active_license()
            if not lic:
                print("\n[!] No active Assay license found on this machine.")
                print("    Run 'assay license activate <KEY>' or acquire one at https://ai.softably.tech\n")
                sys.exit(1)
            print("\n🛡️ ASSAY LICENSE STATUS")
            print("================================")
            print(f"[*] Tier:         {lic.get('tier')} (Active)")
            print(f"[*] License Key:  {lic.get('license_key')}")
            print(f"[*] Expires At:   {lic.get('expires_at')}")
            print("[*] Unlocked Capabilities:")
            for feat in lic.get("features", []):
                print(f"    ✔ {feat}")
            print("")
            sys.exit(0)

        elif args.lic_action == "verify":
            res = AssayLicenseManager.verify_offline(args.key)
            if res.get("valid"):
                print(f"\n[✔] VALID: {res.get('tier')} license (Expires: {res.get('expires_at')})")
                print(f"[*] {res.get('message')}\n")
                sys.exit(0)
            else:
                print(f"\n[✘] INVALID LICENSE: {res.get('message')}\n")
                sys.exit(1)

    elif args.command == "test":
        provider = get_provider(args.provider, model_name=args.model)
        test_synth = AssayTestSynthesizer(provider=provider)
        print(f"[*] Synthesizing standalone regression unit test suite for: {args.target}...")
        ok, out_path, summary = test_synth.generate_standalone_test_file(args.target, output_test_path=args.out)
        if ok:
            print(f"[✔] {summary}")
            sys.exit(0)
        else:
            print(f"[✘] {summary}")
            sys.exit(1)

    elif args.command == "serve":
        try:
            from server import run_server
        except ImportError:
            print(
                "[!] 'assay serve' is not available in this release: the API server module is not included.\n"
                "    Use 'assay check', 'assay lsp' or the VS Code extension instead.",
                file=sys.stderr,
            )
            sys.exit(2)
        print(f"[*] Starting Assay local API server on port {args.port}...")
        run_server(port=args.port)

    elif args.command == "synthesize":
        render_banner()
        config = AssayConfig(
            max_retries=args.max_retries,
            default_provider=args.provider,
            default_model=args.model,
            target_language=args.language,
            output_path=args.output
        )

        kwargs = {}
        if args.base_url:
            kwargs["base_url"] = args.base_url

        provider = get_provider(args.provider, model_name=args.model, **kwargs)

        if args.consensus:
            print("\n⚖️ Running Assay multi-model consensus across models...")
            if not args.consensus_with:
                print("[x] --consensus needs at least one other model: --consensus-with PROVIDER[:MODEL]")
                sys.exit(2)
            others = []
            for spec in args.consensus_with:
                prov_name, _, prov_model = spec.partition(":")
                others.append(get_provider(prov_name, model_name=prov_model or None))
            arbiter = AssayConsensusArbiter(providers=[provider] + others)
            decision = arbiter.evaluate_candidates(args.prompt, language=args.language)
            print(f"[*] {decision.consensus_summary}")
            for ev in decision.evaluations:
                print(f"    - {ev.provider_name}: Score {ev.fitness_score:.1f} ({ev.reason})")

        generator = AssayCodeGenerator(provider)

        def status_cb(attempt, file_name, comp_res):
            print_iteration_status(attempt, file_name, comp_res, config.max_retries)

        import contextlib
        verifier_ctx = contextlib.nullcontext()
        if args.test_project:
            if not args.output:
                print("[x] --test-project needs --output: the file the tests import.")
                sys.exit(2)
            from assay.core.test_feedback import ProjectTestVerifier
            if os.path.exists(args.output):
                snap_id = AssaySnapshotManager().take_snapshot(args.output, description=f"AI Synthesis: {args.prompt[:30]}")
                print(f"[*] Created safety snapshot [{snap_id}]. Run 'assay undo' to revert anytime.")
                args.output_snapshotted = True
            verifier_ctx = ProjectTestVerifier(args.test_project, args.output, test_filter=args.test_filter, log=print)

        with verifier_ctx as verifier:
            loop = AssayDeterminismLoop(generator=generator, config=config, status_callback=status_cb,
                                        test_verifier=verifier)
            try:
                result = loop.execute(args.prompt, target_language=args.language)
            except RuntimeError as exc:  # e.g. no tests found in --test-project
                print(f"[x] {exc}")
                sys.exit(2)

        if result.is_success and result.final_code:
            print_final_safe_output(
                code=result.final_code,
                language=result.language,
                file_name=result.file_name,
                total_attempts=result.total_attempts,
                duration_ms=result.total_duration_ms
            )

            # Auto-Synthesize Unit Tests if requested
            if args.with_tests:
                print("\n🧪 Synthesizing and running automated unit tests in sandbox...")
                test_synth = AssayTestSynthesizer(provider=provider)
                test_res = test_synth.generate_and_verify(result.final_code, language=result.language)
                print(f"[*] {test_res.summary}")

            if args.output:
                if os.path.exists(args.output) and not getattr(args, "output_snapshotted", False):
                    snap_mgr = AssaySnapshotManager()
                    snap_id = snap_mgr.take_snapshot(args.output, description=f"AI Synthesis: {args.prompt[:30]}")
                    print(f"[*] Created safety snapshot [{snap_id}]. Run 'assay undo' to revert anytime.")
                with open(args.output, "w", encoding="utf-8") as f:
                    f.write(result.final_code)
                print(f"[✔] Saved to: {os.path.abspath(args.output)}")
            sys.exit(0)
        else:
            print("\n[✘] Assay blocked this code: it still fails the checks.")
            print(f"Reason: {result.failure_reason}")
            sys.exit(1)


if __name__ == "__main__":
    main()

