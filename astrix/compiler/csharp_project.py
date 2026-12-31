"""
Softably Assay - C# project context

Finds the .csproj a C# file belongs to and turns it into Roslyn host options, so the file is
compiled the way `dotnet build` would compile it instead of on its own:

  * the project's other .cs files (and those of referenced projects) are compiled alongside it,
    so types declared in other files resolve;
  * NuGet package assemblies come from obj/project.assets.json (written by `dotnet restore`);
  * ImplicitUsings, <Using> items, Nullable, LangVersion, AllowUnsafeBlocks, DefineConstants,
    OutputType and the SDK (Web, Worker, Razor) are taken from the project and Directory.Build.props.

When the project has not been restored yet, `dotnet restore` is run once (ASSAY_CSHARP_RESTORE:
auto = restore when assets are missing (default), never = do not run it). Without assets the
file is still compiled with the project sources, and a warning says package types may be missing.

ASSAY_CSHARP_PROJECT=0 turns project mode off (every file is compiled on its own, as before).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from astrix.env import env as assay_env

MAX_PARENT_LEVELS = 12
MAX_SOURCES = 5000
RESTORE_TIMEOUT_S = 180.0
SKIP_DIRS = {"bin", "obj", ".git", ".vs", "node_modules", "packages", "TestResults"}

# What the .NET SDK adds with <ImplicitUsings>enable</ImplicitUsings>.
IMPLICIT_USINGS_BASE = [
    "System", "System.Collections.Generic", "System.IO", "System.Linq", "System.Net.Http",
    "System.Threading", "System.Threading.Tasks",
]
IMPLICIT_USINGS_WEB = [
    "System.Net.Http.Json", "Microsoft.AspNetCore.Builder", "Microsoft.AspNetCore.Hosting",
    "Microsoft.AspNetCore.Http", "Microsoft.AspNetCore.Routing", "Microsoft.Extensions.Configuration",
    "Microsoft.Extensions.DependencyInjection", "Microsoft.Extensions.Hosting", "Microsoft.Extensions.Logging",
]
IMPLICIT_USINGS_WORKER = [
    "Microsoft.Extensions.Configuration", "Microsoft.Extensions.DependencyInjection",
    "Microsoft.Extensions.Hosting", "Microsoft.Extensions.Logging",
]


@dataclass
class ProjectContext:
    project_path: Path
    sources: List[str] = field(default_factory=list)
    references: List[str] = field(default_factory=list)
    global_usings: List[str] = field(default_factory=list)
    defines: List[str] = field(default_factory=list)
    nullable: str = "disable"
    lang_version: Optional[str] = None
    allow_unsafe: bool = False
    output_kind: str = "library"
    asp_net_core: bool = False
    restored: bool = False
    notes: List[str] = field(default_factory=list)

    def host_options(self, file_path: str) -> Dict[str, object]:
        return {
            "path": str(Path(file_path).resolve()),
            "sources": self.sources,
            "references": self.references,
            "globalUsings": self.global_usings,
            "defines": self.defines,
            "nullable": self.nullable,
            "langVersion": self.lang_version,
            "allowUnsafe": self.allow_unsafe,
            "outputKind": self.output_kind,
            "aspNetCore": self.asp_net_core,
            "implicitUsings": False,  # already expanded into global_usings
        }


def project_mode_enabled() -> bool:
    return assay_env("CSHARP_PROJECT", "1").strip().lower() not in ("0", "false", "no", "off")


def find_project(file_path: str) -> Optional[Path]:
    """Nearest .csproj in the file's folder or a parent folder (the one `dotnet build` would use)."""
    current = Path(file_path).resolve().parent
    for _ in range(MAX_PARENT_LEVELS):
        projects = sorted(current.glob("*.csproj"))
        if projects:
            return projects[0]
        if (current / ".git").exists() or current.parent == current:
            return None
        current = current.parent
    return None


# --- MSBuild XML -----------------------------------------------------------------------------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _read_xml(path: Path) -> Optional[ET.Element]:
    try:
        return ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None


def _properties(root: ET.Element, props: Dict[str, str]) -> None:
    """Unconditional and simple Debug/Release-agnostic PropertyGroup values (last one wins)."""
    for group in root:
        if _local(group.tag) != "PropertyGroup":
            continue
        cond = group.get("Condition", "")
        if cond and "Release" in cond:
            continue
        for prop in group:
            if prop.get("Condition"):
                continue
            text = (prop.text or "").strip()
            name = _local(prop.tag)
            props[name] = text.replace(f"$({name})", props.get(name, ""))


def _items(root: ET.Element, item_name: str) -> List[ET.Element]:
    return [item for group in root if _local(group.tag) == "ItemGroup"
            for item in group if _local(item.tag) == item_name and not item.get("Condition")]


