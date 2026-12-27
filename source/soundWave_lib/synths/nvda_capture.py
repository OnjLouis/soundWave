# -*- coding: utf-8 -*-
from __future__ import annotations

import ctypes
import os
import shutil
import sys
import tempfile
import threading
import time
import wave
from typing import Any, Dict, List, Optional

import synthDriverHandler
import ui
import wx

try:
    import nvwave
except Exception:
    nvwave = None

from soundWave_lib import runtime as _runtime
_runtime.bind(globals())

from soundWave_lib import voice_utils
from soundWave_lib.synths import google_tts
from soundWave_lib.synths import espeak as espeak_capture
from soundWave_lib.synths import loquendo
from soundWave_lib.synths import pocket_tts
from soundWave_lib.synths import prose2000

_NOKIA_TEXT_TRANSLATION = str.maketrans({
    "\u00a0": " ",
    "\u200b": "",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "-",
    "\u2022": " bullet ",
    "\u2026": "...",
    "\u25cf": " bullet ",
    "\u25e6": " bullet ",
})


def _uses_separate_nvda_synth_host(synth_name: str) -> bool:
    """Return whether the synth runs behind NVDA's separate process bridge."""
    try:
        import importlib

        synth_module = importlib.import_module(f"synthDrivers.{_resolve_synth_id(synth_name)}")
        synth_class = getattr(synth_module, "SynthDriver", None)
        return any(
            base.__module__.startswith("_bridge.clients.synthDriverHost")
            for base in getattr(synth_class, "__mro__", ())
        )
    except Exception:
        return False


def _reject_separate_nvda_synth_host(synth_name: str) -> None:
    if _uses_separate_nvda_synth_host(synth_name):
        raise RuntimeError(
            _(
                "SoundWave cannot safely capture this synthesizer because NVDA runs it in a separate "
                "32-bit speech host. Choose another synthesizer."
            )
        )


def _prepare_generic_capture_text(text: str, synth_name: str) -> str:
    compact_name = "".join(ch for ch in str(synth_name or "").casefold() if ch.isalnum())
    if compact_name in {"nokiatts", "nokiaklatt"}:
        return str(text or "").translate(_NOKIA_TEXT_TRANSLATION)
    return str(text or "")

# Keynote Gold / BestSpeech offline rendering + options
# ----------------------------

def _has_bestspeech() -> bool:
    try:
        import synthDrivers.bestspeech  # noqa: F401
        return True
    except Exception:
        return False


def _list_bestspeech_voices() -> List[str]:
    """Return BestSpeech voice IDs (e.g. 'fred')."""
    try:
        import synthDrivers.bestspeech as bs
        drv = bs.SynthDriver()
        try:
            m = drv._getAvailableVoices()
            # keys are voice ids
            return sorted([str(k) for k in (m or {}).keys()])
        finally:
            try:
                drv.terminate()
            except Exception:
                pass
    except Exception:
        return [
            "fred", "sara", "hary", "wendy", "dexter", "alien", "kit",
            "bruno", "ghost", "peeper", "dracula", "granny", "martha", "tim"
        ]


def _list_bestspeech_languages():
    """Return installed BestSpeech language ids and display names."""
    try:
        import synthDrivers.bestspeech as bs
        base_path = os.path.dirname(bs.__file__)
        result = []
        for language_id, details in (getattr(bs, "languages", {}) or {}).items():
            label, dll_name = str(details[0]), str(details[1])
            if os.path.isfile(os.path.join(base_path, dll_name)):
                result.append((str(language_id), label))
        if result:
            return result
    except Exception:
        pass
    return [("classic", _("Default"))]


