"""
Astrix AI - Roslyn host client

Builds, locates and talks to the Astrix Roslyn host (astrix/compiler/roslyn_host), a small
.NET console app that compiles C# in memory with the real Roslyn compiler and returns
diagnostics as JSON lines over stdio.

Lookup order for the host assembly:
  1. ASTRIX_ROSLYN_HOST         explicit path to Astrix.Roslyn.dll
  2. <cache>/<source-hash>/bin  built by `astrix roslyn build`
     (<cache> = ASTRIX_ROSLYN_HOME or ~/.astrix/roslyn)

One host process is kept alive per Python process and reused for every request, so only the
first check pays the .NET start-up and reference loading cost.
"""

from astrix.env import env as assay_env
import atexit
import hashlib
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

HOST_SOURCE_DIR = Path(__file__).resolve().parent / "roslyn_host"
HOST_SOURCE_FILES = ("Astrix.Roslyn.csproj", "Program.cs")
HOST_ASSEMBLY = "Astrix.Roslyn.dll"

# The first request loads ~160 framework reference assemblies; later requests are fast.
FIRST_REQUEST_TIMEOUT_S = 60.0
REQUEST_TIMEOUT_S = 20.0
BUILD_TIMEOUT_S = 600.0


class RoslynUnavailableError(RuntimeError):
    """The Roslyn host cannot be started (no dotnet, not built, or crashed)."""


def find_dotnet() -> Optional[str]:
    explicit = assay_env("DOTNET")
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    found = shutil.which("dotnet")
    if found:
        return found
    root = os.environ.get("DOTNET_ROOT")
    if root:
        candidate = os.path.join(root, "dotnet.exe" if os.name == "nt" else "dotnet")
        if os.path.isfile(candidate):
            return candidate
    return None


def _source_hash() -> str:
    digest = hashlib.sha256()
    for name in HOST_SOURCE_FILES:
        digest.update(name.encode("utf-8"))
        digest.update((HOST_SOURCE_DIR / name).read_bytes())
    return digest.hexdigest()[:16]


def cache_root() -> Path:
    configured = assay_env("ROSLYN_HOME")
    return Path(configured) if configured else Path.home() / ".astrix" / "roslyn"


def built_host_path() -> Path:
    return cache_root() / _source_hash() / "bin" / HOST_ASSEMBLY


def locate_host() -> Optional[Path]:
    explicit = assay_env("ROSLYN_HOST")
    if explicit:
        path = Path(explicit)
        return path if path.is_file() else None
    path = built_host_path()
    return path if path.is_file() else None


def build_host(force: bool = False, log=None) -> Path:
    """
    Builds the Roslyn host into the user cache with `dotnet build`. Needs the .NET 8+ SDK and,
    on the first build, NuGet access to restore Microsoft.CodeAnalysis.CSharp.
    The package directory is never written to; sources are copied to the cache first.
    """
    target = built_host_path()
    if target.is_file() and not force:
        return target

    dotnet = find_dotnet()
    if not dotnet:
        raise RoslynUnavailableError(
            "The 'dotnet' command was not found. Install the .NET 8 SDK (https://dot.net) "
            "or set ASTRIX_DOTNET to the dotnet executable."
        )

    build_dir = target.parent.parent
    build_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="src-", dir=build_dir) as src:
        for name in HOST_SOURCE_FILES:
            shutil.copyfile(HOST_SOURCE_DIR / name, os.path.join(src, name))
        out_dir = str(target.parent)
        cmd = [dotnet, "build", src, "-c", "Release", "-o", out_dir, "-nologo", "-v", "quiet"]
        if log:
            log(f"Running: {' '.join(cmd)}")
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=BUILD_TIMEOUT_S, env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"},
        )
    if proc.returncode != 0 or not target.is_file():
        tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-20:])
        raise RoslynUnavailableError(f"Building the Roslyn host failed (exit {proc.returncode}):\n{tail}")
    return target


class RoslynHost:
    """A long-running Astrix.Roslyn --server process, shared by the whole Python process."""

    _shared: Optional["RoslynHost"] = None
    _shared_lock = threading.Lock()

    def __init__(self, host_path: Path, dotnet: str):
        self.host_path = host_path
        self.dotnet = dotnet
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self._next_id = 0
        self._warm = False

    @classmethod
    def shared(cls) -> "RoslynHost":
        with cls._shared_lock:
            if cls._shared is None:
                dotnet = find_dotnet()
                if not dotnet:
                    raise RoslynUnavailableError("The 'dotnet' command was not found (.NET 8+ runtime required).")
                host = locate_host()
                if not host:
                    raise RoslynUnavailableError(
                        "The Astrix Roslyn host is not built yet. Run 'astrix roslyn build' once."
                    )
                cls._shared = cls(host, dotnet)
                atexit.register(cls._shared.close)
            return cls._shared

    @classmethod
    def reset_shared(cls) -> None:
        with cls._shared_lock:
            if cls._shared is not None:
                cls._shared.close()
            cls._shared = None

    def _start(self) -> None:
        self._lines = queue.Queue()
        self._warm = False
        try:
            self._proc = subprocess.Popen(
                [self.dotnet, str(self.host_path), "--server"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            self._proc = None
            raise RoslynUnavailableError(f"Could not start the Roslyn host: {exc}") from exc

        proc, lines = self._proc, self._lines

        def pump() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                lines.put(raw.decode("utf-8", errors="replace"))
            lines.put(None)

        threading.Thread(target=pump, name="astrix-roslyn-stdout", daemon=True).start()

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

    def request(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for attempt in (1, 2):
                if self._proc is None or self._proc.poll() is not None:
                    self._start()
                try:
                    return self._roundtrip(payload)
                except RoslynUnavailableError:
                    self.close()
                    if attempt == 2:
                        raise
            raise RoslynUnavailableError("unreachable")

    def _roundtrip(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        assert self._proc is not None and self._proc.stdin is not None
        self._next_id += 1
        req_id = self._next_id
        line = json.dumps({**payload, "id": req_id}, ensure_ascii=False) + "\n"
        try:
            self._proc.stdin.write(line.encode("utf-8"))
            self._proc.stdin.flush()
        except OSError as exc:
            raise RoslynUnavailableError(f"Roslyn host pipe closed: {exc}") from exc

        timeout = REQUEST_TIMEOUT_S if self._warm else FIRST_REQUEST_TIMEOUT_S
        while True:
            try:
                raw = self._lines.get(timeout=timeout)
            except queue.Empty:
                raise RoslynUnavailableError(f"Roslyn host did not answer within {timeout:.0f}s.")
            if raw is None:
                raise RoslynUnavailableError("Roslyn host exited unexpectedly.")
            try:
                response = json.loads(raw)
            except json.JSONDecodeError:
                continue  # ignore stray output
            if response.get("id") == req_id:
                self._warm = True
                return response

    def ping(self) -> Dict[str, Any]:
        return self.request({"cmd": "ping"})

    def analyze(self, code: str, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.request({"code": code, "options": options or {}})


def default_options() -> Dict[str, Any]:
    """Compilation options from the environment (all optional)."""
    refs: List[str] = [p for p in assay_env("CSHARP_REFERENCES", "").split(os.pathsep) if p.strip()]
    return {
        "implicitUsings": assay_env("CSHARP_IMPLICIT_USINGS", "0").lower() in ("1", "true", "yes"),
        "nullable": assay_env("CSHARP_NULLABLE", "enable"),
        "aspNetCore": assay_env("CSHARP_ASPNETCORE", "1").lower() not in ("0", "false", "no"),
        "references": refs,
    }
