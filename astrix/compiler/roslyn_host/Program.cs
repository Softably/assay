// Astrix Roslyn host
//
// Compiles C# source in memory with the real Roslyn compiler (Microsoft.CodeAnalysis.CSharp)
// and reports compiler diagnostics. Nothing is emitted or executed; only diagnostics are returned.
//
// Protocol: JSON lines over stdio (UTF-8), one request per line, one response per line.
//   request : {"id": 1, "code": "...", "options": {"implicitUsings": false, "nullable": "enable",
//              "aspNetCore": true, "references": ["C:/libs/Foo.dll"], "outputKind": "auto"}}
//             {"id": 2, "cmd": "ping"}
//   response: {"id": 1, "ok": true, "diagnostics": [...], "syntaxNodeCount": 42, ...}
//             {"id": 1, "ok": false, "error": "..."}
//
// Usage:
//   dotnet Astrix.Roslyn.dll --server        long-running JSON-lines server (used by Astrix CLI/LSP)
//   dotnet Astrix.Roslyn.dll < file.cs       one-shot check of a single file, prints one response

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Collections.Immutable;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;

namespace Astrix.Roslyn;

internal static class Program
{
    private const int MaxCodeChars = 2_000_000;
    private const int MaxDiagnostics = 200;

    private static readonly string[] ImplicitUsingNamespaces =
    {
        "System",
        "System.Collections.Generic",
        "System.IO",
        "System.Linq",
        "System.Net.Http",
        "System.Threading",
        "System.Threading.Tasks",
    };

    private static readonly ConcurrentDictionary<string, ImmutableArray<MetadataReference>> ReferenceCache = new();

    private static readonly string RoslynVersion =
        typeof(CSharpCompilation).Assembly.GetName().Version?.ToString() ?? "unknown";

