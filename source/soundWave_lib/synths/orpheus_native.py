"""SoundWave's independent rendering settings for Orpheus Native."""

import json

import wx

from soundWave_lib import main as hub
from soundWave_lib.main import _


def _available(synth, name):
    # NVDA's settings API capitalizes the first letter and lowercases the rest.
    return getattr(synth, "available" + name.capitalize() + "s", {})


class Settings:
    def __init__(self, owner, panel, grid):
        self.owner = owner
        self.key = owner.cfg_prefix + "_settings"
        self.synth = owner.synth
        self.supported = {item.id: item for item in self.synth.supportedSettings}
        self.values = {}
        try:
            saved = json.loads(hub._cfg_get(self.key, "{}"))
        except (TypeError, ValueError):
            saved = {}
        profile = hub.config.conf["speech"].get("orpheusNative", {})
        for name in self.supported:
            if name in ("voice", "variant", "rate", "pitch", "volume"):
                continue
            current = getattr(self.synth, name, None)
            if current is None:
                continue
            # NVDA may report "synthetic" only because the current speaker has
            # no recordings. Do not impose that on an imported speaker.
            default = self.supported[name].defaultVal if name == "synthesisMethod" else profile.get(name, current)
            value = saved.get(name, default) if isinstance(saved, dict) else default
            if isinstance(current, bool):
                value = str(value).casefold() in ("true", "yes", "on", "1")
            elif isinstance(current, int):
                try:
                    value = int(value)
                except (ValueError, TypeError):
                    value = current
            else:
                value = str(value)
            self.values[name] = value

        self.primary = {}
        for name, label in (("wordPauseAmount", _("&Word pause:")),
                            ("phrasePauseAmount", _("Phrase pau&se:")),
                            ("intonation", _("&Intonation:"))):
            if name in self.values:
                ctrl = self._spin(panel, grid, name, label, owner._maybe_auto_test)
                self.primary[name] = ctrl
                ctrl.Bind(wx.EVT_SPINCTRL, owner._maybe_auto_test)
        self.button = wx.Button(panel, label=_("&More Orpheus settings…"))
        self.button.Bind(wx.EVT_BUTTON, self._more)
        grid.Add(self.button, 0, wx.EXPAND)
        grid.AddSpacer(1)

    def _spin(self, panel, grid, name, label, callback=None):
        spec = self.supported[name]
        low, high = spec.minVal, spec.maxVal
        grid.Add(wx.StaticText(panel, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
        ctrl = wx.SpinCtrl(panel, min=low, max=high, initial=max(low, min(high, self.values[name])))
        grid.Add(ctrl, 1, wx.EXPAND)
        hub._bind_numeric_page_keys(ctrl, low, high, spec.largeStep, callback)
        return ctrl

    def options(self, persist):
        values = dict(self.values)
        values.update((name, ctrl.GetValue()) for name, ctrl in self.primary.items())
        if persist:
            hub._cfg_set(self.key, json.dumps(values, separators=(",", ":")))
        return values

    def _more(self, evt):
        # Only the private options instance changes. The two lists depend on
        # the speaker, so query them after applying the current selection.
        self.synth.variant = self.owner._choice_value(self.owner.variantChoice)
        with wx.Dialog(self.owner, title=_("Orpheus Native settings")) as dialog:
            layout = wx.BoxSizer(wx.VERTICAL)
            grid = wx.FlexGridSizer(cols=2, vgap=6, hgap=8)
            grid.AddGrowableCol(1)
            numbers, choices, flags = {}, {}, {}
            for name, label in (
                ("skimReadingLevel", _("S&kim reading:")), ("balance", _("&Balance:")),
                ("bass", _("B&ass:")), ("treble", _("&Treble:")),
                ("headSize", _("H&ead size:")), ("voicing", _("&Voicing:")),
            ):
                if name in self.values:
                    numbers[name] = self._spin(dialog, grid, name, label)
            for name, label in (
                ("sampleRate", _("Sample &rate:")), ("pulse", _("&Glottal pulse:")),
                ("synthesisMethod", _("Synthesis &method:")),
            ):
                items = _available(self.synth, name)
                if not items or name not in self.values:
                    continue
                grid.Add(wx.StaticText(dialog, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
                choice = wx.Choice(dialog)
                for key, item in items.items():
                    choice.Append(str(item.displayName), str(key))
                ids = list(map(str, items))
                current = str(getattr(self.synth, name))
                selected = self.values[name] if self.values[name] in ids else current
                choice.SetSelection(ids.index(selected) if selected in ids else 0)
                choices[name] = choice
                grid.Add(choice, 1, wx.EXPAND)
            layout.Add(grid, 0, wx.ALL | wx.EXPAND, 10)
            for name, label in (
                ("spellWords", _("Spell all &words")), ("digits", _("Read numbers as &digits")),
                ("punctuation", _("Speak spaces and sentence &punctuation")),
                ("symbols", _("Speak s&ymbols")), ("exceptions", _("Use pronunciation e&xceptions")),
                ("anomalies", _("Interpret &numbers, currency and dates")),
                ("replaceUnsupportedAccents", _("Replace unsupported a&ccents")),
            ):
                if name in self.values:
                    check = wx.CheckBox(dialog, label=label)
                    check.SetValue(self.values[name])
                    flags[name] = check
                    layout.Add(check, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
            layout.Add(dialog.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.ALL | wx.ALIGN_RIGHT, 10)
            dialog.SetSizerAndFit(layout)
            if hub._show_modal(dialog) != wx.ID_OK:
                return
            for name, ctrl in {**numbers, **flags}.items():
                self.values[name] = ctrl.GetValue()
            for name, choice in choices.items():
                if name != "synthesisMethod" or choice.GetCount() > 1:
                    self.values[name] = self.owner._choice_value(choice)
        self.button.SetFocus()
        self.owner._maybe_auto_test(evt)

