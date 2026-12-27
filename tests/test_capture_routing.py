"""Capture ownership without touching live NVDA, configuration or audio devices."""
import ast
import ctypes
import gc
from pathlib import Path
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch
import wave
import weakref


SOURCE = Path(__file__).resolve().parents[1] / 'source/soundWave_lib/synths/nvda_capture.py'


class PlaybackPlayer:
    _instances = {}

    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.played = bytearray()
        self.closed = False

    def feed(self, data, *args, **kwargs):
        self.played.extend(data)

    def stop(self):
        pass

    def close(self):
        self.closed = True


class Notification:
    def __init__(self):
        self.callbacks = []

    def register(self, callback):
        self.callbacks.append(callback)

    def unregister(self, callback):
        self.callbacks.remove(callback)

    def notify(self, **kwargs):
        for callback in list(self.callbacks):
            callback(**kwargs)


class PreviewRoutingTests(unittest.TestCase):
    def test_preview_uses_nvda_file_playback(self):
        source = SOURCE.parents[1] / "main.py"
        node = next(n for n in ast.parse(source.read_text(encoding="utf-8-sig")).body
                    if isinstance(n, ast.FunctionDef) and n.name == "_play_wav")
        play = Mock()
        fallback = Mock(SND_FILENAME=1, SND_ASYNC=2)
        env = dict(os=os, wave=wave, nvwave=types.SimpleNamespace(playWaveFile=play))
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), env)
        with tempfile.TemporaryDirectory() as folder, patch.dict(sys.modules, {"winsound": fallback}):
            path = str(Path(folder) / "preview.wav")
            with wave.open(path, "wb") as output:
                output.setparams((1, 2, 16000, 0, "NONE", ""))
                output.writeframes(bytes(64))
            self.assertEqual(env["_play_wav"](path), "nvwave")
            play.assert_called_once_with(path, asynchronous=True)
            fallback.PlaySound.assert_not_called()
            self.assertEqual(env["_play_wav"](path + ".missing"), "none")
            play.side_effect = OSError("Device unavailable")
            self.assertEqual(env["_play_wav"](path), "winsound")
            fallback.PlaySound.assert_called_once_with(path, 3)


class CaptureRoutingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=os.environ.get('SOUNDWAVE_TEST_TEMP'))
        self.addCleanup(self.folder.cleanup)
        self.output = str(Path(self.folder.name) / 'capture.wav')
        self.wave = types.SimpleNamespace(WavePlayer=PlaybackPlayer)
        self.notification = Notification()
        self.started = threading.Event()
        self.finish = threading.Event()
        self.constructing = threading.Event()
        self.construct = threading.Event()
        self.construct.set()
        self.cancel = threading.Event()
        self.errors = []
        self.capture = None
        self.replace_player = False
        case = self

        class Driver:
            supportedNotifications = {case.notification}

            def __init__(self, render=False):
                self.player = case.wave.WavePlayer(1, 24000, 16, outputDevice='fixture')
                self.worker = None
                self.terminated = False
                if render:
                    case.capture = self
                    case.constructing.set()
                    if not case.construct.wait(3):
                        raise RuntimeError('Fixture constructor timed out')

            def speak(self, sequence):
                self.sequence = sequence
                self.worker = threading.Thread(target=self.generate)
                self.worker.start()

            def generate(self):
                if case.replace_player:
                    self.player = case.wave.WavePlayer(1, 24000, 16)
                self.player.feed(b'\x01\x00' * 20)
                case.started.set()
                if not case.finish.wait(3):
                    return
                self.player.feed(b'\x02\x00' * 20)
                case.notification.notify(synth=self)

            def cancel(self):
                case.finish.set()

            def terminate(self):
                if self.worker:
                    self.worker.join(2)
                self.player.close()
                self.terminated = True

        self.Driver = Driver
        self.namespace = dict(
            ctypes=ctypes, sys=sys, threading=threading, time=time, wave=wave,
            nvwave=self.wave, synthDriverHandler=types.SimpleNamespace(synthDoneSpeaking=self.notification),
            TIMEOUT_SECONDS=5, _=lambda text: text,
            _reject_separate_nvda_synth_host=lambda name: None,
            _get_synth_instance=lambda name: Driver(render=True),
            _snapshot_synth_settings=lambda driver: {}, _restore_synth_settings=lambda *args: None,
            _prepare_generic_capture_text=lambda text, name: text,
            google_tts=types.SimpleNamespace(is_google_tts_synth=lambda name: False),
            pocket_tts=types.SimpleNamespace(is_pocket_tts_synth=lambda name: False),
            espeak_capture=types.SimpleNamespace(is_espeak_synth=lambda name: False),
        )
        names = {'_GenericCaptureWavePlayer', '_make_capture_wave_player_factory',
                 '_attach_rehnuma_player', '_prepare_rehnuma_voice', '_wait_for_rehnuma_voice',
                 '_render_with_nvda_generic_capture'}
        nodes = [node for node in ast.parse(SOURCE.read_text(encoding='utf-8-sig')).body
                 if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
        module = ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(
            module='__future__', names=[ast.alias(name='annotations')], level=0)] + nodes, type_ignores=[]))
        exec(compile(module, str(SOURCE), 'exec'), self.namespace)
        self.render_thread = None
        self.addCleanup(self.finish_render)

    def test_live_input_reaches_driver_in_one_piece_without_substitutions(self):
        self.finish.set()
        self.namespace['_prepare_generic_capture_text'] = Mock(return_value='modified')
        original = "  [[rate 80]]\n\n\t@{!} +\u00a0  "
        self.namespace['_render_with_nvda_generic_capture'](
            original, self.output, 'orpheusNative', raw_text=True)
        self.assertEqual(self.capture.sequence, [original])
        self.namespace['_prepare_generic_capture_text'].assert_not_called()

    def test_orpheus_controls_reach_render_and_live_without_losing_zero(self):
        self.finish.set()
        self.namespace["_apply_selector_options"] = lambda *args: None
        self.Driver.rate = self.Driver.pitch = self.Driver.volume = 50
        self.Driver.wordPauseAmount = self.Driver.phrasePauseAmount = 12
        self.Driver.exceptions = True
        values = {"wordPauseAmount": 0, "phrasePauseAmount": 3, "exceptions": False}
        for live in (False, True):
            self.namespace["_render_with_nvda_generic_capture"](
                "One. Two.", self.output, "orpheusNative", raw_text=live,
                opts={"rate": 0, "pitch": 0, "volume": 0, "orpheusSettings": values})
            for name, value in dict(values, rate=0, pitch=0, volume=0).items():
                self.assertEqual(getattr(self.capture, name), value)

    def rehnuma_driver(self, mode='normal'):
        case = self
        original_factory = PlaybackPlayer
        output = types.SimpleNamespace(_createPlayer=original_factory, _player=None)

        class Driver:
            name = 'rehnuma_voices'
            supportedNotifications = {case.notification}
            _output = output
            voice = 'Urdu'
            availableVoices = {'Urdu': None, 'English': None}
            availableEnglishvoices = {'English': None}
            englishSynth = 'espeak'
            rateBoost = False
            rate, pitch, volume = 50, 50, 100
            terminated = False

            def isVoiceLoaded(self, voice):
                return mode != 'unloaded'

            def _selectedVoiceIds(self):
                return [self.voice]

            def speak(self, _sequence):
                case.assertIs(case.wave.WavePlayer, PlaybackPlayer)
                case.assertEqual(self.englishSynth, 'off')
                case.assertTrue(self.rateBoost)
                case.assertEqual((self.rate, self.pitch, self.volume), (0, 0, 0))
                if mode == 'timeout':
                    case.notification.notify(synth=object())
                    return
                if mode != 'empty':
                    player = output._createPlayer(24000)
                    player.feed(b'\x01\x00' * 4)
                    mark = []
                    player.feed(b'', lambda: mark.append(True))
                    case.assertEqual(mark, [True])
                    if mode == 'mixed':
                        output._createPlayer(16000).feed(b'\x02\x00' * 4)
                if mode == 'cancel':
                    case.cancel.set()
                case.notification.notify(synth=self)

            def cancel(self):
                pass

            def terminate(self):
                self.terminated = True

        driver = Driver()
        if mode == 'initialized':
            output._player = PlaybackPlayer()
        self.namespace['_get_synth_instance'] = lambda _name: driver
        self.namespace['_apply_selector_options'] = lambda synth, opts: setattr(synth, 'voice', opts['voice'])
        self.namespace['TIMEOUT_SECONDS'] = 0.1
        return driver, original_factory

    def render_rehnuma(self):
        return self.namespace['_render_with_nvda_generic_capture'](
            'test', self.output, 'rehnuma_voices', cancel_evt=self.cancel,
            opts={'voice': 'English', 'rateBoost': True, 'rate': 0, 'pitch': 0, 'volume': 0},
        )

    def test_rehnuma_uses_only_its_private_player_and_the_requested_voice(self):
        driver, factory = self.rehnuma_driver()
        self.render_rehnuma()
        with wave.open(self.output) as audio:
            self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getsampwidth()), (24000, 1, 2))
            self.assertEqual(audio.readframes(8), b'\x01\x00' * 4)
        self.assertEqual(driver.voice, 'English')
        self.assertIs(driver._output._createPlayer, factory)
        self.assertTrue(driver.terminated)
        self.assertEqual(self.notification.callbacks, [])

    def test_rehnuma_does_not_write_failed_or_cancelled_captures(self):
        for mode, error in (('unloaded', 'load'), ('timeout', 'timed out'), ('mixed', 'mixed'),
                            ('initialized', 'initialized'), ('empty', 'no audio'), ('cancel', 'Cancelled')):
            with self.subTest(mode=mode):
                driver, factory = self.rehnuma_driver(mode)
                with self.assertRaisesRegex(RuntimeError, error):
                    self.render_rehnuma()
                self.assertFalse(Path(self.output).exists())
                self.assertTrue(driver.terminated)
                self.assertIs(driver._output._createPlayer, factory)
                self.assertIs(self.wave.WavePlayer, PlaybackPlayer)
                self.assertEqual(self.notification.callbacks, [])

    def render(self):
        try:
            self.namespace['_render_with_nvda_generic_capture'](
                'A render in progress.', self.output, 'fixture', cancel_evt=self.cancel)
        except Exception as error:
            self.errors.append(error)

    def start_render(self, constructing=False):
        self.render_thread = threading.Thread(target=self.render)
        self.render_thread.start()
        self.assertTrue((self.constructing if constructing else self.started).wait(3))

    def finish_render(self):
        self.construct.set()
        self.finish.set()
        if self.render_thread:
            self.render_thread.join(3)
            self.assertFalse(self.render_thread.is_alive())

    def assert_capture_complete(self):
        self.finish_render()
        self.assertEqual(self.errors, [])
        with wave.open(self.output) as output:
            self.assertEqual(output.readframes(output.getnframes()), b'\x01\x00' * 20 + b'\x02\x00' * 20)
        self.assertTrue(self.capture.terminated)
        self.assertEqual(self.notification.callbacks, [])

    def test_switching_live_synth_keeps_real_playback_during_and_after_render(self):
        self.start_render()
        live = self.wave.WavePlayer(1, 22050, 16, outputDevice='headphones')
        self.assertIsInstance(live, PlaybackPlayer)
        self.assertEqual(live.kwargs['outputDevice'], 'headphones')
        live.feed(b'live speech')
        self.assert_capture_complete()
        self.assertEqual(live.played, b'live speech')
        self.assertFalse(live.closed)
        self.assertIs(self.wave.WavePlayer, PlaybackPlayer)

    def test_espeak_uses_a_worker_before_any_live_audio_hook(self):
        calls = []
        self.namespace['espeak_capture'] = types.SimpleNamespace(
            is_espeak_synth=lambda name: name == 'espeak',
            render_to_wav=lambda *args, **kwargs: calls.append((args, kwargs)) or 'isolated')
        self.namespace['_get_synth_instance'] = lambda name: self.fail('Live engine initialized')
        result = self.namespace['_render_with_nvda_generic_capture'](
            'Test', self.output, 'espeak', cancel_evt=self.cancel, opts={'rate': 75})
        self.assertEqual(result, 'isolated')
        self.assertIs(self.wave.WavePlayer, PlaybackPlayer)
        self.assertEqual(calls[0][1]['opts'], {'rate': 75})

    def test_switching_to_the_same_driver_class_is_not_capture(self):
        self.start_render()
        live = self.Driver()
        self.assertIsInstance(live.player, PlaybackPlayer)
        self.assert_capture_complete()
        self.assertFalse(live.terminated)

    def test_unrelated_background_sound_is_not_captured(self):
        self.start_render()
        players = []
        background = threading.Thread(target=lambda: players.append(self.wave.WavePlayer(2, 48000, 16)))
        background.start()
        background.join(2)
        self.assertFalse(background.is_alive())
        self.assertIsInstance(players[0], PlaybackPlayer)
        self.assert_capture_complete()

    def test_render_worker_can_replace_its_own_player(self):
        self.replace_player = True
        self.start_render()
        self.assert_capture_complete()

    def test_cancellation_does_not_close_or_redirect_new_live_player(self):
        self.start_render()
        live = self.Driver()
        self.assertIsInstance(live.player, PlaybackPlayer)
        self.cancel.set()
        self.finish_render()
        self.assertEqual(len(self.errors), 1)
        self.assertEqual(str(self.errors[0]), 'Cancelled.')
        self.assertFalse(live.player.closed)
        self.assertIs(self.wave.WavePlayer, PlaybackPlayer)
        self.assertEqual(self.notification.callbacks, [])

    def test_simultaneous_live_constructor_is_not_hijacked(self):
        self.construct.clear()
        self.start_render(constructing=True)
        live = self.Driver()
        self.assertIsInstance(live.player, PlaybackPlayer)
        self.assert_capture_complete()

    def test_initialization_failure_restores_factory(self):
        def fail(name):
            raise RuntimeError('Fixture initialization failure')
        self.namespace['_get_synth_instance'] = fail
        self.render()
        self.assertEqual(str(self.errors[0]), 'Fixture initialization failure')
        self.assertIs(self.wave.WavePlayer, PlaybackPlayer)
        self.assertEqual(self.notification.callbacks, [])

    def test_later_audio_hook_is_not_overwritten_by_cleanup(self):
        self.start_render()
        later_hook = lambda *args, **kwargs: PlaybackPlayer(*args, **kwargs)
        self.wave.WavePlayer = later_hook
        self.assert_capture_complete()
        self.assertIs(self.wave.WavePlayer, later_hook)

    def test_factory_preserves_real_native_callback_registry(self):
        players = []
        factory = self.namespace['_make_capture_wave_player_factory'](players, PlaybackPlayer)
        self.assertIs(factory._instances, PlaybackPlayer._instances)

    def test_live_constructor_resolves_native_callback_through_module_class(self):
        case = self
        callback = object()

        class NativePlayer(PlaybackPlayer):
            _callback = callback

            def __init__(self, *args, **kwargs):
                # NVDA's real __init__ uses WavePlayer._callback, not self._callback.
                self.native_callback = case.wave.WavePlayer._callback
                super().__init__(*args, **kwargs)

        factory = self.namespace['_make_capture_wave_player_factory'](
            [], NativePlayer, {'initializing': False})
        self.wave.WavePlayer = factory
        live = factory(1, 22050, 16)
        self.assertIs(live.native_callback, callback)
        self.assertIsInstance(live, NativePlayer)

    def test_native_class_state_writes_survive_capture_cleanup(self):
        class NativePlayer(PlaybackPlayer):
            _silenceDevice = 'old device'
            audioDeviceError_static = False

        factory = self.namespace['_make_capture_wave_player_factory']([], NativePlayer)
        self.assertEqual(factory._silenceDevice, 'old device')
        factory._silenceDevice = 'new device'
        factory.audioDeviceError_static = True
        self.assertEqual(NativePlayer._silenceDevice, 'new device')
        self.assertTrue(NativePlayer.audioDeviceError_static)
        NativePlayer._silenceDevice = 'changed by native idle callback'
        self.assertEqual(factory._silenceDevice, NativePlayer._silenceDevice)

    def test_factory_keeps_live_player_type_checks_working(self):
        factory = self.namespace['_make_capture_wave_player_factory']([], PlaybackPlayer)
        self.assertIsInstance(PlaybackPlayer(), factory)
        self.assertTrue(issubclass(PlaybackPlayer, factory))

    def test_cached_factory_does_not_retain_the_finished_render_driver(self):
        self.start_render()
        cached_factory = self.wave.WavePlayer
        reference = weakref.ref(self.capture)
        self.assert_capture_complete()
        self.capture = None
        gc.collect()
        self.assertIsNone(reference())
        self.assertIsInstance(cached_factory(1, 22050, 16), PlaybackPlayer)


if __name__ == '__main__':
    unittest.main()