    private static int Main(string[] args)
    {
        var stdout = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };
        var stdin = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false));

        if (args.Contains("--server"))
        {
            string? line;
            while ((line = stdin.ReadLine()) != null)
            {
                if (line.Length == 0) continue;
                stdout.WriteLine(HandleLine(line));
            }
            return 0;
        }

        // One-shot mode: the whole stdin is C# source.
        var source = stdin.ReadToEnd();
        var response = Analyze(0, source, new JsonObject());
        stdout.WriteLine(response.ToJsonString());
        return response["ok"]?.GetValue<bool>() == true && !HasErrors(response) ? 0 : 1;
    }

    private static bool HasErrors(JsonObject response) =>
        response["diagnostics"] is JsonArray arr &&
        arr.Any(d => d?["severity"]?.GetValue<string>() == "Error");

    private static string HandleLine(string line)
    {
        long id = 0;
        try
        {
            var request = JsonNode.Parse(line) as JsonObject
                          ?? throw new InvalidDataException("Request must be a JSON object.");
            id = request["id"]?.GetValue<long>() ?? 0;

            if (request["cmd"]?.GetValue<string>() == "ping")
            {
                return new JsonObject
                {
                    ["id"] = id,
                    ["ok"] = true,
                    ["roslynVersion"] = RoslynVersion,
                    ["runtime"] = Environment.Version.ToString(),
                    ["languageVersion"] = LanguageVersion.Latest.MapSpecifiedToEffectiveVersion().ToDisplayString(),
                }.ToJsonString();
            }

            var code = request["code"]?.GetValue<string>() ?? throw new InvalidDataException("Missing 'code'.");
            var options = request["options"] as JsonObject ?? new JsonObject();
            return Analyze(id, code, options).ToJsonString();
        }
        catch (Exception ex)
        {
            return new JsonObject { ["id"] = id, ["ok"] = false, ["error"] = ex.GetType().Name + ": " + ex.Message }
                .ToJsonString();
        }
    }

    private static JsonObject Analyze(long id, string code, JsonObject options)
    {
        if (code.Length > MaxCodeChars)
        {
            return new JsonObject { ["id"] = id, ["ok"] = false, ["error"] = $"Source exceeds {MaxCodeChars} characters." };
        }

        var stopwatch = Stopwatch.StartNew();

        bool implicitUsings = options["implicitUsings"]?.GetValue<bool>() ?? false;
        bool aspNetCore = options["aspNetCore"]?.GetValue<bool>() ?? true;
        string nullable = options["nullable"]?.GetValue<string>() ?? "enable";
        string outputKindOption = options["outputKind"]?.GetValue<string>() ?? "auto";
        var extraReferences = (options["references"] as JsonArray)?
            .Select(n => n?.GetValue<string>())
            .Where(p => !string.IsNullOrWhiteSpace(p))
            .Select(p => p!)
            .ToArray() ?? Array.Empty<string>();

        var parseOptions = new CSharpParseOptions(LanguageVersion.Latest);
        var userTree = CSharpSyntaxTree.ParseText(code, parseOptions, path: "Snippet.cs");
        var trees = new List<SyntaxTree> { userTree };
        if (implicitUsings)
        {
            var globalUsings = string.Join("\n", ImplicitUsingNamespaces.Select(ns => $"global using global::{ns};"));
            trees.Add(CSharpSyntaxTree.ParseText(globalUsings, parseOptions, path: "ImplicitUsings.g.cs"));
        }

        var root = userTree.GetCompilationUnitRoot();
        bool hasTopLevelStatements = root.Members.OfType<GlobalStatementSyntax>().Any();
        OutputKind outputKind = outputKindOption switch
        {
            "console" => OutputKind.ConsoleApplication,
            "library" => OutputKind.DynamicallyLinkedLibrary,
            _ => hasTopLevelStatements ? OutputKind.ConsoleApplication : OutputKind.DynamicallyLinkedLibrary,
        };

        var compilationOptions = new CSharpCompilationOptions(
            outputKind,
            nullableContextOptions: nullable switch
            {
                "disable" => NullableContextOptions.Disable,
                "warnings" => NullableContextOptions.Warnings,
                "annotations" => NullableContextOptions.Annotations,
                _ => NullableContextOptions.Enable,
            },
            allowUnsafe: false,
            concurrentBuild: false);

        var references = GetReferences(aspNetCore, extraReferences, out var missingReferences);
        var compilation = CSharpCompilation.Create("AstrixSnippet", trees, references, compilationOptions);

        var diagnostics = new JsonArray();
        int errorCount = 0, warningCount = 0, total = 0;
        foreach (var diagnostic in compilation.GetDiagnostics()
                     .Where(d => d.Severity != DiagnosticSeverity.Hidden)
                     .Where(d => !d.Location.IsInSource || d.Location.SourceTree == userTree)
                     .OrderBy(d => d.Location.SourceSpan.Start))
        {
            if (diagnostic.Severity == DiagnosticSeverity.Error) errorCount++;
            if (diagnostic.Severity == DiagnosticSeverity.Warning) warningCount++;
            if (++total > MaxDiagnostics) continue;

            var span = diagnostic.Location.IsInSource ? diagnostic.Location.GetLineSpan() : default;
            bool inSource = diagnostic.Location.IsInSource;
            diagnostics.Add(new JsonObject
            {
                ["id"] = diagnostic.Id,
                ["severity"] = diagnostic.Severity.ToString(),
                ["message"] = diagnostic.GetMessage(System.Globalization.CultureInfo.InvariantCulture),
                ["line"] = inSource ? span.StartLinePosition.Line + 1 : 0,
                ["column"] = inSource ? span.StartLinePosition.Character + 1 : 0,
                ["endLine"] = inSource ? span.EndLinePosition.Line + 1 : 0,
                ["endColumn"] = inSource ? span.EndLinePosition.Character + 1 : 0,
            });
        }

        stopwatch.Stop();
        var missing = new JsonArray();
        foreach (var path in missingReferences) missing.Add(path);

        return new JsonObject
        {
            ["id"] = id,
            ["ok"] = true,
            ["diagnostics"] = diagnostics,
            ["errorCount"] = errorCount,
            ["warningCount"] = warningCount,
            ["truncated"] = total > MaxDiagnostics,
            ["syntaxNodeCount"] = root.DescendantNodesAndSelf().Count(),
            ["outputKind"] = outputKind == OutputKind.ConsoleApplication ? "console" : "library",
            ["missingReferences"] = missing,
            ["elapsedMs"] = Math.Round(stopwatch.Elapsed.TotalMilliseconds, 3),
            ["roslynVersion"] = RoslynVersion,
        };
    }

    private static ImmutableArray<MetadataReference> GetReferences(bool aspNetCore, string[] extra, out List<string> missing)
    {
        missing = new List<string>();
        var existingExtra = new List<string>();
        foreach (var path in extra)
        {
            if (File.Exists(path)) existingExtra.Add(Path.GetFullPath(path));
            else missing.Add(path);
        }

        var key = (aspNetCore ? "asp|" : "|") + string.Join("|", existingExtra.OrderBy(p => p, StringComparer.OrdinalIgnoreCase));
        return ReferenceCache.GetOrAdd(key, _ =>
        {
            var paths = new List<string>(FrameworkAssemblies(Path.GetDirectoryName(typeof(object).Assembly.Location)!));
            if (aspNetCore)
            {
                var aspDir = FindAspNetCoreDirectory();
                if (aspDir != null) paths.AddRange(FrameworkAssemblies(aspDir));
            }
            paths.AddRange(existingExtra);

            return paths
                .GroupBy(p => Path.GetFileName(p), StringComparer.OrdinalIgnoreCase)
                .Select(g => (MetadataReference)MetadataReference.CreateFromFile(g.First()))
                .ToImmutableArray();
        });
    }

    // Managed assemblies of a shared framework directory (Microsoft.NETCore.App or Microsoft.AspNetCore.App).
    private static IEnumerable<string> FrameworkAssemblies(string directory) =>
        Directory.EnumerateFiles(directory, "*.dll")
            .Where(p => IsManagedAssembly(p));

    private static bool IsManagedAssembly(string path)
    {
        try
        {
            System.Reflection.AssemblyName.GetAssemblyName(path);
            return true;
        }
        catch
        {
            return false;
        }
    }

    // shared/Microsoft.NETCore.App/<ver>/  ->  shared/Microsoft.AspNetCore.App/<best matching ver>/
    private static string? FindAspNetCoreDirectory()
    {
        var netCoreDir = new DirectoryInfo(Path.GetDirectoryName(typeof(object).Assembly.Location)!);
        var sharedDir = netCoreDir.Parent?.Parent;
        var aspRoot = sharedDir == null ? null : Path.Combine(sharedDir.FullName, "Microsoft.AspNetCore.App");
        if (aspRoot == null || !Directory.Exists(aspRoot)) return null;

        var runtimeMajor = Environment.Version.Major;
        return Directory.EnumerateDirectories(aspRoot)
            .Select(d => (dir: d, ok: Version.TryParse(Path.GetFileName(d).Split('-')[0], out var v), ver: v))
            .Where(x => x.ok && x.ver!.Major == runtimeMajor)
            .OrderByDescending(x => x.ver)
            .Select(x => x.dir)
            .FirstOrDefault();
    }
}
