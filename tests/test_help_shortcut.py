"""Check the accessible keyboard shortcut without starting NVDA."""

import ast
from pathlib import Path
import re
from types import SimpleNamespace
import unittest


class HelpShortcutTests(unittest.TestCase):
    def test_reports_the_current_label_mnemonic(self):
        path = Path(__file__).resolve().parents[1] / "source/soundWave_lib/main.py"
        tree = ast.parse(path.read_bytes(), filename=path.name)
        accessible = next(node for node in tree.body
                          if isinstance(node, ast.ClassDef) and node.name == "_HelpButtonAccessible")

        class Accessible:
            def __init__(self, window):
                pass

        wx = SimpleNamespace(Accessible=Accessible, ACC_OK=0)
        namespace = {"wx": wx, "re": re}
        exec(compile(ast.Module(body=[accessible], type_ignores=[]), path.name, "exec"), namespace)
        for label, shortcut in (("&Help", "Alt+H"), ("&Pomoc", "Alt+P"),
                                ("&Pomocn\u00edk", "Alt+P"), ("&&Help", ""),
                                ("Tools && &Help", "Alt+H")):
            with self.subTest(label=label):
                control = SimpleNamespace(GetLabel=lambda: label)
                acc = namespace["_HelpButtonAccessible"](control)
                self.assertEqual(acc.GetKeyboardShortcut(0), (wx.ACC_OK, shortcut))