def _directory_build_props(project_dir: Path) -> List[Path]:
    found: List[Path] = []
    current = project_dir
    for _ in range(MAX_PARENT_LEVELS):
        candidate = current / "Directory.Build.props"
        if candidate.is_file():
            found.append(candidate)
        if (current / ".git").exists() or current.parent == current:
            break
        current = current.parent
    return list(reversed(found))  # outermost first, so inner files override


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in ("true", "enable", "enabled", "1")


def _tfm_defines(tfm: str) -> List[str]:
    match = re.match(r"net(\d+)\.(\d+)", tfm or "")
    if not match:
        return []
    major, minor = int(match.group(1)), int(match.group(2))
    if major < 5:
        return ["NETCOREAPP", f"NETCOREAPP{major}_{minor}"]
    defines = ["NET", "NETCOREAPP", f"NET{major}_{minor}"]
    defines += [f"NET{v}_0_OR_GREATER" for v in range(5, major + 1)]
    defines += [f"NETCOREAPP{v}_{w}_OR_GREATER" for v, w in ((1, 0), (1, 1), (2, 0), (2, 1), (3, 0), (3, 1))]
    return defines


def _source_files(project_dir: Path, nested_projects: Set[Path]) -> List[str]:
    files: List[str] = []
    for dirpath, dirnames, filenames in os.walk(project_dir):
        here = Path(dirpath)
        # A subfolder with its own .csproj is another project.
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                       and not any((here / d).resolve() == p.parent for p in nested_projects)
                       and not any((here / d).glob("*.csproj"))]
        for name in filenames:
            if name.endswith(".cs"):
                files.append(str((here / name).resolve()))
                if len(files) >= MAX_SOURCES:
                    return files
    return files


# --- project.assets.json -----------------------------------------------------------------------