def _wait_bestspeech_idle(module, cancel_evt, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    queue_obj = getattr(module, "bgQueue", None)
    while queue_obj is not None and int(getattr(queue_obj, "unfinished_tasks", 0) or 0) > 0:
        if cancel_evt.is_set():
            raise RuntimeError(_("Cancelled."))
        if time.time() >= deadline:
            raise RuntimeError(_("BestSpeech did not finish changing language."))
        time.sleep(0.02)


def _get_bestspeech_voice_defaults(voice: str = "fred") -> Dict[str, int]:
    """Read Keynote Gold defaults after the selected voice applies its preset."""
    defaults = {"rate": 90, "pitch": 50, "volume": 80}
    try:
        import synthDrivers.bestspeech as bs
        drv = bs.SynthDriver()
        try:
            try:
                drv.voice = str(voice or "fred")
            except Exception:
                pass
            for key in ("rate", "pitch", "volume"):
                try:
                    value = int(getattr(drv, key))
                    defaults[key] = max(0, min(100, value))
                except Exception:
                    pass
        finally:
            try:
                drv.terminate()
            except Exception:
                pass
    except Exception:
        pass
    return defaults


class _BestSpeechCapturePlayer:
    """A minimal nvwave.WavePlayer-like object that captures PCM instead of playing it."""

    def __init__(self, sample_rate: int = 11025):
        self.pcm = bytearray()
        self._on_done = None
        self.sample_rate = max(1, int(sample_rate or 11025))

    def feed(self, data, size, onDone=None):
        try:
            n = int(size or 0)
        except Exception:
            n = 0

        if onDone is not None:
            # Driver uses this to signal completion.
            self._on_done = onDone

        if n > 0 and data:
            try:
                self.pcm.extend(ctypes.string_at(data, n))
            except Exception:
                try:
                    # data may already be a bytes-like object
                    self.pcm.extend(bytes(data)[:n])
                except Exception:
                    pass
        else:
            # size==0 buffer; if completion callback is present, call it right away
            if onDone is not None:
                try:
                    onDone()
                except Exception:
                    pass

    def idle(self):
        # In the real driver this blocks until the wave player drains.
        # For capture, we don't need to block.
        return

    def stop(self):
        return

    def pause(self, switch):
        return

    def close(self):
        return


class _GenericCaptureWavePlayer:
    """Capture-only stand-in for nvwave.WavePlayer."""

    def __init__(self, channels=1, samplesPerSec=22050, bitsPerSample=16, **kwargs):
        self.channels = int(channels or 1)
        self.samplesPerSec = int(samplesPerSec or 22050)
        self.bitsPerSample = int(bitsPerSample or 16)
        self.pcm = bytearray()
        self.last_audio_ts = None
        self.done_evt = threading.Event()

    def feed(self, data, size=None, onDone=None):
        if data:
            try:
                if isinstance(data, (bytes, bytearray, memoryview)):
                    chunk = bytes(data)
                    if size is not None:
                        chunk = chunk[:int(size)]
                elif size is None:
                    chunk = bytes(data)
                else:
                    chunk = ctypes.string_at(data, int(size))
            except Exception:
                try:
                    chunk = bytes(data)
                    if size is not None:
                        chunk = chunk[:int(size)]
                except Exception:
                    chunk = b""
            if chunk:
                self.pcm.extend(chunk)
                self.last_audio_ts = time.time()
        if onDone is not None:
            try:
                onDone()
            except Exception:
                pass

    def idle(self):
        return

    def sync(self):
        return

    def waitDone(self):
        return

    def stop(self):
        return

    def pause(self, switch):
        return

    def setVolume(self, *args, **kwargs):
        return

    def close(self):
        self.done_evt.set()


def _make_capture_wave_player_factory(
    players: List[_GenericCaptureWavePlayer], original_wave_player=None, capture_synth_holder=None,
):
    construction_thread = threading.get_ident()

    def owns_player_call():
        if capture_synth_holder is None:
            return threading.get_ident() == construction_thread
        if capture_synth_holder.get("initializing") and threading.get_ident() == construction_thread:
            return True
        owner = capture_synth_holder.get("synth")
        if owner is None:
            return False
        # Lazy/replacement players can be created on the render driver's worker.
        # Match the exact instance, not its class: live NVDA may use the same synth.
        frame = sys._getframe(1)
        try:
            while frame is not None:
                if frame.f_locals.get("self") is owner:
                    return True
                frame = frame.f_back
            return False
        finally:
            del frame

    def _factory(*args, **kwargs):
        if not owns_player_call():
            if original_wave_player is None:
                raise RuntimeError(_("NVDA audio module is not available; generic capture cannot run."))
            return original_wave_player(*args, **kwargs)
        channels = kwargs.pop("channels", args[0] if len(args) > 0 else 1)
        samplesPerSec = kwargs.pop("samplesPerSec", args[1] if len(args) > 1 else 22050)
        bitsPerSample = kwargs.pop("bitsPerSample", args[2] if len(args) > 2 else 16)
        player = _GenericCaptureWavePlayer(
            channels=channels,
            samplesPerSec=samplesPerSec,
            bitsPerSample=bitsPerSample,
            **kwargs,
        )
        players.append(player)
        return player
    # NVDA resolves callbacks and reads/writes shared state through the global
    # WavePlayer class even inside real player methods. Forward that class
    # interface, not a snapshot of selected attributes, while routing creation.
    class _WavePlayerFactory(type):
        def __call__(cls, *args, **kwargs):
            return _factory(*args, **kwargs)

        def __getattr__(cls, name):
            return getattr(original_wave_player, name)

        def __setattr__(cls, name, value):
            setattr(original_wave_player, name, value)

        def __instancecheck__(cls, instance):
            return isinstance(instance, original_wave_player)

        def __subclasscheck__(cls, subclass):
            return issubclass(subclass, original_wave_player)

    return _WavePlayerFactory("WavePlayer", (), {})


def _snapshot_synth_settings(synth) -> Dict[str, Any]:
    snapshot: Dict[str, Any] = {}
    model_id, _models = _discover_model_setting(synth)
    language_id, _languages = _discover_language_setting(synth)
    for attr in (model_id, language_id, "voice", "variant", "language", "rate", "pitch", "volume"):
        if not attr or attr in snapshot:
            continue
        try:
            if hasattr(synth, attr):
                snapshot[attr] = getattr(synth, attr)
        except Exception:
            pass
    return snapshot


def _supported_setting_ids(synth) -> Optional[set]:
    """Return advertised setting IDs, or None when the driver has no usable metadata."""
    try:
        settings = getattr(synth, "supportedSettings")
    except Exception:
        return None
    if settings is None:
        return None
    try:
        return {
            str(getattr(setting, "id", "") or "")
            for setting in settings
            if str(getattr(setting, "id", "") or "")
        }
    except Exception:
        return None


def _supports_setting(synth, setting_id: str) -> bool:
    """Check an optional synth setting without leaking proxy property errors."""
    setting_ids = _supported_setting_ids(synth)
    if setting_ids is not None:
        return setting_id in setting_ids
    sentinel = object()
    return _safe_getattr(synth, setting_id, sentinel) is not sentinel


def _discover_language_setting(synth):
    """Return the synth setting id and values for an exposed language selector."""
    # Orpheus Native's availableLanguages is metadata, not a writable setting.
    if getattr(synth, "name", "") == "orpheusNative":
        return "", []
    candidates = []
    try:
        for setting in getattr(synth, "supportedSettings", ()) or ():
            setting_id = str(getattr(setting, "id", "") or "")
            if setting_id and (setting_id.lower() in ("language", "locale") or setting_id.lower().endswith("language")):
                candidates.append(setting_id)
    except Exception:
        pass
    if "language" not in candidates:
        candidates.append("language")
    for setting_id in candidates:
        available_name = "available" + setting_id[0].upper() + setting_id[1:] + "s"
        try:
            values = voice_utils.normalise_voice_infos(getattr(synth, available_name))
        except Exception:
            values = []
        if values:
            return setting_id, values
    return "", []


def _discover_model_setting(synth):
    """Only expose a model selector explicitly advertised by the driver."""
    if "model" not in (_supported_setting_ids(synth) or set()):
        return "", []
    values = voice_utils.normalise_voice_infos(_safe_getattr(synth, "availableModels", None))
    return ("model", values) if values else ("", [])


def _apply_selector_options(synth, opts):
    model = str(opts.get("model", "") or "")
    if model:
        model_id, values = _discover_model_setting(synth)
        ids = {voice_utils.voice_info_text(info, "id", "ID", "identifier", "name") for info in values}
        if model_id != opts.get("modelSettingId") or model not in ids:
            raise RuntimeError(_("The selected speech model is no longer available. Reopen the voice options."))
        setattr(synth, model_id, model)
    language_id = str(opts.get("languageSettingId", "") or "")
    # Model changes can replace both the language and voice catalogues.
    for attr, value in ((language_id, opts.get("language")), ("voice", opts.get("voice")), ("variant", opts.get("variant"))):
        if attr and value and hasattr(synth, attr):
            try:
                setattr(synth, attr, str(value))
            except Exception:
                pass


def _restore_synth_settings(synth, snapshot: Dict[str, Any]) -> None:
    for attr, value in (snapshot or {}).items():
        try:
            if hasattr(synth, attr):
                setattr(synth, attr, value)
        except Exception:
            pass


def _attach_rehnuma_player(synth, players):
    output = getattr(synth, "_output", None)
    factory = getattr(output, "_createPlayer", None)
    if not callable(factory) or not hasattr(output, "_player"):
        raise RuntimeError(_("This Rehnuma Awaz version does not support direct audio capture."))
    if output._player is not None:
        raise RuntimeError(_("Rehnuma Awaz initialized its audio player before capture could start."))

    class RehnumaPlayer(_GenericCaptureWavePlayer):
        def feed(self, data, onDone=None):
            # Unlike NVDA's WavePlayer, Rehnuma has no byte-count argument.
            super().feed(data, onDone=onDone)

    def create(sample_rate):
        player = RehnumaPlayer(samplesPerSec=sample_rate)
        players.append(player)
        return player

    output._createPlayer = create

    def restore():
        if getattr(output, "_createPlayer", None) is create:
            output._createPlayer = factory

    return restore


def _prepare_rehnuma_voice(synth, voice="", *, list_all=False):
    if not isinstance(getattr(synth, "englishSynth", None), str):
        raise RuntimeError(_("This Rehnuma Awaz version does not support direct audio capture."))
    # Keep both languages inside Rehnuma. A directly selected English voice
    # requires its single-voice mode, which also exposes it in the chooser.
    if list_all or synth.englishSynth == "off":
        synth.englishSynth = "off"
    else:
        synth.englishSynth = synth.name
        if voice and voice in synth.availableEnglishvoices:
            synth.englishSynth = "off"
    if synth.englishSynth not in {synth.name, "off"}:
        raise RuntimeError(_("Rehnuma Awaz could not select its own voice for audio capture."))


def _wait_for_rehnuma_voice(synth, cancel_evt):
    # The driver can otherwise speak with the previous voice while a new
    # one loads, or defer the request to the GUI thread during a preview.
    selected = getattr(synth, "_selectedVoiceIds", None)
    loaded = getattr(synth, "isVoiceLoaded", None)
    if not callable(selected) or not callable(loaded):
        raise RuntimeError(_("This Rehnuma Awaz version does not support direct audio capture."))
    voices = selected()
    deadline = time.monotonic() + min(15.0, float(TIMEOUT_SECONDS))
    while voices and not all(loaded(voice) for voice in voices):
        if cancel_evt.wait(0.05):
            raise RuntimeError(_("Cancelled."))
        if time.monotonic() >= deadline:
            raise RuntimeError(_("Rehnuma Awaz did not load the selected voices."))
    if not voices:
        raise RuntimeError(_("Rehnuma Awaz did not load the selected voices."))


def _render_with_nvda_generic_capture(
    text: str,
    out_wav: str,
    synth_name: str,
    cancel_evt: Optional[threading.Event] = None,
    progress: Optional[Dict[str, Any]] = None,
    opts: Optional[Dict[str, Any]] = None,
    *,
    raw_text: bool = False,
) -> str:
    """Best-effort generic capture using NVDA's normal synth driver audio path.

    This works for drivers that create an nvwave.WavePlayer while the driver is
    instantiated or while speech is generated. It is intentionally a fallback
    path: synth-specific renderers can still be faster or more exact.
    """
    if espeak_capture.is_espeak_synth(synth_name):
        return espeak_capture.render_to_wav(text, out_wav, opts=opts, cancel_evt=cancel_evt, progress=progress)
    if nvwave is None:
        raise RuntimeError(_("NVDA audio module is not available; generic capture cannot run."))
    _reject_separate_nvda_synth_host(synth_name)
    cancel_evt = cancel_evt or threading.Event()
    if not out_wav.lower().endswith(".wav"):
        out_wav += ".wav"

    players: List[_GenericCaptureWavePlayer] = []
    old_wave_player = getattr(nvwave, "WavePlayer", None)
    synth = None
    done_evt = threading.Event()
    saw_done_notification = False
    expects_done_notification = False
    is_google_tts = google_tts.is_google_tts_synth(synth_name)
    is_pocket_tts = pocket_tts.is_pocket_tts_synth(synth_name)
    is_rehnuma = (synth_name or "").casefold() == "rehnuma_voices"
    original_settings: Dict[str, Any] = {}
    capture_factory = None
    restore_player = None

    def _on_synth_done(synth=None, **kwargs):
        nonlocal saw_done_notification
        if synth is None:
            return
        if synth is not None and synth is current_synth_holder.get("synth"):
            saw_done_notification = True
            done_evt.set()

    current_synth_holder = {"synth": None, "initializing": True}
    try:
        if is_rehnuma and cancel_evt.is_set():
            raise RuntimeError(_("Cancelled."))
        if not (is_google_tts or is_pocket_tts or is_rehnuma):
            capture_factory = _make_capture_wave_player_factory(players, old_wave_player, current_synth_holder)
            nvwave.WavePlayer = capture_factory
        try:
            synth = _get_synth_instance(synth_name)
            current_synth_holder["synth"] = synth
        finally:
            current_synth_holder["initializing"] = False
        if synth is None or not hasattr(synth, "speak"):
            raise RuntimeError(_("Couldn't create NVDA synth instance for %s.") % synth_name)
        if is_rehnuma:
            restore_player = _attach_rehnuma_player(synth, players)
            _prepare_rehnuma_voice(synth, (opts or {}).get("voice"))
        else:
            original_settings = _snapshot_synth_settings(synth)
        if (synth_name or "").lower() == "worldvoice" and not hasattr(synth, "_voiceManager"):
            raise RuntimeError(
                _(
                    "WorldVoice did not initialize its voice manager. Its workspace engines appear to be missing "
                    "or failing to load; see the NVDA log for the missing WorldVoice-workspace DLLs."
                )
            )
        if is_google_tts:
            return google_tts.render_to_wav(text, out_wav, synth, opts=opts, progress=progress, cancel_evt=cancel_evt)
        if is_pocket_tts:
            return pocket_tts.render_to_wav(text, out_wav, synth, opts=opts, progress=progress, cancel_evt=cancel_evt)
        if opts:
            _apply_selector_options(synth, opts)
            if synth_name == "orpheusNative":
                for name, value in opts.get("orpheusSettings", {}).items():
                    setattr(synth, name, value)
            for attr, default in (("rate", 50), ("pitch", 50), ("volume", 100)):
                try:
                    if attr in opts and hasattr(synth, attr):
                        value = opts[attr] if is_rehnuma or synth_name == "orpheusNative" else (opts[attr] or default)
                        value = int(value)
                        setattr(synth, attr, max(0, min(100, value)) if attr == "volume" else value)
                except Exception:
                    pass
        if is_rehnuma:
            if opts and opts.get("voice") and synth.voice != opts["voice"]:
                raise RuntimeError(_("The selected Rehnuma Awaz voice is no longer available. Reopen the voice options."))
            if opts and "rateBoost" in opts:
                synth.rateBoost = bool(opts["rateBoost"])
            _wait_for_rehnuma_voice(synth, cancel_evt)
            if cancel_evt.is_set():
                raise RuntimeError(_("Cancelled."))
        try:
            expects_done_notification = synthDriverHandler.synthDoneSpeaking in (getattr(synth, "supportedNotifications", set()) or set())
        except Exception:
            expects_done_notification = False
        try:
            synthDriverHandler.synthDoneSpeaking.register(_on_synth_done)
        except Exception:
            if is_rehnuma:
                raise
        capture_text = text if raw_text else _prepare_generic_capture_text(text, synth_name)
        synth.speak([capture_text])

        fallback_quiet_seconds = max(8.0, min(30.0, len(text or "") / 1000.0))
        deadline = time.time() + float(TIMEOUT_SECONDS)
        while time.time() < deadline:
            if cancel_evt.is_set():
                try:
                    synth.cancel()
                except Exception:
                    pass
                raise RuntimeError(_("Cancelled."))
            capture_players = players
            total_bytes = sum(len(p.pcm) for p in capture_players)
            last_audio = max([p.last_audio_ts or 0 for p in capture_players] or [0])
            if progress is not None:
                progress["bytes"] = total_bytes
                progress["last_audio_ts"] = last_audio or None
                if capture_players:
                    progress["pcm_rate"] = int(capture_players[0].samplesPerSec)
                    progress["channels"] = int(capture_players[0].channels)
                    progress["sampwidth"] = int(capture_players[0].bitsPerSample // 8)
            if total_bytes > 0 and done_evt.is_set():
                break
            if total_bytes == 0 and done_evt.is_set():
                break
            # Some older/nonstandard synths may not notify synthDoneSpeaking.
            # Keep this as a conservative fallback only; short quiet gaps are
            # common in long renders and must not be treated as completion.
            if total_bytes > 0 and not is_rehnuma and not expects_done_notification and not saw_done_notification and last_audio and time.time() - last_audio >= fallback_quiet_seconds:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError(_("Generic NVDA capture timed out."))
    finally:
        try:
            synthDriverHandler.synthDoneSpeaking.unregister(_on_synth_done)
        except Exception:
            pass
        try:
            if capture_factory is not None and getattr(nvwave, "WavePlayer", None) is capture_factory:
                nvwave.WavePlayer = old_wave_player
        except Exception:
            pass
        if synth is not None:
            _restore_synth_settings(synth, original_settings)
            try:
                synth.cancel()
            except Exception:
                pass
            try:
                synth.terminate()
            except Exception:
                pass
        if restore_player is not None:
            restore_player()
        current_synth_holder["synth"] = None

    if is_rehnuma and cancel_evt.is_set():
        raise RuntimeError(_("Cancelled."))
    active = [p for p in players if p.pcm]
    if not active:
        raise RuntimeError(
            _("Generic NVDA capture produced no audio. This synth may not use NVDA's WavePlayer path.")
        )
    first = active[0]
    expected = (first.channels, first.samplesPerSec, first.bitsPerSample)
    for player in active:
        fmt = (player.channels, player.samplesPerSec, player.bitsPerSample)
        if fmt != expected:
            raise RuntimeError(_("Generic NVDA capture saw mixed audio formats between player instances."))

    with wave.open(out_wav, "wb") as wf:
        wf.setnchannels(first.channels)
        wf.setsampwidth(max(1, first.bitsPerSample // 8))
        wf.setframerate(first.samplesPerSec)
        for player in active:
            wf.writeframes(bytes(player.pcm))

    return "Rehnuma Awaz direct capture" if is_rehnuma else "NVDA generic capture"


def _render_with_bestspeech_offline(
    text: str,
    out_wav: str,
    voice: str = "fred",
    rate: int = 90,
    pitch: int = 50,
    volume: int = 100,
    rate_boost: bool = False,
    language: str = "classic",
    cancel_evt: Optional[threading.Event] = None,
    progress: Optional[Dict[str, Any]] = None,
) -> str:
    """Render through BestSpeech's speech path while replacing only its audio player."""
    cancel_evt = cancel_evt or threading.Event()
    if not out_wav.lower().endswith(".wav"):
        out_wav += ".wav"

    if ctypes is None:
        raise RuntimeError(_("ctypes not available; cannot render BestSpeech."))

    try:
        import synthDrivers.bestspeech as bs
    except Exception as e:
        raise RuntimeError(_("BestSpeech addon not installed (synthDrivers.bestspeech not found).")) from e

    class _CaptureSynthDriver(bs.SynthDriver):
        def _createPlayer(self, sampleRate):
            self.player = _BestSpeechCapturePlayer(sample_rate=sampleRate or 11025)

        def _stopEngine(self):
            helper = getattr(self, "_helper", None)
            streams = []
            if helper is not None:
                streams = [
                    stream
                    for stream in (
                        getattr(helper, "stdin", None),
                        getattr(helper, "stdout", None),
                        getattr(helper, "stderr", None),
                    )
                    if stream is not None
                ]
            try:
                return super()._stopEngine()
            finally:
                for stream in streams:
                    try:
                        stream.close()
                    except Exception:
                        pass

    drv = _CaptureSynthDriver()
    done_evt = threading.Event()

    try:
        try:
            if language and hasattr(drv, "bstlanguage"):
                drv.bstlanguage = str(language)
                _wait_bestspeech_idle(bs, cancel_evt)
        except RuntimeError:
            raise
        except Exception:
            pass

        # Apply options (voice id is what the addon expects)
        try:
            drv.voice = str(voice or "fred")
        except Exception:
            pass
        try:
            drv.rate = int(rate)
        except Exception:
            pass
        try:
            drv.pitch = max(0, min(100, int(pitch)))
        except Exception:
            pass
        try:
            drv.volume = max(0, min(100, int(volume)))
        except Exception:
            pass
        try:
            drv.rateBoost = bool(rate_boost)
        except Exception:
            # some addon versions expose rateBoost only as internal field
            try:
                drv._rateBoost = bool(rate_boost)
            except Exception:
                pass

        cap = drv.player
        if not isinstance(cap, _BestSpeechCapturePlayer):
            raise RuntimeError(_("BestSpeech did not initialize its capture player."))
        orig_feed = cap.feed

        def _feed(data, size, onDone=None):
            if cancel_evt.is_set():
                return
            if onDone is not None:
                def _done_wrapper():
                    try:
                        onDone()
                    finally:
                        done_evt.set()
                return orig_feed(data, size, onDone=_done_wrapper)
            return orig_feed(data, size, onDone=None)

        cap.feed = _feed  # type: ignore
        drv.speak([text or ""])

        deadline = time.time() + float(TIMEOUT_SECONDS)
        while not done_evt.is_set():
            if cancel_evt.is_set():
                try:
                    drv.cancel()
                except Exception:
                    pass
                raise RuntimeError(_("Cancelled."))
            if time.time() >= deadline:
                try:
                    drv.cancel()
                except Exception:
                    pass
                raise RuntimeError(_("BestSpeech render timed out."))
            time.sleep(0.02)

        pcm = bytes(cap.pcm)
        if not pcm:
            raise RuntimeError(_("BestSpeech produced no audio (no callback data)."))

        with wave.open(out_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(cap.sample_rate)
            wf.writeframes(pcm)

        return "BestSpeech"
    finally:
        try:
            drv.terminate()
        except Exception:
            pass


class GenericNvdaOptionsDialog(wx.Dialog):
    SAMPLE_TEXT = "This is a soundWave test."

    def _selector_labels(self):
        if self.synth_id == "orpheusNative":
            return _("&Language:"), _("&Voice:")
        return _("&Voice:"), _("Varia&nt:")

    def __init__(self, parent, synth_id: str, synth_label: str):
        super().__init__(
            parent,
            title=_("soundWave - {synth} options").format(synth=synth_label),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self.synth_id = synth_id
        self.synth_label = synth_label or synth_id or "NVDA synth"
        self.is_google_tts = google_tts.is_google_tts_synth("%s %s" % (self.synth_id, self.synth_label))
        self.is_loquendo = loquendo.is_loquendo_synth(self.synth_id, self.synth_label)
        self.is_prose2000 = prose2000.is_prose2000_synth(self.synth_id, self.synth_label)
        self.cfg_prefix = "genericNvda_" + _safe_config_key(self.synth_id)
        self.synth = None
        self.voices: List[object] = []
        self.variants: List[object] = []
        self.languages: List[object] = []
        self.languageSettingId = ""
        self.models: List[object] = []
        self.modelSettingId = ""
        self._populating = False
        self._rehnumaPreviewCancel = None
        self._rehnumaPendingPreview = None

        self.synth = loquendo.create_options_facade() if self.is_loquendo else _get_synth_instance(self.synth_id)
        if self.synth is None:
            raise RuntimeError(_("{synth} could not be initialized.").format(synth=self.synth_label))
        if self.synth_id.casefold() == "rehnuma_voices":
            try:
                _prepare_rehnuma_voice(self.synth, list_all=True)
            except Exception:
                self.Destroy()
                raise
        if self.synth_id.lower() == "worldvoice" and not hasattr(self.synth, "_voiceManager"):
            raise RuntimeError(
                _(
                    "WorldVoice did not initialize its voice manager. The NVDA log shows missing "
                    "WorldVoice-workspace engine DLLs, so SoundWave cannot render it until WorldVoice itself loads cleanly."
                )
            )

        panel = wx.Panel(self)
        root = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(rows=0, cols=2, vgap=8, hgap=8)
        grid.AddGrowableCol(1, 1)

        self.modelLabel = wx.StaticText(panel, label=_("&Model:"))
        self.modelChoice = wx.Choice(panel)
        self.modelSettingId, self.models = _discover_model_setting(self.synth)
        if self.models:
            grid.Add(self.modelLabel, 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(self.modelChoice, 1, wx.EXPAND)
        else:
            self.modelLabel.Hide()
            self.modelChoice.Hide()
        self.languageLabel = wx.StaticText(panel, label=_("&Language:"))
        self.languageChoice = wx.Choice(panel)
        voice_label, variant_label = self._selector_labels()
        self.voiceLabel = wx.StaticText(panel, label=voice_label)
        self.voiceChoice = wx.Choice(panel)
        self.variantLabel = wx.StaticText(panel, label=variant_label)
        self.variantChoice = wx.Choice(panel)
        if self.is_prose2000:
            self.languageLabel.Hide()
            self.languageChoice.Hide()
            self.voiceLabel.Hide()
            self.voiceChoice.Hide()
            self.variantLabel.Hide()
            self.variantChoice.Hide()
        else:
            grid.Add(self.languageLabel, 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(self.languageChoice, 1, wx.EXPAND)
            grid.Add(self.voiceLabel, 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(self.voiceChoice, 1, wx.EXPAND)
            grid.Add(self.variantLabel, 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(self.variantChoice, 1, wx.EXPAND)

        grid.Add(wx.StaticText(panel, label=_("&Rate:")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.rateSpin = wx.SpinCtrl(panel, min=0, max=100, initial=int(_cfg_get(self.cfg_prefix + "_rate", _safe_getattr(self.synth, "rate", 50) or 50)))
        grid.Add(self.rateSpin, 0, wx.EXPAND)

        self.rateBoostChk = None
        if _supports_setting(self.synth, "rateBoost"):
            grid.Add(wx.StaticText(panel, label=_("Rate &boost:")), 0, wx.ALIGN_CENTER_VERTICAL)
            self.rateBoostChk = wx.CheckBox(panel)
            self.rateBoostChk.SetValue(bool(_cfg_get_bool(self.cfg_prefix + "_rateBoost", _safe_getattr(self.synth, "rateBoost", False))))
            grid.Add(self.rateBoostChk, 0, wx.EXPAND)

        grid.Add(wx.StaticText(panel, label=_("&Pitch:")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.pitchSpin = wx.SpinCtrl(panel, min=0, max=100, initial=int(_cfg_get(self.cfg_prefix + "_pitch", _safe_getattr(self.synth, "pitch", 50) or 50)))
        grid.Add(self.pitchSpin, 0, wx.EXPAND)

        grid.Add(wx.StaticText(panel, label=_("Vol&ume:")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.volumeSpin = wx.SpinCtrl(panel, min=0, max=100, initial=int(_cfg_get(self.cfg_prefix + "_volume", _safe_getattr(self.synth, "volume", 100) or 100)))
        grid.Add(self.volumeSpin, 0, wx.EXPAND)

        self.orpheusSettings = None
        if self.synth_id == "orpheusNative":
            from soundWave_lib.synths.orpheus_native import Settings
            self.orpheusSettings = Settings(self, panel, grid)

        self.eosSpin = None
        if _supports_setting(self.synth, "eosThreshold"):
            grid.Add(wx.StaticText(panel, label=_("&EOS sensitivity:")), 0, wx.ALIGN_CENTER_VERTICAL)
            self.eosSpin = wx.SpinCtrl(
                panel,
                min=0,
                max=100,
                initial=int(_cfg_get(self.cfg_prefix + "_eosThreshold", _safe_getattr(self.synth, "eosThreshold", 50) or 50)),
            )
            grid.Add(self.eosSpin, 0, wx.EXPAND)

        self.flowStepsSpin = None
        if _supports_setting(self.synth, "lsdSteps"):
            grid.Add(wx.StaticText(panel, label=_("&Flow steps:")), 0, wx.ALIGN_CENTER_VERTICAL)
            self.flowStepsSpin = wx.SpinCtrl(
                panel,
                min=1,
                max=10,
                initial=int(_cfg_get(self.cfg_prefix + "_lsdSteps", _safe_getattr(self.synth, "lsdSteps", 10) or 10)),
            )
            grid.Add(self.flowStepsSpin, 0, wx.EXPAND)

        root.Add(grid, 1, wx.ALL | wx.EXPAND, 10)
        default_auto_test = google_tts.DEFAULT_AUTO_TEST if self.is_google_tts else True
        self.autoSpeakCB = _add_autospeak_checkbox(panel, root, self.cfg_prefix + "_autoTest", default=default_auto_test)

        buttons = wx.StdDialogButtonSizer()
        self.testBtn = wx.Button(panel, label=_("&Test"))
        self.helpBtn = _create_help_button(panel)
        ok = wx.Button(panel, wx.ID_OK)
        cancel = wx.Button(panel, wx.ID_CANCEL)
        buttons.AddButton(self.testBtn)
        buttons.AddButton(self.helpBtn)
        buttons.AddButton(ok)
        buttons.AddButton(cancel)
        buttons.Realize()
        root.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 10)

        self._populate_models()
        self._populate_languages()
        self._populate_voices()
        self._populate_variants()

        panel.SetSizer(root)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizerAndFit(outer)
        self.SetMinSize((460, self.GetSize().height))

        self.modelChoice.Bind(wx.EVT_CHOICE, self._on_model_changed)
        self.languageChoice.Bind(wx.EVT_CHOICE, self._on_language_changed)
        self.voiceChoice.Bind(wx.EVT_CHOICE, self._on_voice_changed)
        self.variantChoice.Bind(wx.EVT_CHOICE, self._maybe_auto_test)
        self.rateSpin.Bind(wx.EVT_SPINCTRL, self._maybe_auto_test)
        if self.rateBoostChk is not None:
            self.rateBoostChk.Bind(wx.EVT_CHECKBOX, self._maybe_auto_test)
        self.pitchSpin.Bind(wx.EVT_SPINCTRL, self._maybe_auto_test)
        self.volumeSpin.Bind(wx.EVT_SPINCTRL, self._maybe_auto_test)
        if self.eosSpin is not None:
            self.eosSpin.Bind(wx.EVT_SPINCTRL, self._maybe_auto_test)
        if self.flowStepsSpin is not None:
            self.flowStepsSpin.Bind(wx.EVT_SPINCTRL, self._maybe_auto_test)
        self.testBtn.Bind(wx.EVT_BUTTON, self._on_test)
        _bind_numeric_page_keys(self.rateSpin, 0, 100, page_step=10, callback=self._maybe_auto_test)
        _bind_numeric_page_keys(self.pitchSpin, 0, 100, page_step=10, callback=self._maybe_auto_test)
        _bind_numeric_page_keys(self.volumeSpin, 0, 100, page_step=10, callback=self._maybe_auto_test)
        if self.eosSpin is not None:
            _bind_numeric_page_keys(self.eosSpin, 0, 100, page_step=10, callback=self._maybe_auto_test)
        if self.flowStepsSpin is not None:
            _bind_numeric_page_keys(self.flowStepsSpin, 1, 10, page_step=2, callback=self._maybe_auto_test)

    def Destroy(self):
        if self._rehnumaPreviewCancel is not None:
            self._rehnumaPreviewCancel.set()
        self._rehnumaPendingPreview = None
        try:
            if self.synth is not None and not self.is_loquendo:
                self.synth.terminate()
        except Exception:
            pass
        return super().Destroy()

    def _append_choice(self, ctrl, label: str, value: str):
        try:
            ctrl.Append(label, value)
        except Exception:
            ctrl.Append(label)

    def _choice_value(self, ctrl) -> str:
        idx = ctrl.GetSelection()
        if idx < 0:
            return ""
        try:
            return str(ctrl.GetClientData(idx) or "")
        except Exception:
            return ""

    def _populate_models(self):
        self.modelChoice.Clear()
        self.modelSettingId, self.models = _discover_model_setting(self.synth)
        if not self.models:
            return
        current = str(_safe_getattr(self.synth, self.modelSettingId, "") or "")
        saved = str(_cfg_get(self.cfg_prefix + "_model", current) or current)
        ids = [voice_utils.voice_info_text(info, "id", "ID", "identifier", "name") for info in self.models]
        selected = ids.index(saved) if saved in ids else (ids.index(current) if current in ids else 0)
        for info, value in zip(self.models, ids):
            self._append_choice(self.modelChoice, voice_utils.voice_choice_label(info, fallback=value), value)
        self.modelChoice.SetSelection(selected)
        setattr(self.synth, self.modelSettingId, self._choice_value(self.modelChoice))

    def _populate_voices(self, use_saved=True):
        self._populating = True
        try:
            self.voiceChoice.Clear()
            self.voices = voice_utils.normalise_voice_infos(_safe_getattr(self.synth, "availableVoices", None))
            if self.is_google_tts:
                installed = google_tts.installed_voice_ids(self.synth)
                self.voices = [
                    vi for vi in self.voices
                    if (voice_utils.voice_info_text(vi, "id", "ID", "identifier", "name") or "") in installed
                ]
            current = _safe_getattr(self.synth, "voice", "") or ""
            saved = str((_cfg_get(self.cfg_prefix + "_voice", current) if use_saved else current) or "")
            selected = 0
            if not self.voices:
                label = _("No installed Google TTS voices found") if self.is_google_tts else _("Default")
                self._append_choice(self.voiceChoice, label, "")
            for i, vi in enumerate(self.voices):
                vid = voice_utils.voice_info_text(vi, "id", "ID", "identifier", "name") or str(i)
                if getattr(self.synth, "name", "") == "orpheusNative":
                    label = voice_utils.voice_info_text(vi, "displayName", "name") or vid
                else:
                    label = voice_utils.voice_choice_label(vi, fallback=f"Voice {i + 1}")
                self._append_choice(self.voiceChoice, label, vid)
                if saved and vid == saved:
                    selected = i
            self.voiceChoice.SetSelection(selected if self.voiceChoice.GetCount() else wx.NOT_FOUND)
        finally:
            self._populating = False

    def _populate_languages(self, use_saved=True):
        self._populating = True
        try:
            self.languageChoice.Clear()
            self.languageSettingId, self.languages = _discover_language_setting(self.synth)
            self.languageLabel.Show(bool(self.languages))
            self.languageChoice.Show(bool(self.languages))
            if not self.languages or not self.languageSettingId:
                return
            current = _safe_getattr(self.synth, self.languageSettingId, "") or ""
            saved = str((_cfg_get(self.cfg_prefix + "_language", current) if use_saved else current) or "")
            selected = 0
            for i, info in enumerate(self.languages):
                value = voice_utils.voice_info_text(info, "id", "ID", "identifier", "name") or str(i)
                label = voice_utils.voice_choice_label(info, fallback=value)
                self._append_choice(self.languageChoice, label, value)
                if saved and value == saved:
                    selected = i
            self.languageChoice.SetSelection(selected if self.languageChoice.GetCount() else wx.NOT_FOUND)
            language = self._choice_value(self.languageChoice)
            if language:
                try:
                    setattr(self.synth, self.languageSettingId, language)
                except Exception:
                    pass
        finally:
            self._populating = False

    def _populate_variants(self):
        self._populating = True
        try:
            voice = self._choice_value(self.voiceChoice)
            if voice and hasattr(self.synth, "voice"):
                try:
                    self.synth.voice = voice
                except Exception:
                    pass
            self.variantChoice.Clear()
            self.variants = voice_utils.normalise_voice_infos(_safe_getattr(self.synth, "availableVariants", None))
            saved = str(_cfg_get(self.cfg_prefix + "_variant", _safe_getattr(self.synth, "variant", "") or "") or "")
            selected = 0
            if not self.variants:
                self._append_choice(self.variantChoice, _("Default"), "")
            for i, vi in enumerate(self.variants):
                vid = voice_utils.voice_info_text(vi, "id", "ID", "identifier", "name") or str(i)
                label = voice_utils.voice_choice_label(vi, fallback=f"Variant {i + 1}")
                self._append_choice(self.variantChoice, label, vid)
                if saved and vid == saved:
                    selected = i
            self.variantChoice.SetSelection(selected if self.variantChoice.GetCount() else wx.NOT_FOUND)
        finally:
            self._populating = False

    def _on_voice_changed(self, evt=None):
        self._populate_variants()
        self._maybe_auto_test(evt)

    def _on_model_changed(self, evt=None):
        model = self._choice_value(self.modelChoice)
        if not model or not self.modelSettingId:
            return
        setattr(self.synth, self.modelSettingId, model)
        self._populate_languages(use_saved=False)
        self._populate_voices(use_saved=False)
        self._populate_variants()
        self.Layout()
        self._maybe_auto_test(evt)

    def _on_language_changed(self, evt=None):
        language = self._choice_value(self.languageChoice)
        if language and self.languageSettingId:
            try:
                setattr(self.synth, self.languageSettingId, language)
            except Exception:
                pass
        self._populate_voices(use_saved=False)
        self._populate_variants()
        self._maybe_auto_test(evt)

    def _maybe_auto_test(self, evt=None):
        if self._populating:
            return
        try:
            if self.is_google_tts and not google_tts.ALLOW_AUTO_TEST:
                return
        except Exception:
            return
        try:
            if self.autoSpeakCB.GetValue():
                self._on_test(None, quiet=True)
        except Exception:
            pass

    def _on_test(self, evt=None, quiet: bool = False):
        if self.synth_id.casefold() == "rehnuma_voices":
            self._rehnumaPendingPreview = (self.get_options(persist=False), quiet)
            if self._rehnumaPreviewCancel is not None:
                self._rehnumaPreviewCancel.set()
            else:
                self._start_rehnuma_preview()
            return
        tmp_dir = tempfile.mkdtemp(prefix="soundWave_generic_test_")
        tmp_wav = os.path.join(tmp_dir, "test.wav")
        try:
            opts = self.get_options(persist=False)
            if self.is_prose2000:
                prose2000.render_to_wav(
                    self.SAMPLE_TEXT,
                    tmp_wav,
                    cancel_evt=threading.Event(),
                    progress={},
                    opts=opts,
                )
            elif self.is_google_tts:
                if not google_tts.ALLOW_MANUAL_TEST:
                    ui.message(_("Test is not available for this synthesizer."))
                    return
                google_tts.render_to_wav(
                    self.SAMPLE_TEXT,
                    tmp_wav,
                    self.synth,
                    opts=opts,
                    progress={},
                    cancel_evt=threading.Event(),
                )
            elif self.is_loquendo:
                loquendo.render_to_wav(
                    self.SAMPLE_TEXT,
                    tmp_wav,
                    opts=opts,
                    progress={},
                    cancel_evt=threading.Event(),
                )
            else:
                _render_with_nvda_generic_capture(
                    self.SAMPLE_TEXT,
                    tmp_wav,
                    self.synth_id,
                    cancel_evt=threading.Event(),
                    progress={},
                    opts=opts,
                )
            _play_wav(tmp_wav)
            _defer_delete_dir(tmp_dir, tmp_wav)
        except Exception as e:
            try:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass
            if not quiet:
                _error(str(e))

    def _start_rehnuma_preview(self):
        opts, quiet = self._rehnumaPendingPreview
        self._rehnumaPendingPreview = None
        cancel = self._rehnumaPreviewCancel = threading.Event()
        synth_id, sample = self.synth_id, self.SAMPLE_TEXT

        def finish(folder, output, error):
            self._rehnumaPreviewCancel = None
            try:
                if not cancel.is_set():
                    if error:
                        if not quiet:
                            _error(error)
                    else:
                        _play_wav(output)
                        _defer_delete_dir(folder, output)
                        folder = None
            except Exception as exc:
                if not quiet:
                    _error(str(exc))
            finally:
                if folder:
                    shutil.rmtree(folder, ignore_errors=True)
                if self._rehnumaPendingPreview is not None:
                    self._start_rehnuma_preview()

        def render():
            folder = output = None
            error = ""
            try:
                folder = tempfile.mkdtemp(prefix="soundWave_generic_test_")
                output = os.path.join(folder, "test.wav")
                _render_with_nvda_generic_capture(sample, output, synth_id, cancel_evt=cancel, opts=opts)
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            if cancel.is_set() and folder:
                shutil.rmtree(folder, ignore_errors=True)
                folder = None
            wx.CallAfter(finish, folder, output, error)

        threading.Thread(target=render, name="soundWave-Rehnuma-preview", daemon=True).start()

    def get_options(self, persist: bool = True) -> Dict[str, Any]:
        opts = {
            "modelSettingId": self.modelSettingId,
            "model": self._choice_value(self.modelChoice),
            "modelLabel": _choice_label(self.modelChoice),
            "voice": self._choice_value(self.voiceChoice),
            "voiceLabel": _choice_label(self.voiceChoice),
            "languageSettingId": self.languageSettingId,
            "language": self._choice_value(self.languageChoice),
            "languageLabel": _choice_label(self.languageChoice),
            "variant": self._choice_value(self.variantChoice),
            "variantLabel": _choice_label(self.variantChoice),
            "rate": int(self.rateSpin.GetValue()),
            "pitch": int(self.pitchSpin.GetValue()),
            "volume": max(0, min(100, int(self.volumeSpin.GetValue()))),
            "autoTest": bool(self.autoSpeakCB.GetValue()),
        }
        if self.eosSpin is not None:
            opts["eosThreshold"] = max(0, min(100, int(self.eosSpin.GetValue())))
        if self.flowStepsSpin is not None:
            opts["lsdSteps"] = max(1, min(10, int(self.flowStepsSpin.GetValue())))
        if self.synth_id == "orpheusNative":
            opts["languageLabel"] = opts["voiceLabel"]
            opts["voiceLabel"] = opts["variantLabel"]
            opts["orpheusSettings"] = self.orpheusSettings.options(persist)
        if self.rateBoostChk is not None:
            opts["rateBoost"] = bool(self.rateBoostChk.GetValue())
        if persist:
            _cfg_set(self.cfg_prefix + "_model", opts["model"])
            _cfg_set(self.cfg_prefix + "_voice", opts["voice"])
            _cfg_set(self.cfg_prefix + "_languageSettingId", opts["languageSettingId"])
            _cfg_set(self.cfg_prefix + "_language", opts["language"])
            _cfg_set(self.cfg_prefix + "_variant", opts["variant"])
            _cfg_set(self.cfg_prefix + "_rate", int(opts["rate"]))
            if "rateBoost" in opts:
                _cfg_set(self.cfg_prefix + "_rateBoost", bool(opts["rateBoost"]))
            _cfg_set(self.cfg_prefix + "_pitch", int(opts["pitch"]))
            _cfg_set(self.cfg_prefix + "_volume", int(opts["volume"]))
            if "eosThreshold" in opts:
                _cfg_set(self.cfg_prefix + "_eosThreshold", int(opts["eosThreshold"]))
            if "lsdSteps" in opts:
                _cfg_set(self.cfg_prefix + "_lsdSteps", int(opts["lsdSteps"]))
            _cfg_set(self.cfg_prefix + "_autoTest", bool(opts["autoTest"]))
        return opts

class BestSpeechOptionsDialog(wx.Dialog):
    SAMPLE_TEXT = "This is a soundWave test."

    def __init__(self, parent, initial: Optional[dict] = None):
        super().__init__(parent, title=_("soundWave - Keynote Gold options"))
        initial = initial or {}

        self.languages = _list_bestspeech_languages()
        self.voices = _list_bestspeech_voices()
        saved_language = str(initial.get("language", _cfg_get("bestspeechLanguage", "classic") or "classic") or "classic")
        saved_voice = str(initial.get("voice", _cfg_get("bestspeechVoice", "") or "") or "")
        if not saved_voice and self.voices:
            saved_voice = self.voices[0]
        voice_defaults = _get_bestspeech_voice_defaults(saved_voice or "fred")
        tone_settings_current = bool(_cfg_get_bool("bestspeechToneSettingsCurrent", False))
        initial_rate = int(initial.get("rate", _cfg_get("bestspeechRate", voice_defaults.get("rate", 90)) or voice_defaults.get("rate", 90)) or voice_defaults.get("rate", 90))
        if tone_settings_current:
            initial_pitch = int(initial.get("pitch", _cfg_get("bestspeechPitch", voice_defaults.get("pitch", 50)) or voice_defaults.get("pitch", 50)) or voice_defaults.get("pitch", 50))
            initial_volume = int(initial.get("volume", _cfg_get("bestspeechVolume", voice_defaults.get("volume", 80)) or voice_defaults.get("volume", 80)) or voice_defaults.get("volume", 80))
        else:
            initial_pitch = int(initial.get("pitch", voice_defaults.get("pitch", 50)) or voice_defaults.get("pitch", 50))
            initial_volume = int(initial.get("volume", voice_defaults.get("volume", 80)) or voice_defaults.get("volume", 80))

        sizer = wx.BoxSizer(wx.VERTICAL)

        language_row = wx.BoxSizer(wx.HORIZONTAL)
        language_row.Add(wx.StaticText(self, label=_("&Language:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.languageChoice = wx.Choice(self, choices=[label for _value, label in self.languages])
        language_row.Add(self.languageChoice, 1, wx.EXPAND)
        sizer.Add(language_row, 0, wx.EXPAND | wx.ALL, 10)

        row1 = wx.BoxSizer(wx.HORIZONTAL)
        row1.Add(wx.StaticText(self, label=_("&Voice:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.voiceChoice = wx.Choice(self, choices=self.voices if self.voices else [_("(no voices found)")])
        row1.Add(self.voiceChoice, 1, wx.EXPAND)
        sizer.Add(row1, 0, wx.EXPAND | wx.ALL, 10)

        row2 = wx.BoxSizer(wx.HORIZONTAL)
        row2.Add(wx.StaticText(self, label=_("&Speed:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.rateSpin = wx.SpinCtrl(self, min=0, max=100, initial=max(0, min(100, initial_rate)))
        row2.Add(self.rateSpin, 0)
        sizer.Add(row2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        row3 = wx.BoxSizer(wx.HORIZONTAL)
        row3.Add(wx.StaticText(self, label=_("&Pitch:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.pitchSpin = wx.SpinCtrl(self, min=0, max=100, initial=max(0, min(100, initial_pitch)))
        row3.Add(self.pitchSpin, 0)
        sizer.Add(row3, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        row4 = wx.BoxSizer(wx.HORIZONTAL)
        row4.Add(wx.StaticText(self, label=_("Vol&ume:")), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.volumeSpin = wx.SpinCtrl(self, min=0, max=100, initial=max(0, min(100, initial_volume)))
        row4.Add(self.volumeSpin, 0)
        sizer.Add(row4, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        self.rateBoostChk = wx.CheckBox(self, label=_("Rate &boost (faster)"))
        self.rateBoostChk.SetValue(bool(initial.get("rateBoost", _cfg_get_bool("bestspeechRateBoost", False))))
        sizer.Add(self.rateBoostChk, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        self.autoSpeakCB = _add_autospeak_checkbox(self, sizer, "bestspeechAutoSpeak", default=True)

        btnRow = wx.BoxSizer(wx.HORIZONTAL)
        self.testBtn = wx.Button(self, label=_("&Test"))
        btnRow.Add(self.testBtn, 0, wx.RIGHT, 8)
        self.helpBtn = _create_help_button(self)
        btnRow.Add(self.helpBtn, 0, wx.RIGHT, 8)
        btnRow.AddStretchSpacer(1)
        okCancel = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        btnRow.Add(okCancel, 0, wx.EXPAND)
        sizer.Add(btnRow, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        self.SetSizerAndFit(sizer)
        self.SetMinSize((520, -1))

        # Load persisted
        if self.voices:
            if saved_voice and saved_voice in self.voices:
                self.voiceChoice.SetSelection(self.voices.index(saved_voice))
            else:
                self.voiceChoice.SetSelection(0)
        language_values = [value for value, _label in self.languages]
        self.languageChoice.SetSelection(language_values.index(saved_language) if saved_language in language_values else 0)

        # Focus voice list for accessibility
        try:
            wx.CallAfter(self.voiceChoice.SetFocus)
        except Exception:
            pass

        # Events
        self.testBtn.Bind(wx.EVT_BUTTON, self._on_test)
        self._auto_test = _debounced_call(lambda: self._on_test(None), delay_ms=350)

        def _maybe_auto(evt):
            try:
                if self.autoSpeakCB.GetValue():
                    self._auto_test()
            except Exception:
                pass
            try:
                if evt is not None:
                    evt.Skip()
            except Exception:
                pass

        self.languageChoice.Bind(wx.EVT_CHOICE, _maybe_auto)
        self.voiceChoice.Bind(wx.EVT_CHOICE, _maybe_auto)
        self.rateSpin.Bind(wx.EVT_SPINCTRL, _maybe_auto)
        self.pitchSpin.Bind(wx.EVT_SPINCTRL, _maybe_auto)
        self.volumeSpin.Bind(wx.EVT_SPINCTRL, _maybe_auto)
        self.rateBoostChk.Bind(wx.EVT_CHECKBOX, _maybe_auto)
        _bind_numeric_page_keys(self.rateSpin, 0, 100, page_step=10, callback=_maybe_auto)
        _bind_numeric_page_keys(self.pitchSpin, 0, 100, page_step=10, callback=_maybe_auto)
        _bind_numeric_page_keys(self.volumeSpin, 0, 100, page_step=10, callback=_maybe_auto)

    def _get_voice(self) -> str:
        if not self.voices:
            return ""
        i = self.voiceChoice.GetSelection()
        if i == wx.NOT_FOUND:
            i = 0
        return str(self.voiceChoice.GetString(i))

    def _get_language(self) -> str:
        index = self.languageChoice.GetSelection()
        if index == wx.NOT_FOUND or index >= len(self.languages):
            index = 0
        return str(self.languages[index][0])

    def _on_test(self, evt):
        tmp_dir = tempfile.mkdtemp(prefix="soundWave_bestspeech_test_")
        tmp_wav = os.path.join(tmp_dir, "test.wav")
        err = None
        try:
            _render_with_bestspeech_offline(
                text=self.SAMPLE_TEXT,
                out_wav=tmp_wav,
                voice=self._get_voice() or "fred",
                rate=int(self.rateSpin.GetValue()),
                pitch=int(self.pitchSpin.GetValue()),
                volume=int(self.volumeSpin.GetValue()),
                rate_boost=bool(self.rateBoostChk.GetValue()),
                language=self._get_language(),
            )
            _play_wav(tmp_wav)
        except Exception as e:
            err = e
        finally:
            # Delay deletion slightly if playback is async
            _defer_delete_dir(tmp_dir, wav_for_duration=tmp_wav, extra_seconds=2.0)

        if err:
            _error(_("Keynote Gold test failed:\n{error}").format(error=err))

    def get_options(self, persist: bool = True) -> dict:
        opts = {
            "voice": self._get_voice(),
            "voiceLabel": self._get_voice(),
            "language": self._get_language(),
            "languageLabel": _choice_label(self.languageChoice),
            "rate": int(self.rateSpin.GetValue()),
            "pitch": max(0, min(100, int(self.pitchSpin.GetValue()))),
            "volume": max(0, min(100, int(self.volumeSpin.GetValue()))),
            "rateBoost": bool(self.rateBoostChk.GetValue()),
            "autoSpeak": bool(self.autoSpeakCB.GetValue()),
        }
        if persist:
            _cfg_set("bestspeechVoice", str(opts["voice"] or ""))
            _cfg_set("bestspeechLanguage", str(opts["language"] or "classic"))
            _cfg_set("bestspeechRate", int(opts["rate"]))
            _cfg_set("bestspeechPitch", int(opts["pitch"]))
            _cfg_set("bestspeechVolume", int(opts["volume"]))
            _cfg_set("bestspeechToneSettingsCurrent", True)
            _cfg_set("bestspeechRateBoost", bool(opts["rateBoost"]))
            _cfg_set("bestspeechAutoSpeak", bool(opts["autoSpeak"]))
        return opts

# ----------------------------
# Synth discovery + selection
# ----------------------------
