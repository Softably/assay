"""
Security Sentry rule coverage: each case is (language, code, expected rule or None for clean).
"""

import unittest

from astrix.compiler.security_sentry import SecuritySentry

CASES = {
    # --- Python: should be flagged
    "py eval user input": ("python", "x = eval(input())\n", "SEC101"),
    "py os.system": ("python", "import os\nos.system('rm -rf ' + p)\n", "SEC104"),
    "py shell=True": ("python", "import subprocess\nsubprocess.run(cmd, shell=True)\n", "SEC105"),
    "py pickle.load file": ("python", "import pickle\nobj = pickle.load(fh)\n", "SEC103"),
    "py yaml.load": ("python", "import yaml\ncfg = yaml.load(data)\n", "SEC107"),
    "py yaml.unsafe_load": ("python", "cfg = yaml.unsafe_load(data)\n", "SEC107"),
    "py verify=False": ("python", "requests.get(url, verify=False)\n", "SEC108"),
    "py sql f-string": ("python", "cur.execute(f\"SELECT * FROM users WHERE id={uid}\")\n", "SEC501"),
    "py sql f-string var": ("python", "q = f'DELETE FROM orders WHERE id = {order_id}'\n", "SEC501"),
    "py sql percent": ("python", "cur.execute(\"SELECT * FROM u WHERE name='%s'\" % name)\n", "SEC501"),
    "py sql concat": ("python", "cur.execute(\"SELECT * FROM u WHERE id=\" + uid)\n", "SEC501"),
    "py sql format": ("python", "cur.execute(\"UPDATE u SET a={} WHERE id=1\".format(a))\n", "SEC501"),
    "py aws key": ("python", "KEY = 'AKIAIOSFODNN7EXAMPLE'\n", "SEC003"),
    # --- Python: must stay clean
    "py eval in comment": ("python", "# never use eval() here\nx = 1\n", None),
    "py eval in string": ("python", "msg = 'avoid eval() and exec()'\n", None),
    "py eval in docstring": ("python", "def f():\n    \"\"\"Does not call eval(x) or os.system(c).\"\"\"\n    return 1\n", None),
    "py eval in fstring text": ("python", "name = 'a'\nprint(f'eval() is not used by {name}')\n", None),
    "py safe yaml": ("python", "cfg = yaml.load(data, Loader=yaml.SafeLoader)\n", None),
    "py safe_load": ("python", "cfg = yaml.safe_load(data)\n", None),
    "py param sql": ("python", "cur.execute('SELECT * FROM u WHERE id=%s', (uid,))\n", None),
    "py literal sql": ("python", "cur.execute('SELECT count(*) FROM u')\n", None),
    "py fstring not sql": ("python", "print(f'Selected {n} items')\n", None),
    # --- C#: should be flagged
    "cs sql concat": ("csharp", "var cmd = new SqlCommand(\"SELECT * FROM U WHERE Id=\" + id, conn);\n", "SEC501"),
    "cs sql interpolation": ("csharp", "cmd.CommandText = $\"DELETE FROM Orders WHERE Id = {id}\";\n", "SEC501"),
    "cs FromSqlRaw interpolation": ("csharp", "db.Users.FromSqlRaw($\"SELECT * FROM Users WHERE Name = '{name}'\");\n", "SEC501"),
    "cs String.Format sql": ("csharp", "var q = String.Format(\"SELECT * FROM U WHERE Id={0}\", id);\n", "SEC501"),
    "cs BinaryFormatter": ("csharp", "var f = new BinaryFormatter(); var o = f.Deserialize(s);\n", "SEC302"),
    "cs TypeNameHandling": ("csharp", "var s = new JsonSerializerSettings { TypeNameHandling = TypeNameHandling.All };\n", "SEC304"),
    "cs cert validation off": ("csharp", "handler.ServerCertificateCustomValidationCallback = (m, c, ch, e) => true;\n", "SEC305"),
    "cs process start shell": ("csharp", "Process.Start(\"cmd.exe\", \"/c \" + input);\n", "SEC301"),
    # --- C#: must stay clean
    "cs parameterized": ("csharp", "var cmd = new SqlCommand(\"SELECT * FROM U WHERE Id=@id\", conn);\n", None),
    "cs FromSqlInterpolated": ("csharp", "db.Users.FromSqlInterpolated($\"SELECT * FROM Users WHERE Id = {id}\");\n", None),
    "cs FromSql (EF Core 7+)": ("csharp", "db.Users.FromSql($\"SELECT * FROM Users WHERE Id = {id}\");\n", None),
    "cs formatter in string": ("csharp", "Log(\"BinaryFormatter is not used\");\n", None),
    "cs char literal quote": ("csharp", "var q = '\"'; var s = \"BinaryFormatter\";\n", None),
    "cs interpolation not sql": ("csharp", "Console.WriteLine($\"Selected {count} rows\");\n", None),
    # --- TypeScript
    "ts sql template": ("typescript", "db.query(`SELECT * FROM users WHERE id = ${id}`);\n", "SEC501"),
    "ts tagged sql safe": ("typescript", "await sql`SELECT * FROM users WHERE id = ${id}`;\n", None),
    "ts innerHTML": ("typescript", "el.innerHTML = userInput;\n", "SEC203"),
    "ts eval in string": ("typescript", "const tip = 'never call eval()';\n", None),
}


class TestSecurityRules(unittest.TestCase):

    def test_rules(self):
        sentry = SecuritySentry()
        for name, (lang, code, expected) in CASES.items():
            with self.subTest(name):
                found = [d.code for d in sentry.scan(code, lang)]
                if expected is None:
                    self.assertEqual(found, [], name)
                else:
                    self.assertIn(expected, found, name)

    def test_line_numbers_are_kept_after_masking(self):
        code = "s = '''multi\nline eval( text'''\nx = eval(data)\n"
        diags = SecuritySentry().scan(code, "python")
        self.assertEqual([(d.code, d.line) for d in diags], [("SEC101", 3)])


if __name__ == "__main__":
    unittest.main()


class SqlShapeFalsePositiveTests(unittest.TestCase):
    """A SQL verb in ordinary text is not a query: SEC501 needs a statement shape."""

    def _sec501(self, code, lang):
        from astrix.compiler.security_sentry import SecuritySentry
        return any(d.code == "SEC501" for d in SecuritySentry().scan(code, lang))

    def test_messages_with_sql_verbs_are_not_flagged(self):
        for lang, code in [
            ("typescript", 'const t = `Update it with "${cmd}".`;'),
            ("typescript", "const m = `Delete ${n} files?`;"),
            ("python", "print(f'Select {n} items to continue')"),
            ("csharp", 'var msg = $"Update {count} records now";'),
        ]:
            with self.subTest(code=code):
                self.assertFalse(self._sec501(code, lang))

    def test_real_queries_are_still_flagged(self):
        for lang, code in [
            ("typescript", "db.query(`SELECT * FROM users WHERE id = ${id}`);"),
            ("python", 'cur.execute(f"SELECT name FROM users WHERE id={uid}")'),
            ("csharp", 'var q = $"DELETE FROM Orders WHERE Id = {id}";'),
            ("csharp", 'cmd.CommandText = "INSERT INTO t VALUES (" + v + ")";'),
        ]:
            with self.subTest(code=code):
                self.assertTrue(self._sec501(code, lang))
