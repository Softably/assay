#!/usr/bin/env python3
"""Softably Assay benchmark: does Assay catch the mistakes that AI-written code really makes?

For every (model, task):
  1. The model writes one file of a small existing project (fixture), from a written spec.
  2. Assay checks the project with that file in place (A0).
  3. Hidden tests the model never saw run against it (T0).
  4. If Assay reported errors, the model gets only those errors back and rewrites the file, up to
     --repairs times. The final file is tested again (T_final).

Usage:
  python -m benchmarks.run --provider reference            # validate the hidden tests
  python -m benchmarks.run --provider ollama --model qwen2.5-coder:7b
  python -m benchmarks.run --provider gemini --model gemini-3.8-flash --rpm 8

Model replies are cached in benchmarks/results/cache, so re-running only re-scores.
Gemini reads its key from %USERPROFILE%/.assay/gemini_api_key.txt (or GEMINI_API_KEY); it is never printed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO))

from benchmarks.task import Task  # noqa: E402
from benchmarks.tasks_cs import TASKS as CS_TASKS  # noqa: E402
from benchmarks.tasks_py import TASKS as PY_TASKS  # noqa: E402

FIXTURES = HERE / "fixtures"
RESULTS = HERE / "results"
CACHE = RESULTS / "cache"
TOOLS = Path(os.environ.get("ASSAY_BENCH_TOOLS", Path(tempfile.gettempdir()) / "assay-tools"))
TEST_PYTHON = os.environ.get("ASSAY_BENCH_TEST_PYTHON") or str(TOOLS / "py" / "Scripts" / "python.exe")
ALL_TASKS = CS_TASKS + PY_TASKS

SYSTEM = (
    "You are a senior software engineer adding one file to an existing project. "
    "Use only the types and members that the project's files define, plus the standard library. "
    "Reply with the complete content of the requested file in one fenced code block and nothing else."
)


# --------------------------------------------------------------------------------------------- prompts
def fixture_dir(task: Task) -> Path:
    return FIXTURES / ("shop_cs" if task.lang == "csharp" else "shop_py")


def project_files(task: Task) -> list[tuple[str, str]]:
    root = fixture_dir(task)
    files = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in (".cs", ".csproj", ".py", ".toml"):
            files.append((p.relative_to(root).as_posix(), p.read_text(encoding="utf-8")))
    return files


def first_prompt(task: Task) -> str:
    fence = "csharp" if task.lang == "csharp" else "python"
    parts = ["The project contains these files:\n"]
    for rel, text in project_files(task):
        lang = "xml" if rel.endswith(".csproj") else ("toml" if rel.endswith(".toml") else fence)
        parts.append(f"--- {rel}\n```{lang}\n{text.rstrip()}\n```\n")
    parts.append(f"Task: create the new file `{task.target}`.\n\n{task.spec}\n")
    parts.append(f"Reply with the full content of `{task.target}` in one ```{fence} block.")
    return "\n".join(parts)


def repair_prompt(task: Task, code: str, diagnostics: list[dict]) -> str:
    fence = "csharp" if task.lang == "csharp" else "python"
    lines = "\n".join(f"- line {d['line']}: {d['code']}: {d['message']}" for d in diagnostics)
    return (first_prompt(task)
            + f"\n\nYour previous version of `{task.target}` was:\n```{fence}\n{code}\n```\n"
            + f"A static checker reported these errors in it:\n{lines}\n\n"
            + f"Fix them and reply with the full corrected `{task.target}` in one ```{fence} block.")


def extract_code(reply: str, lang: str) -> str:
    blocks = re.findall(r"```[ \t]*([\w#+-]*)[^\n]*\n(.*?)```", reply, re.S)
    if not blocks:
        return reply.strip() + "\n"
    want = {"csharp": ("csharp", "cs", "c#"), "python": ("python", "py")}[lang]
    tagged = [b for tag, b in blocks if tag.lower() in want]
    return max(tagged or [b for _, b in blocks], key=len).rstrip() + "\n"


# --------------------------------------------------------------------------------------------- providers
class Provider:
    name = "base"
    def generate(self, system: str, prompt: str, task: Task) -> tuple[str, dict]:
        raise NotImplementedError


class ReferenceProvider(Provider):
    """Returns the known-good solution: every task must then pass Assay and the hidden tests."""
    name = "reference"
    def generate(self, system, prompt, task):
        return f"```\n{task.reference}\n```", {}


class OllamaProvider(Provider):
    def __init__(self, model: str, host: str = "http://localhost:11434"):
        self.model, self.host, self.name = model, host, f"ollama:{model}"

    def generate(self, system, prompt, task):
        r = requests.post(f"{self.host}/api/chat", timeout=900, json={
            "model": self.model, "stream": False,
            "options": {"num_ctx": 16384, "temperature": 0.2},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        r.raise_for_status()
        d = r.json()
        return d["message"]["content"], {"input_tokens": d.get("prompt_eval_count", 0), "output_tokens": d.get("eval_count", 0)}


def read_secret(env: str, filename: str) -> str:
    value = os.environ.get(env, "").strip()
    if not value:
        path = Path.home() / ".assay" / filename
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
    if not value:
        sys.exit(f"No key: set {env} or write it to ~/.assay/{filename}")
    return value


class GeminiProvider(Provider):
    def __init__(self, model: str, rpm: float):
        self.model, self.name = model, f"gemini:{model}"
        self.key = read_secret("GEMINI_API_KEY", "gemini_api_key.txt")
        self.min_gap = 60.0 / rpm if rpm > 0 else 0.0
        self.last = 0.0

    def generate(self, system, prompt, task):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}]}
        for attempt in range(8):
            wait = self.min_gap - (time.monotonic() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            try:
                r = requests.post(url, json=body, timeout=600,
                                  headers={"x-goog-api-key": self.key, "Content-Type": "application/json"})
            except requests.RequestException as e:
                print(f"    network error ({type(e).__name__}), retrying", flush=True)
                time.sleep(15)
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                delay = 20 * (attempt + 1)
                m = re.search(r'"retryDelay":\s*"(\d+)', r.text)
                if m:
                    delay = int(m.group(1)) + 2
                if r.status_code == 429 and "PerDay" in r.text:
                    raise RuntimeError("Gemini daily quota reached")
                print(f"    HTTP {r.status_code}, waiting {delay}s", flush=True)
                time.sleep(delay)
                continue
            if r.status_code != 200:
                try:
                    msg = r.json().get("error", {}).get("message", "")
                except ValueError:
                    msg = r.text[:300]
                raise RuntimeError(f"Gemini HTTP {r.status_code}: {msg}")
            d = r.json()
            cand = (d.get("candidates") or [{}])[0]
            text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []) if not p.get("thought"))
            u = d.get("usageMetadata", {})
            usage = {"input_tokens": u.get("promptTokenCount", 0), "output_tokens": u.get("candidatesTokenCount", 0),
                     "thinking_tokens": u.get("thoughtsTokenCount", 0), "finish_reason": cand.get("finishReason")}
            return text, usage
        raise RuntimeError("Gemini: too many retries")


def cached_generate(provider: Provider, task: Task, prompt: str, round_no: int) -> tuple[str, dict]:
    if isinstance(provider, ReferenceProvider):
        return provider.generate(SYSTEM, prompt, task)
    key = hashlib.sha256(f"{provider.name}\n{SYSTEM}\n{prompt}".encode()).hexdigest()[:20]
    path = CACHE / provider.name.replace(":", "_").replace("/", "_") / f"{task.id}.r{round_no}.{key}.json"
    if path.is_file():
        d = json.loads(path.read_text(encoding="utf-8"))
        return d["reply"], d["usage"]
    t0 = time.perf_counter()
    reply, usage = provider.generate(SYSTEM, prompt, task)
    usage["seconds"] = round(time.perf_counter() - t0, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task": task.id, "round": round_no, "reply": reply, "usage": usage}, indent=1), encoding="utf-8")
    return reply, usage


# --------------------------------------------------------------------------------------------- checking
def tool_env() -> dict:
    env = dict(os.environ)
    extra = [str(TOOLS / "py" / "Scripts")]
    env["PATH"] = os.pathsep.join([env.get("PATH", "")] + extra)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def workspace(task: Task, code: str) -> Path:
    root = Path(tempfile.mkdtemp(prefix=f"assaybench-{task.id}-"))
    shutil.copytree(fixture_dir(task), root, dirs_exist_ok=True)
    target = root / task.target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code, encoding="utf-8")
    return root


def assay_check(task: Task, root: Path) -> dict:
    out = root.parent / f"{root.name}.assay.json"
    t0 = time.perf_counter()
    subprocess.run([sys.executable, "-m", "assay.cli.main", "check", str(root), "--format", "json", "-o", str(out)],
                   cwd=str(REPO), env=tool_env(), capture_output=True, timeout=600)
    seconds = time.perf_counter() - t0
    try:
        report = json.loads(out.read_text(encoding="utf-8"))
    finally:
        out.unlink(missing_ok=True)
    diags, engines, other_errors = [], set(), 0
    for f in report.get("files", []):
        if f["file"].replace("\\", "/") == task.target:
            diags = f["diagnostics"]
            engines.add(f.get("engine"))
        else:
            other_errors += f.get("errors", 0)
    errors = [d for d in diags if str(d.get("severity", "")).lower() == "error"]
    warnings = [d for d in diags if str(d.get("severity", "")).lower() == "warning"]
    return {"errors": errors, "warnings": warnings, "engine": ",".join(sorted(e for e in engines if e)),
            "other_file_errors": other_errors, "seconds": round(seconds, 1)}


def run_tests(task: Task, root: Path) -> dict:
    t0 = time.perf_counter()
    if task.lang == "csharp":
        kit = FIXTURES / "shop_cs_kit"
        shutil.copy(kit / "TestKit.cs", root / "TestKit.cs")
        shutil.copy(kit / "Program.cs", root / "Program.cs")
        (root / "Tests.cs").write_text(task.tests, encoding="utf-8")
        b = subprocess.run(["dotnet", "build", "-nologo", "-v", "q", "-clp:ErrorsOnly", "-p:TreatWarningsAsErrors=false"],
                           cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, env={**os.environ, "DOTNET_CLI_UI_LANGUAGE": "en"})
        if b.returncode != 0:
            errs = sorted(set(re.findall(r"error (CS\d+)", b.stdout)))
            return {"passed": False, "stage": "build", "detail": " ".join(errs) or b.stdout[-400:], "seconds": round(time.perf_counter() - t0, 1)}
        exe = next((root / "bin").rglob("Shop.dll"))
        r = subprocess.run(["dotnet", str(exe)], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        fails = [l for l in r.stdout.splitlines() if l.startswith(("FAIL", "CRASH", "  wrong"))]
        return {"passed": r.returncode == 0, "stage": "run", "detail": "; ".join(fails)[:600], "seconds": round(time.perf_counter() - t0, 1)}
    (root / "test_task.py").write_text(task.tests, encoding="utf-8")
    r = subprocess.run([TEST_PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_task.py"],
                       cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, env={**tool_env(), "PYTHONDONTWRITEBYTECODE": "1"})
    fails = [l for l in r.stdout.splitlines() if l.startswith(("FAILED", "ERROR"))]
    return {"passed": r.returncode == 0, "stage": "pytest", "detail": "; ".join(fails)[:600], "seconds": round(time.perf_counter() - t0, 1)}


def evaluate(task: Task, code: str) -> tuple[dict, dict]:
    root = workspace(task, code)
    try:
        return assay_check(task, root), run_tests(task, root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


# --------------------------------------------------------------------------------------------- main loop
def run_task(provider: Provider, task: Task, repairs: int) -> dict:
    usage_total: dict = {}
    def add(u):
        for k, v in u.items():
            if isinstance(v, (int, float)):
                usage_total[k] = usage_total.get(k, 0) + v

    prompt = first_prompt(task)
    reply, u = cached_generate(provider, task, prompt, 0)
    add(u)
    code = extract_code(reply, task.lang)
    a0, t0 = evaluate(task, code)
    rec = {"model": provider.name, "task": task.id, "lang": task.lang,
           "assay0": {"errors": len(a0["errors"]), "warnings": len(a0["warnings"]), "engine": a0["engine"],
                      "codes": sorted({d["code"] for d in a0["errors"]}), "seconds": a0["seconds"],
                      "other_file_errors": a0["other_file_errors"]},
           "tests0": t0, "rounds": 0}
    a, t = a0, t0
    for n in range(1, repairs + 1):
        if not a["errors"]:
            break
        reply, u = cached_generate(provider, task, repair_prompt(task, code, a["errors"]), n)
        add(u)
        code = extract_code(reply, task.lang)
        a, t = evaluate(task, code)
        rec["rounds"] = n
    rec["assay_final"] = {"errors": len(a["errors"]), "codes": sorted({d["code"] for d in a["errors"]})}
    rec["tests_final"] = t
    rec["usage"] = usage_total
    return rec


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", required=True, choices=["reference", "ollama", "gemini"])
    ap.add_argument("--model", default="")
    ap.add_argument("--tasks", default="", help="comma-separated task ids or prefixes (default: all)")
    ap.add_argument("--repairs", type=int, default=2)
    ap.add_argument("--rpm", type=float, default=8.0, help="Gemini requests per minute")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    if args.provider == "reference":
        provider: Provider = ReferenceProvider()
    elif args.provider == "ollama":
        provider = OllamaProvider(args.model or "qwen2.5-coder:7b")
    else:
        if not args.model:
            sys.exit("--model is required for gemini")
        provider = GeminiProvider(args.model, args.rpm)

    tasks = ALL_TASKS
    if args.tasks:
        wanted = [w.strip() for w in args.tasks.split(",") if w.strip()]
        tasks = [t for t in ALL_TASKS if any(t.id.startswith(w) for w in wanted)]

    RESULTS.mkdir(parents=True, exist_ok=True)
    out = Path(args.out) if args.out else RESULTS / f"{provider.name.replace(':', '_').replace('/', '_')}.jsonl"
    done = {}
    if out.is_file():
        for line in out.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            done[r["task"]] = r
    print(f"{provider.name}: {len(tasks)} tasks -> {out}", flush=True)
    for i, task in enumerate(tasks, 1):
        try:
            rec = run_task(provider, task, args.repairs)
        except RuntimeError as e:
            print(f"[{i}/{len(tasks)}] {task.id}: STOPPED ({e})", flush=True)
            break
        done[task.id] = rec
        out.write_text("".join(json.dumps(done[k]) + "\n" for k in sorted(done)), encoding="utf-8")
        a0, t0, tf = rec["assay0"], rec["tests0"], rec["tests_final"]
        line = (f"[{i}/{len(tasks)}] {task.id}: assay={a0['errors']}err/{a0['warnings']}warn "
                f"{','.join(a0['codes'])[:60]} | tests0={'PASS' if t0['passed'] else 'FAIL'}")
        if rec["rounds"]:
            line += f" | repairs={rec['rounds']} final={'PASS' if tf['passed'] else 'FAIL'}"
        if not t0["passed"]:
            line += " :: " + t0["detail"][:160]
        print(line, flush=True)


if __name__ == "__main__":
    main()
