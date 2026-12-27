"""Audition one unmodified input at a time without changing NVDA's speaking synth."""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import wave

import wx

from soundWave_lib import main as hub
from soundWave_lib.main import _


def _play(path, cancel):
    # Keep the player private: stopping a preview must not stop NVDA's speech or sounds.
    with wave.open(path, "rb") as reader:
        rate = reader.getframerate()
        player = hub.nvwave.WavePlayer(
            channels=reader.getnchannels(), samplesPerSec=rate,
            bitsPerSample=reader.getsampwidth() * 8,
            outputDevice=hub.config.conf["audio"]["outputDevice"],
        )
        try:
            while not cancel.is_set():
                block = reader.readframes(max(1, rate // 20))
                if not block:
                    player.idle()
                    break
                player.feed(block)
        finally:
            if cancel.is_set():
                player.stop()
            player.close()


def _export(source, destination, fmt, cancel):
    folder = os.path.dirname(os.path.abspath(destination))
    os.makedirs(folder, exist_ok=True)
    # Keep a previous recording intact even if conversion is cancelled or fails.
    with tempfile.TemporaryDirectory(dir=folder, prefix=".soundWave-") as stage:
        output = os.path.join(stage, "audio." + fmt)
        if fmt == "wav":
            shutil.copyfile(source, output)
        else:
            hub._convert_with_ffmpeg(source, output, fmt)
        if not cancel.is_set():
            os.replace(output, destination)


class LiveDialog(wx.Dialog):
    def __init__(self, parent, synth_label, voice_label, render, limit):
        title = _("soundWave - Live mode")
        super().__init__(parent, title=": ".join(filter(None, (title, synth_label, voice_label))),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.synth_label = synth_label
        self.voice_label = voice_label
        self.render = render
        self.limit = limit
        self.saved = ""
        self.filename = ""
        self.cancel = None
        self.exporting = False
        self.pending = None
        self.last_text = None
        self.closing = False
        self.folder = tempfile.TemporaryDirectory(prefix="soundWave_live_")
        self.wav = os.path.join(self.folder.name, "preview.wav")

        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(wx.StaticText(self, label=_("Te&xt:")), 0, wx.ALL, 10)
        self.editor = wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_DONTWRAP | wx.TE_RICH2 | wx.TE_NOHIDESEL)
        layout.Add(self.editor, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        for actions in (
            [(_("&Play"), self._play_all), (_("Play se&lection"), self._play_selection),
             (_("S&top"), self._stop)],
            [(_("&Open text…"), self._open), (_("&Save text…"), self._save),
             (_("&Render audio…"), self._render)],
        ):
            row = wx.BoxSizer(wx.HORIZONTAL)
            for label, handler in actions:
                button = wx.Button(self, label=label)
                button.Bind(wx.EVT_BUTTON, handler)
                row.Add(button, 0, wx.RIGHT, 8)
            layout.Add(row, 0, wx.ALL, 10)
        self.status = wx.StaticText(self, label=_("Ready"))
        layout.Add(self.status, 0, wx.LEFT | wx.RIGHT, 10)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        buttons.Add(hub._create_help_button(self))
        buttons.AddStretchSpacer()
        close = wx.Button(self, wx.ID_CANCEL, _("&Close"))
        close.Bind(wx.EVT_BUTTON, self._close)
        buttons.Add(close)
        layout.Add(buttons, 0, wx.ALL | wx.EXPAND, 10)
        self.SetSizerAndFit(layout)
        self.SetSize((max(self.GetSize().width, 650), 440))
        self.Bind(wx.EVT_CHAR_HOOK, self._key)
        self.Bind(wx.EVT_CLOSE, self._close)
        self.editor.SetFocus()

    def _key(self, event):
        key = event.GetKeyCode()
        mods = event.GetModifiers()
        if key == wx.WXK_ESCAPE and not mods:
            if self.cancel is not None:
                self._stop()
            else:
                self._close()
            return
        if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            if mods == wx.MOD_CONTROL:
                self._play_all()
                return
            if mods == (wx.MOD_CONTROL | wx.MOD_SHIFT):
                self._play_selection()
                return
        if mods == wx.MOD_CONTROL:
            action = {ord("O"): self._open, ord("S"): self._save, ord("R"): self._render}.get(key)
            if action:
                action()
                return
        event.Skip()

    def _play_all(self, event=None):
        self._request(self.editor.GetValue())

    def _play_selection(self, event=None):
        selected = self.editor.GetStringSelection()
        if not selected:
            hub.ui.message(_("Select some text first."))
            return
        self._request(selected)

    def _valid(self, text):
        if not text:
            hub.ui.message(_("Enter some text first."))
            return False
        if len(text) > self.limit:
            hub._error(_("Live mode accepts up to {count} characters at once for this synthesizer. "
                         "Select a shorter passage or use a normal render.").format(count=self.limit))
            return False
        return True

    def _render(self, event=None):
        if self.exporting:
            hub.ui.message(_("Rendering…"))
            return
        text = self.editor.GetValue()
        if not self._valid(text):
            return
        self._stop()
        base = os.path.splitext(os.path.basename(self.filename))[0] or "Live"
        name = hub._build_template_output_base(
            "singleFilePattern", hub.DEFAULT_SINGLE_FILE_PATTERN, base, self.synth_label, self.voice_label)
        path, fmt = hub._pick_output_path(self, name, self.synth_label, self.voice_label)
        if path:
            self._request(text, (path, fmt))

    def _request(self, text, output=None):
        if self.closing or not self._valid(text):
            return
        if self.exporting:
            hub.ui.message(_("Rendering…"))
            return
        self.exporting = bool(output)
        if self.cancel is not None:
            # Never run two captures at once, even when Ctrl+Enter is pressed repeatedly.
            self.pending = (text, output)
            self.cancel.set()
            return
        self.cancel = threading.Event()
        self.status.SetLabel(_("Rendering…") if output else _("Playing…"))
        threading.Thread(target=self._run, args=(text, output, self.cancel),
                         name="soundWave-live", daemon=True).start()

    def _run(self, text, output, cancel):
        error = ""
        try:
            if self.last_text != text:
                self.last_text = None
                if os.path.exists(self.wav):
                    os.remove(self.wav)
                self.render(text, self.wav, cancel)
                if cancel.is_set():
                    return
                hub._apply_sonic_pitch_if_enabled(self.wav)
                with wave.open(self.wav, "rb") as reader:
                    if not reader.getnframes():
                        raise RuntimeError(_("The synthesizer returned no audio."))
                self.last_text = text
            if not cancel.is_set():
                if output:
                    _export(self.wav, *output, cancel)
                else:
                    _play(self.wav, cancel)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            wx.CallAfter(self._finished, error, output)

    def _finished(self, error, output):
        cancelled = self.cancel.is_set()
        self.cancel = None
        self.exporting = False
        if self.closing:
            self.EndModal(wx.ID_CANCEL)
            return
        if self.pending:
            request, self.pending = self.pending, None
            self._request(*request)
            return
        self.status.SetLabel(_("Ready"))
        if not cancelled:
            if error:
                hub._error(error)
            elif output:
                hub.ui.message(_("Audio saved to {path}").format(path=output[0]))

    def _stop(self, event=None):
        self.pending = None
        self.exporting = False
        if self.cancel is not None:
            self.cancel.set()

    def _confirm_replace(self):
        if self.editor.GetValue() == self.saved:
            return True
        answer = wx.MessageBox(_("Save your text before continuing?"), _("soundWave - Live mode"),
                               wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION, self)
        return answer == wx.NO or (answer == wx.YES and self._save())

    def _text_path(self, saving):
        style = wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT if saving else wx.FD_OPEN | wx.FD_FILE_MUST_EXIST
        with wx.FileDialog(self, _("Save text") if saving else _("Open text"),
                           defaultDir=os.path.dirname(self.filename),
                           defaultFile=os.path.basename(self.filename) if saving else "",
                           wildcard=_("Text files (*.txt)|*.txt|All files (*.*)|*.*"), style=style) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                return dialog.GetPath()

    def _open(self, event=None):
        path = self._text_path(False)
        if not path or not self._confirm_replace():
            return
        try:
            text = hub._read_text_file(path)
        except Exception as exc:
            hub._error(str(exc))
            return
        self._stop()
        self.editor.ChangeValue(text)
        self.saved = self.editor.GetValue()
        self.filename = path
        self.editor.SetInsertionPoint(0)
        self.editor.SetFocus()

    def _save(self, event=None):
        path = self._text_path(True)
        if not path:
            return False
        text = self.editor.GetValue()
        try:
            with tempfile.TemporaryDirectory(dir=os.path.dirname(path), prefix=".soundWave-") as folder:
                draft = os.path.join(folder, "draft.txt")
                with open(draft, "w", encoding="utf-8", newline="") as stream:
                    stream.write(text)
                os.replace(draft, path)
        except OSError as exc:
            hub._error(str(exc))
            return False
        self.saved = text
        self.filename = path
        hub.ui.message(_("Text saved."))
        return True

    def _close(self, event=None):
        if self.closing:
            return
        self._stop()
        if not self._confirm_replace():
            return
        if self.cancel is None:
            self.EndModal(wx.ID_CANCEL)
        else:
            self.closing = True

    def Destroy(self):
        self.folder.cleanup()
        return super().Destroy()
