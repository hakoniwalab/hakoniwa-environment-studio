import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def missing_newlines():
    missing = []
    for folder in ("tools",):
        for source in sorted((ROOT / folder).rglob("*.py")):
            relative = source.relative_to(ROOT)
            for call in ast.walk(ast.parse(source.read_bytes())):
                if not isinstance(call, ast.Call):
                    continue
                function = call.func
                name = getattr(function, "attr", getattr(function, "id", ""))
                keywords = {keyword.arg: keyword.value for keyword in call.keywords}
                if name in ("open", "fdopen", "NamedTemporaryFile"):
                    if ast.unparse(function) == "tarfile.open":
                        continue
                    bound_open = name == "open" and isinstance(function, ast.Attribute)
                    stdlib_open = ast.unparse(function) in ("io.open", "builtins.open")
                    index = 0 if name == "NamedTemporaryFile" or (bound_open and not stdlib_open) else 1
                    mode = keywords.get("mode", call.args[index] if len(call.args) > index else None)
                    if not isinstance(mode, ast.Constant) or not isinstance(mode.value, str):
                        continue
                    if "b" in mode.value or not set(mode.value).intersection("wax+"):
                        continue
                elif name != "write_text":
                    continue
                newline = keywords.get("newline")
                if not isinstance(newline, ast.Constant) or newline.value not in ("\n", ""):
                    missing.append(f"{relative.as_posix()}:{call.lineno}")
    return missing



class TextNewlineTest(unittest.TestCase):
    def test_text_writes_set_newline(self):
        self.assertEqual(missing_newlines(), [])