def _assets_references(project_dir: Path, tfm: str, props: Dict[str, str]) -> Tuple[Optional[List[str]], bool]:
    """(compile-time package assemblies, uses ASP.NET Core) from obj/project.assets.json, or (None, False)."""
    obj_dir = project_dir / props.get("BaseIntermediateOutputPath", "obj")
    assets_path = obj_dir / "project.assets.json"
    if not assets_path.is_file():
        return None, False
    try:
        assets = json.loads(assets_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, False

    folders = [Path(f) for f in assets.get("packageFolders", {})]
    libraries = assets.get("libraries", {})
    targets = assets.get("targets", {})
    target = targets.get(tfm) or next((v for k, v in targets.items() if k.split("/")[0] == tfm), None)
    if target is None and targets:
        target = next(iter(targets.values()))

    refs: List[str] = []
    for key, entry in (target or {}).items():
        if entry.get("type") != "package":
            continue
        lib_path = libraries.get(key, {}).get("path") or key.lower()
        for rel in entry.get("compile", {}):
            if rel.endswith("_._"):
                continue
            for folder in folders:
                candidate = folder / lib_path / rel
                if candidate.is_file():
                    refs.append(str(candidate))
                    break

    frameworks = assets.get("project", {}).get("frameworks", {})
    fw = frameworks.get(tfm) or next(iter(frameworks.values()), {})
    asp = "Microsoft.AspNetCore.App" in (fw.get("frameworkReferences") or {})
    return refs, asp


def _restore(project: Path) -> bool:
    from astrix.compiler.roslyn_client import find_dotnet

    dotnet = find_dotnet()
    if not dotnet:
        return False
    try:
        proc = subprocess.run(
            [dotnet, "restore", str(project), "-nologo", "-v", "quiet"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=RESTORE_TIMEOUT_S,
            env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


# --- loading -----------------------------------------------------------------------------------

_cache: Dict[str, Tuple[Tuple[float, ...], ProjectContext]] = {}
_cache_lock = threading.Lock()
_restore_attempted: Set[str] = set()


def _stamp(project: Path) -> Tuple[float, ...]:
    paths = [project, project.parent / "obj" / "project.assets.json", *_directory_build_props(project.parent)]
    return tuple(p.stat().st_mtime if p.exists() else 0.0 for p in paths)


def load_project(project: Path) -> ProjectContext:
    project = project.resolve()
    key = str(project).lower()
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] == _stamp(project):
            return cached[1]

    ctx = _build_context(project, seen=set())
    with _cache_lock:
        _cache[key] = (_stamp(project), ctx)
    return ctx


def _build_context(project: Path, seen: Set[Path]) -> ProjectContext:
    seen.add(project)
    ctx = ProjectContext(project_path=project)
    root = _read_xml(project)
    if root is None:
        ctx.notes.append(f"Could not read {project.name}; compiling the file on its own.")
        return ctx

    props: Dict[str, str] = {}
    for build_props in _directory_build_props(project.parent):
        props_root = _read_xml(build_props)
        if props_root is not None:
            _properties(props_root, props)
    _properties(root, props)

    sdk = root.get("Sdk", "")
    tfm = props.get("TargetFramework") or props.get("TargetFrameworks", "").split(";")[0].strip()
    is_web = "Web" in sdk or "Razor" in sdk or "BlazorWebAssembly" in sdk
    is_worker = "Worker" in sdk

    # Sources: the project's own .cs files plus those of referenced projects.
    referenced: List[Path] = []
    for item in _items(root, "ProjectReference"):
        include = item.get("Include")
        if include:
            ref = (project.parent / include.replace("\\", "/")).resolve()
            if ref.is_file() and ref not in seen:
                referenced.append(ref)

    if _truthy(props.get("EnableDefaultCompileItems", "true")) or "EnableDefaultCompileItems" not in props:
        ctx.sources = _source_files(project.parent, set(referenced))
    removed = {str((project.parent / i.get("Remove", "").replace("\\", "/")).resolve())
               for i in _items(root, "Compile") if i.get("Remove")}
    for item in _items(root, "Compile"):
        include = item.get("Include")
        if include and "*" not in include:
            path = (project.parent / include.replace("\\", "/")).resolve()
            if path.is_file():
                ctx.sources.append(str(path))
    ctx.sources = [s for s in dict.fromkeys(ctx.sources) if s not in removed]

    # Package references from the restore output.
    refs, asp = _assets_references(project.parent, tfm, props)
    if refs is None and assay_env("CSHARP_RESTORE", "auto").strip().lower() != "never" \
            and str(project) not in _restore_attempted:
        _restore_attempted.add(str(project))
        if _restore(project):
            refs, asp = _assets_references(project.parent, tfm, props)
    if refs is None:
        has_packages = bool(_items(root, "PackageReference"))
        if has_packages:
            ctx.notes.append(
                f"{project.name} is not restored (no obj/project.assets.json), so NuGet package types may be "
                f"reported as missing. Run 'dotnet restore' once."
            )
        refs = []
    else:
        ctx.restored = True
    ctx.references = refs
    for item in _items(root, "Reference"):
        hint = next((c.text for c in item if _local(c.tag) == "HintPath" and c.text), None)
        if hint:
            path = (project.parent / hint.strip().replace("\\", "/")).resolve()
            if path.is_file():
                ctx.references.append(str(path))

    for ref_project in referenced:
        sub = _build_context(ref_project, seen)
        ctx.sources.extend(s for s in sub.sources if s not in ctx.sources)
        ctx.references.extend(r for r in sub.references if r not in ctx.references)
        ctx.notes.extend(sub.notes)
        ctx.asp_net_core = ctx.asp_net_core or sub.asp_net_core

    # Compiler settings.
    if _truthy(props.get("ImplicitUsings")):
        ctx.global_usings += IMPLICIT_USINGS_BASE
        if is_web:
            ctx.global_usings += IMPLICIT_USINGS_WEB
        elif is_worker:
            ctx.global_usings += IMPLICIT_USINGS_WORKER
    removed_usings = {i.get("Remove") for i in _items(root, "Using") if i.get("Remove")}
    for item in _items(root, "Using"):
        ns = item.get("Include")
        if ns and not item.get("Alias") and not _truthy(item.get("Static")):
            ctx.global_usings.append(ns)
    ctx.global_usings = [u for u in dict.fromkeys(ctx.global_usings) if u not in removed_usings]

    nullable = (props.get("Nullable") or "disable").strip().lower()
    ctx.nullable = nullable if nullable in ("enable", "disable", "warnings", "annotations") else "disable"
    ctx.lang_version = props.get("LangVersion") or None
    ctx.allow_unsafe = _truthy(props.get("AllowUnsafeBlocks"))
    output_type = (props.get("OutputType") or "").lower()
    ctx.output_kind = "console" if output_type in ("exe", "winexe") or (is_web and not output_type) else "library"
    ctx.asp_net_core = ctx.asp_net_core or is_web or asp
    defines = ["DEBUG", "TRACE", *_tfm_defines(tfm)]
    defines += [d.strip() for d in props.get("DefineConstants", "").split(";") if d.strip()]
    ctx.defines = list(dict.fromkeys(defines))
    return ctx


def context_for_file(file_path: Optional[str]) -> Optional[ProjectContext]:
    """Project context for a C# file on disk, or None when it is not inside a .csproj project."""
    if not file_path or not project_mode_enabled():
        return None
    project = find_project(file_path)
    return load_project(project) if project else None
