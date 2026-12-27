# soundWave

soundWave is an NVDA add-on that renders text to an audio file using installed speech engines.

## Quick Start

1. Press `NVDA+Ctrl+=` to open soundWave.
2. Choose a synthesizer.
3. Choose the input source: clipboard, text file, folder of text files, or typed/pasted text.
4. Configure the synthesizer and use `Test` to preview settings.
5. Choose an output file and render.

## Live Mode

Choose a synthesizer, then press Alt+L instead of OK. Set the voice and press OK. In the editor, Ctrl+Enter plays the text, Ctrl+Shift+Enter plays a selection, and Enter inserts a line break. Escape stops playback. Use Ctrl+O to open text, Ctrl+S to save it, and Ctrl+R to render the full text to audio.

Live mode skips NVDA's usual symbol processing and SoundWave's blank-line cleanup. The synthesizer can still apply its own rules. Use normal rendering for long documents and legacy Orpheus.

For Orpheus Native, adjust Word pause, Phrase pause and Intonation in the voice dialog. More Orpheus settings includes the other synth ring controls. SoundWave remembers these separately from your screen reader.

## Features

- Render clipboard text, text files, folders of text files, or typed text.
- Export WAV files, with MP3, FLAC, and M4A export available when ffmpeg is installed.
- Render large inputs in chunks.
- Keep live NVDA speech and notification sounds independent while using generic audio capture, including when switching synthesizers during a render.
- Use synthesizer-specific settings where available.
- Adjust model, language, voice, variant, rate, pitch or volume where the selected synthesizer exposes those controls.
- Optionally apply post-render Sonic-style pitch processing to the finished audio.
- Configure separate naming templates for single-render folders, single-render files, batch folders, and batch files.
- Optional post-render actions can open the output folder, play the rendered audio, or hide the summary.
- Use NVDA's add-on update channel for store-compatible updates.

## Documentation

- Full help: [`source/doc/en/readme.html`](source/doc/en/readme.html)

- Ukrainian help: [Довідка soundWave](source/doc/uk/readme.html)

## Changes

- 1.3.1: Added Live mode, corrected the Language and Voice selectors for Orpheus Native and added its speech settings. Previews now use NVDA's selected output device.

