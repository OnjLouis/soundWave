"""Live mode keyboard, playback and recording checks without loading NVDA."""

from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import importlib.util
import sys
import tempfile
import threading
import unittest
import wave


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.wav = Path(self.folder.name) / "preview.wav"
        self.output = Path(self.folder.name) / "audio.wav"
        self.wx = NS(Dialog=object, WXK_ESCAPE=27, WXK_RETURN=13, WXK_NUMPAD_ENTER=370,
                     MOD_CONTROL=2, MOD_SHIFT=4, CallAfter=lambda f, *args: f(*args))
        self.hub = NS(_=lambda word: word, ui=Mock(), _error=Mock(),
                      config=NS(conf={"audio": {"outputDevice": "interface B"}}),
                      nvwave=Mock(), _apply_sonic_pitch_if_enabled=Mock())
        path = Path(__file__).resolve().parents[1] / "source/soundWave_lib/live.py"
        spec = importlib.util.spec_from_file_location("live_test", path)
        self.live = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"wx": self.wx, "soundWave_lib": NS(main=self.hub),
                                      "soundWave_lib.main": self.hub}):
            spec.loader.exec_module(self.live)
        dlg = self.dlg = object.__new__(self.live.LiveDialog)
        dlg.cancel = threading.Event()
        dlg.exporting = dlg.closing = False
        dlg.pending = dlg.last_text = None
        dlg.limit = 200
        dlg.status = Mock()
        dlg.wav = str(self.wav)
        dlg.render = Mock(side_effect=self._synth)

    def _synth(self, text, path, cancel):
        with wave.open(path, "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", ""))
            stream.writeframes(b"\x01\x00" * 2400)

    def test_enter_and_modified_enter(self):
        def press(code, mods):
            event = NS(GetKeyCode=lambda: code, GetModifiers=lambda: mods, Skip=Mock())
            self.dlg._key(event)
            return event
        self.dlg._play_all = Mock()
        self.dlg._play_selection = Mock()
        press(13, 0).Skip.assert_called_once()
        self.dlg._play_all.assert_not_called()
        press(13, self.wx.MOD_CONTROL)
        self.dlg._play_all.assert_called_once()
        press(370, self.wx.MOD_CONTROL | self.wx.MOD_SHIFT)
        self.dlg._play_selection.assert_called_once()
        press(27, 0)
        self.assertTrue(self.dlg.cancel.is_set())

    def test_saved_take_matches_preview_and_preserves_raw_text(self):
        raw = " \t?\n\n+@!  "
        self.dlg._run(raw, None, self.dlg.cancel)
        self.assertEqual(self.dlg.render.call_args.args[0], raw)
        player = self.hub.nvwave.WavePlayer
        self.assertEqual(player.call_args.kwargs["outputDevice"], "interface B")
        player.return_value.close.assert_called_once()
        self.dlg.cancel = threading.Event()
        self.dlg._run(raw, (str(self.output), "wav"), self.dlg.cancel)
        self.dlg.render.assert_called_once()
        self.assertEqual(self.wav.read_bytes(), self.output.read_bytes())
        self.dlg.cancel = threading.Event()
        self.dlg._run(raw + " ", None, self.dlg.cancel)
        self.assertEqual(self.dlg.render.call_count, 2)

    def test_cancel_and_conversion_failure_preserve_destination(self):
        self.output.write_bytes(b"previous")
        self._synth("", str(self.wav), None)
        self.dlg.cancel.set()
        self.live._export(str(self.wav), str(self.output), "wav", self.dlg.cancel)
        self.assertEqual(self.output.read_bytes(), b"previous")
        self.hub._convert_with_ffmpeg = Mock(side_effect=RuntimeError("failed"))
        with self.assertRaises(RuntimeError):
            self.live._export(str(self.wav), str(self.output), "mp3", threading.Event())
        self.assertEqual(self.output.read_bytes(), b"previous")
        self.assertEqual(set(self.wav.parent.iterdir()), {self.wav, self.output})

    def test_new_play_replaces_queued_play_but_not_export(self):
        self.dlg._request("first")
        self.dlg._request("second")
        self.assertTrue(self.dlg.cancel.is_set())
        self.assertEqual(self.dlg.pending, ("second", None))
        output = (str(self.output), "wav")
        self.dlg._request("keep", output)
        self.dlg._request("ignore")
        self.assertEqual(self.dlg.pending, ("keep", output))
        self.dlg._stop()
        self.assertIsNone(self.dlg.pending)

    def test_no_silent_truncation_or_accidental_play_all(self):
        self.dlg.editor = Mock()
        self.dlg.editor.GetStringSelection.return_value = ""
        self.dlg._play_selection()
        self.assertIsNone(self.dlg.pending)
        self.dlg._request("x" * (self.dlg.limit + 1))
        self.hub._error.assert_called_once()
        self.assertIsNone(self.dlg.pending)
