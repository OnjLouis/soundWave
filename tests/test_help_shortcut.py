"""Check the accessible keyboard shortcut without starting NVDA."""

import ast
from pathlib import Path
import re
from types import SimpleNamespace
import unittest


class HelpShortcutTests(unittest.TestCase):
    def test_help_follows_nvda_language_with_english_fallback(self):
        import os
        import sys
        from unittest.mock import patch

        path = Path(__file__).resolve().parents[1] / "source/soundWave_lib/main.py"
        tree = ast.parse(path.read_bytes(), filename=path.name)
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in ("_language_candidates", "_manual_path")]
        namespace = {"os": os, "re": re, "__file__": str(path)}
        exec(compile(ast.Module(body=functions, type_ignores=[]), path.name, "exec"), namespace)
        for language, expected in (("uk_UA", "uk"), ("pl", "pl"), ("sk-SK", "sk"),
                                   ("de_DE", "en"), ("en", "en"), ("../uk", "en")):
            with self.subTest(language=language), patch.dict(sys.modules, {
                "languageHandler": SimpleNamespace(getLanguage=lambda: language)
            }):
                actual = Path(namespace["_manual_path"]())
                self.assertEqual(actual, path.parents[1] / "doc" / expected / "readme.html")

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