- 1.2.21: Added the Ukrainian interface and manual. Thanks to [George-br](https://github.com/OnjLouis/soundWave/pull/20) for the translation. F1 and the Help button now open the manual in NVDA's language when available, with English as the fallback.

- 1.2.20: Fixed preview and rendering with Rehnuma Awaz 2.0.7 for Urdu, English, and mixed text. If Rehnuma Awaz sends English to another synthesizer during live speech, SoundWave uses its built-in English voice for the preview and recording without changing NVDA's speech settings. Thanks for the detailed report in [Issue #19](https://github.com/OnjLouis/soundWave/issues/19).
- 1.2.19: Improved the Polish interface and manual, and fixed the Help shortcut announced by NVDA in translated interfaces. Thanks to DJ Graco for [PR #18](https://github.com/OnjLouis/soundWave/pull/18).
- 1.2.18: SoundWave preview and render settings no longer overwrite NVDA's speech settings. Fixes [Issue 17](https://github.com/OnjLouis/soundWave/issues/17), reported with Lion Speech and ElevenLabsTTS.
- 1.2.17: Fixed live speech becoming silent when eSpeak NG is selected, previewed or used for rendering, including when NVDA also uses eSpeak. Voice discovery and rendering now use an isolated worker with NVDA's installed engine and voice data. Cancellation and synth switching leave live speech independent. Fixes [Issue 16](https://github.com/OnjLouis/soundWave/issues/16).
- 1.2.16: Fixed silence or failed synthesizer switching during generic NVDA rendering, including Phonon. Live speech and NVDA notification sounds remain separate from the rendered audio. Improved capture of players created later by the rendering synthesizer. Tested with NVDA 2026.3.
- 1.2.15: Added Model selection for NVDA synthesizers that expose it, including Ollama Speech. Model changes refresh dependent Language and Voice choices. Voice tests and renders apply Model, Language and Voice in order and remember the selected model. Custom language selectors, including locale filters, are now recognised correctly.
- 1.2.14: Fixed the NVDA synthesizer settings ring controlling a discarded preview/render instance after using SoundWave. Temporary synthesizers now leave the active speech controls and voice dictionary attached to the speaking synthesizer, without changing its settings or requiring a restart.
- 1.2.13: Fixed IBMTTS/Eloquence runtime detection and worker startup, with compatible cleanup on older Python runtimes. Thanks to Aksel Christoffersen for [PR 15](https://github.com/OnjLouis/soundWave/pull/15). Voice-settings failures now appear in an accessible error dialog and the NVDA log. Closes Issue [14](https://github.com/OnjLouis/soundWave/issues/14). The minimum supported NVDA version remains 2025.1; these fixes do not establish full support for older NVDA versions.
- 1.2.12: Added engine-reported IBMTTS/Eloquence languages, variants, sample rate, pitch, inflection, volume, head size, roughness and breathiness. Voice tests and rendering use the same settings, keeping NVDA's current speech independent and waiting for complete audio before saving. Addresses Issue [14](https://github.com/OnjLouis/soundWave/issues/14).
- 1.2.11: Fixed IBMTTS discovery for externally installed libraries, custom library filenames, and portable NVDA. SoundWave uses the library location configured in IBMTTS and keeps Eloquence and IBMTTS detection separate. Addresses Issue [14](https://github.com/OnjLouis/soundWave/issues/14).
- 1.2.10: Typed-text input now opens empty instead of copying clipboard contents into the editor. After an output filename is chosen, SoundWave saves the submitted text as a collision-safe UTF-8 `.txt` file beside the audio before rendering begins, preserving it even when synthesis or audio conversion fails.
- 1.2.9: Added safe direct rendering for Loquendo TTS 7 through an isolated 32-bit helper, preserving voice settings and Loquendo inline controls such as expressive vocal effects. SoundWave no longer starts NVDA's separate speech host for Loquendo rendering, preventing no-audio attempts, temporary host-log floods, and host shutdown hangs. Generic capture now rejects other separate-host synthesizers that do not yet have a dedicated rendering path.
- 1.2.8: Added direct support for Dengjen Neural Voices while retaining Sonata compatibility and remembered voice selection. Improved long Samsung Galaxy Voices, Samsung TV Voices, and Nokia TTS rendering with engine-appropriate chunking and Nokia text normalization. Generic NVDA capture now records only the selected render synthesizer, preventing ordinary NVDA speech and sounds from entering output files or causing mixed-format failures.
- 1.2.7: Made optional NVDA synthesizer setting detection safe for bridged and proxied drivers, preventing unsupported settings such as Rate boost from stopping the options dialog. Closes issue #12.
- 1.2.6: Changed Escape and the progress window close control to hide an active render instead of cancelling it; only the Cancel button now cancels. Fixed cancellation cleanup so SoundWave does not remain incorrectly marked as already open. Long renders now time out only after five minutes without measurable progress, and Pocket TTS can recover from difficult model fragments through deeper adaptive splitting. A 2,990-character Pocket TTS render completed successfully in just over seven minutes during release testing.
- 1.2.5: Fixed the Sonata options dialog so Sonata capture opens and renders again. SoundWave now keeps one render workflow open at a time, raises the existing dialog when its command is pressed again, and brings the completion summary forward after automatically opening the output folder.
- 1.2.4: Added language selection for Keynote Gold/BestSpeech and generic NVDA synthesizers that expose a language setting. Pocket TTS render options now include its native 1 to 10 Flow steps quality control. Long Pocket TTS renders recover safely from the model's known zero-length transformer-state failure by retrying only the affected segment in smaller pieces, without retaining partial audio.
- 1.2.3: Updated Prose 2000 rendering to use the synth's native firmware Rate, Pitch and Volume controls. Removed inert Voice and Variant choices from the Prose options dialog while retaining compatibility with older Prose builds.
- 1.2.2: Updated the Polish and Slovak interface translations and manuals from issue #11. Added a release workflow that generates and attaches a current translation template (`soundWave.pot`) for translators. Closes issue #11.
- 1.2.1: Added safe, direct Prose 2000 rendering through its isolated host. Voice testing and final rendering no longer use soundWave's generic NVDA audio interception for Prose, preventing audio-hook conflicts and preserving Prose rate, Rate Boost, and volume settings.
- 1.2.0: Added optional post-render Sonic-style pitch processing, Polish and Slovak interface localization, Polish and Slovak manuals, and an output-folder write check before rendering starts. Closes issues #7 and #8. Based on PR #9 and PR #10.
- 1.1.2: Added a dedicated Orpheus Classic capture path. SoundWave now renders Orpheus Classic through its normal NVDA driver flow while capturing the generated audio directly, which avoids very short/truncated output from the generic NVDA capture path.
- 1.1.1: Improved long Google TTS renders by reusing one bridge instance, using smaller Google chunks, and retrying recoverable DevTools bridge failures. Added progress minimization/restoration and friendlier long-duration reporting. Restored generic NVDA synth settings after capture to reduce voice/language state leaks. Closes issue #5.
- 1.1.0: Major rendering update. Added folder/batch input, MP3/FLAC/M4A output, configurable output naming, optional dialog skipping, Google TTS dialog preview/render fixes, Pocket TTS direct rendering improvements including EOS sensitivity, Supertonic chunking, batch playlist playback, and split specialist synth support into separate modules.
- 1.0.4: Added googleTtsForNvda rendering support.
- 1.0.3: Added SAPI5 pitch support and changed SAPI5 WAV rendering to use the selected voice's default SAPI output format where available.
- 1.0.2: Added pitch and volume controls where available, improved numeric keyboard adjustment, remembered render details state, added voice names to suggested filenames, and improved dialog help/keyboard access.
- 1.0.1: Aligned update handling with NVDA Add-on Store distribution.
- 1.0.0: Initial release.

## Source Code

- Extracted source for this build: [`source/`](source/)
- Main plugin: [`source/globalPlugins/soundWave.py`](source/globalPlugins/soundWave.py)

## Install

1. Download `soundWave.nvda-addon` from Releases.
2. In NVDA, open Add-on Manager and choose Install.
3. Select the file and restart NVDA when prompted.

Latest packaged add-on: [`soundWave.nvda-addon`](./soundWave.nvda-addon)
