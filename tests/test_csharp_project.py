import json
import shutil

import pytest

from astrix.compiler import csharp_project as cp


CSPROJ = """<Project Sdk="Microsoft.NET.Sdk.Web">
  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
    <AllowUnsafeBlocks>true</AllowUnsafeBlocks>
    <DefineConstants>$(DefineConstants);FEATURE_X</DefineConstants>
  </PropertyGroup>
  <ItemGroup>
    <Using Include="App.Shared" />
    <Using Remove="System.Net.Http" />
    <PackageReference Include="Newtonsoft.Json" Version="13.0.3" />
    <ProjectReference Include="..\\Lib\\Lib.csproj" />
  </ItemGroup>
</Project>
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSAY_CSHARP_RESTORE", "never")
    cp._cache.clear()
    app = tmp_path / "App"
    (app / "Models").mkdir(parents=True)
    (app / "bin").mkdir()
    (app / "App.csproj").write_text(CSPROJ, encoding="utf-8")
    (app / "Program.cs").write_text("// program", encoding="utf-8")
    (app / "Models" / "Order.cs").write_text("// order", encoding="utf-8")
    (app / "bin" / "Generated.cs").write_text("// build output", encoding="utf-8")
    (app / "Tests").mkdir()
    (app / "Tests" / "Tests.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk\" />", encoding="utf-8")
    (app / "Tests" / "OrderTests.cs").write_text("// other project", encoding="utf-8")
    lib = tmp_path / "Lib"
    lib.mkdir()
    (lib / "Lib.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk\" />", encoding="utf-8")
    (lib / "Helper.cs").write_text("// lib", encoding="utf-8")
    return tmp_path


def test_find_project_walks_up(workspace):
    assert cp.find_project(str(workspace / "App" / "Models" / "Order.cs")).name == "App.csproj"
    assert cp.find_project(str(workspace / "App" / "Tests" / "OrderTests.cs")).name == "Tests.csproj"


def test_project_context(workspace):
    ctx = cp.context_for_file(str(workspace / "App" / "Program.cs"))
    names = sorted(p.replace("\\", "/").split("/")[-1] for p in ctx.sources)
    # own files + referenced project; not bin/ output, not the nested test project
    assert names == ["Helper.cs", "Order.cs", "Program.cs"]
    assert "Microsoft.AspNetCore.Builder" in ctx.global_usings  # Web SDK implicit usings
    assert "App.Shared" in ctx.global_usings
    assert "System.Net.Http" not in ctx.global_usings
    assert ctx.nullable == "enable" and ctx.allow_unsafe and ctx.asp_net_core
    assert ctx.output_kind == "console"
    assert {"NET8_0", "NET8_0_OR_GREATER", "FEATURE_X", "DEBUG"} <= set(ctx.defines)
    assert not ctx.restored and any("not restored" in n for n in ctx.notes)


def test_assets_references(workspace):
    app = workspace / "App"
    pkg_root = workspace / "nuget"
    dll = pkg_root / "newtonsoft.json" / "13.0.3" / "lib" / "net6.0" / "Newtonsoft.Json.dll"
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"MZ")
    (app / "obj").mkdir()
    (app / "obj" / "project.assets.json").write_text(json.dumps({
        "targets": {"net8.0": {
            "Newtonsoft.Json/13.0.3": {"type": "package", "compile": {"lib/net6.0/Newtonsoft.Json.dll": {}}},
            "Empty/1.0.0": {"type": "package", "compile": {"lib/net8.0/_._": {}}},
        }},
        "libraries": {"Newtonsoft.Json/13.0.3": {"path": "newtonsoft.json/13.0.3"}},
        "packageFolders": {str(pkg_root): {}},
        "project": {"frameworks": {"net8.0": {"frameworkReferences": {"Microsoft.AspNetCore.App": {}}}}},
    }), encoding="utf-8")
    ctx = cp.context_for_file(str(app / "Program.cs"))
    assert ctx.restored and ctx.references == [str(dll)]


def test_no_project_and_opt_out(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "Loose.cs").write_text("// loose", encoding="utf-8")
    assert cp.context_for_file(str(tmp_path / "Loose.cs")) is None
    (tmp_path / "X.csproj").write_text("<Project />", encoding="utf-8")
    monkeypatch.setenv("ASSAY_CSHARP_PROJECT", "0")
    assert cp.context_for_file(str(tmp_path / "Loose.cs")) is None


def _roslyn_ready():
    from astrix.compiler.roslyn_client import find_dotnet, locate_host
    return bool(find_dotnet() and locate_host())


@pytest.mark.skipif(not _roslyn_ready(), reason="Roslyn host not built")
def test_project_mode_resolves_other_files(tmp_path, monkeypatch):
    from astrix.compiler.csharp_engine import RoslynCSharpEngine

    monkeypatch.setenv("ASSAY_CSHARP_RESTORE", "never")
    cp._cache.clear()
    (tmp_path / "App.csproj").write_text(
        "<Project Sdk=\"Microsoft.NET.Sdk\"><PropertyGroup><TargetFramework>net8.0</TargetFramework>"
        "<ImplicitUsings>enable</ImplicitUsings></PropertyGroup></Project>", encoding="utf-8")
    (tmp_path / "Order.cs").write_text("namespace App; public record Order(int Id, decimal Total);", encoding="utf-8")
    target = tmp_path / "Report.cs"
    code = "namespace App; static class Report { static decimal Sum(List<Order> o) => o.Sum(x => x.Total); }"
    target.write_text(code, encoding="utf-8")

    ok = RoslynCSharpEngine().analyze_file(code, str(target))
    assert ok.is_success, [d.message for d in ok.diagnostics]

    broken = code.replace("x.Total", "x.Totl")
    bad = RoslynCSharpEngine().analyze_file(broken, str(target))
    assert [d.code for d in bad.diagnostics if d.severity.name == "ERROR"] == ["CS1061"]

    alone = RoslynCSharpEngine().compile_and_analyze(code)  # snippet mode, no project
    assert not alone.is_success
