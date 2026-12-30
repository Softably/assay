import json
import unittest

from astrix.agent.generator import AstrixCodeGenerator
from astrix.agent.llm_provider import MockLLMProvider
from astrix.agent.response_parser import parse_code_response

CSHARP = '''using System;

public static class Greeter
{
    public static string Hello(string name) => $"Hello, {name}! \\"quoted\\" {{braces}}";
}'''


class TestFenceProtocol(unittest.TestCase):
    def test_file_line_and_fence(self):
        raw = f"File: Greeter.cs\n```csharp\n{CSHARP}\n```\n"
        parsed = parse_code_response(raw)
        self.assertEqual(parsed.protocol, "fence")
        self.assertEqual(parsed.file_name, "Greeter.cs")
        self.assertEqual(parsed.language, "csharp")
        self.assertEqual(parsed.code, CSHARP)  # quotes and braces survive untouched

    def test_language_alias_and_chatty_wrapper(self):
        raw = "Here is the fix:\n\n**File:** `svc.py`\n```py\nprint('x')\n```\nHope this helps."
        parsed = parse_code_response(raw)
        self.assertEqual((parsed.file_name, parsed.language, parsed.code), ("svc.py", "python", "print('x')"))

    def test_longest_block_wins_over_snippets(self):
        raw = "```bash\ndotnet run\n```\nFile: A.cs\n```cs\n" + CSHARP + "\n```"
        self.assertEqual(parse_code_response(raw).code, CSHARP)

    def test_code_containing_triple_backticks_in_string(self):
        code = 'var md = "```";\nConsole.WriteLine(md);'
        raw = f"File: P.cs\n````csharp\n{code}\n````"
        self.assertEqual(parse_code_response(raw).code, code)

    def test_unclosed_fence_is_kept(self):
        raw = "File: P.cs\n```csharp\nclass P {}\n"
        self.assertEqual(parse_code_response(raw).code, "class P {}")

    def test_raw_code_without_fence(self):
        parsed = parse_code_response("def f():\n    return 1\n")
        self.assertEqual((parsed.protocol, parsed.code), ("raw", "def f():\n    return 1"))

    def test_empty_response_raises(self):
        with self.assertRaises(ValueError):
            parse_code_response("   ")


class TestLegacyJson(unittest.TestCase):
    def test_valid_json_object(self):
        raw = json.dumps({"file_name": "Greeter.cs", "language": "CSharp", "code": CSHARP})
        parsed = parse_code_response(raw)
        self.assertEqual((parsed.protocol, parsed.language, parsed.code), ("json", "csharp", CSHARP))

    def test_json_inside_json_fence(self):
        raw = "```json\n" + json.dumps({"file_name": "a.py", "language": "python", "code": "x = 1"}) + "\n```"
        self.assertEqual(parse_code_response(raw).code, "x = 1")

    def test_broken_json_with_unescaped_quote_is_salvaged(self):
        # Seen with qwen2.5-coder: an unescaped quote in a C# interpolated string breaks the JSON.
        raw = '{"file_name": "R.cs", "language": "csharp", "code": "var p = $"%@{d}";\\nreturn p;"}'
        parsed = parse_code_response(raw)
        self.assertEqual(parsed.protocol, "json-salvage")
        self.assertEqual(parsed.file_name, "R.cs")
        self.assertIn('$"%@{d}"', parsed.code)
        self.assertIn("return p;", parsed.code)


class TestGeneratorUsesParser(unittest.TestCase):
    class FenceProvider(MockLLMProvider):
        def generate(self, system_prompt, prompt):
            return f"File: Greeter.cs\n```csharp\n{CSHARP}\n```"

    def test_generator_reads_fence(self):
        gen = AstrixCodeGenerator(self.FenceProvider())
        out = gen.generate_initial("greeter", "csharp")
        self.assertEqual((out.file_name, out.language, out.code), ("Greeter.cs", "csharp", CSHARP))

    def test_generator_defaults_file_name(self):
        class NoName(MockLLMProvider):
            def generate(self, system_prompt, prompt):
                return "```\nx = 1\n```"
        out = AstrixCodeGenerator(NoName()).generate_initial("x", "python")
        self.assertEqual((out.file_name, out.language), ("main.py", "python"))

    def test_system_prompt_no_longer_demands_json(self):
        from astrix.agent.prompt import ASTRIX_SYSTEM_PROMPT, build_initial_prompt
        self.assertNotIn("JSON", ASTRIX_SYSTEM_PROMPT)
        self.assertIn("```csharp", build_initial_prompt("x", "csharp"))


if __name__ == "__main__":
    unittest.main()
