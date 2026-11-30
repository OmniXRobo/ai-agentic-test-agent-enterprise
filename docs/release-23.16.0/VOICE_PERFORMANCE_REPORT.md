# Voice performance report: SkyGuard QA 23.16.0

Every number below was measured in the build environment on 29 November 2026. Nothing is estimated. The scripts
that produced them are in the patch (`tests/voice_dataset/`), so the same measurement can be repeated on the
Windows PC where SkyGuard QA runs.

## Test set-up

| Item | Value |
|---|---|
| Machine | Linux container, 4 CPU cores, 15 GB RAM, no GPU |
| Speech model | Faster-Whisper multilingual **small** (the model of the Arabic Speech Kit), int8 on the CPU |
| Software | faster-whisper 1.2.1, CTranslate2 4.9.1, Python 3.13 |
| Servers compared | `whisper_server.py` of **23.14.1** (`cd0a585`), **23.15.1** (`f40db9b`) and **23.16.0**, each started the way SkyGuard starts it, same model, same settings, one at a time |
| Dataset | `tests/voice_dataset/voice_commands.json`: 49 commands (23 English, 22 Arabic, 4 real misrecognitions including the one in the screenshot) |
| Audio | 180 WAV recordings made from the dataset with espeak-ng (Arabic with the MBROLA ar1 voice): 2 speaking speeds, each clean and with noise at 15 dB SNR (`make_audio.py`) |
| Timing | wall time of one HTTP request to the speech server, from sending the WAV to receiving the text (`bench_whisper.py`) |
| Accuracy | character error rate (CER) against the dataset sentence, after the same Arabic and English normalization |

**Limitation of the audio:** the recordings are synthetic speech. Synthetic Arabic is harder for the model than a
person speaking (Arabic CER 0.37 to 0.61 here), so the Arabic accuracy figures are lower than what a person gets; the
*difference* between versions is what this report measures. A person's own recordings can be measured with the same
scripts (`bench_whisper.py --audio <folder of WAV files>`).

## Root cause of the slow voice (measured)

1. **The speech model ran its expensive step two to four times per command.** The encoder pass over the 30-second
   window is about 1.1 to 1.2 s on this machine, roughly 85 % of a transcription. With **English and Arabic**
   (language "auto"), faster-whisper encodes once to detect the language and once more to transcribe; 23.15.0 added a
   third (and fourth) pass in Arabic when the detection was unsure, which happens often for short Arabic commands.
   **23.16.0 encodes once** and reuses the result for the language detection (limited to Arabic and English) and the
   transcription.
2. **Arabic commands waited on the local AI.** In 23.13 to 23.15 one Arabic command could call the local model up to
   four times (translate to English, find the intent, find it again on the word-list translation, translate the reply
   back to Arabic), each with a 60-second limit. On a PC without a GPU each call takes seconds. **In 23.16.0
   navigation never calls the local AI**, in either language.
3. "Open scheduled runs" was not in the hand-written page list, so it went to the AI, and "runs" opened Execution
   History. **The page list is now read from the application's own menu** (57 pages), with Arabic names for each.
4. The wake name as the recognizer wrote it ("جاهب تان") was not removed, so the command did not match. It is now
   removed by sound.
5. The browser waited 1.2 s of silence before sending the recording (unchanged since the first voice release). Now
   0.7 s by default, adjustable from 0.3 to 3 s.
6. Every transcription made two readiness probes and a new HTTP connection to the speech server; now the ready state
   is cached for 20 s and one connection is kept.

## Speech recognition time and accuracy (180 recordings, beam size 5)

"English and Arabic" (language auto), the setting of the reported problem:

| Version | English median | English 90 % | English CER | Arabic median | Arabic 90 % | Arabic slowest | Arabic CER |
|---|---:|---:|---:|---:|---:|---:|---:|
| 23.14.1 | 2,183 ms | 2,467 ms | 0.052 | 2,216 ms | 2,454 ms | 5,406 ms | 0.556 |
| 23.15.1 | 2,238 ms | 2,430 ms | 0.052 | 2,413 ms | 3,606 ms | 6,189 ms | 0.507 |
| **23.16.0** | **1,558 ms** | **1,767 ms** | **0.043** | **1,608 ms** | **1,821 ms** | **2,055 ms** | **0.470** |
| 23.16.0, beam size 2 | 1,562 ms | 1,734 ms | 0.045 | 1,686 ms | 1,843 ms | 2,131 ms | 0.481 |

23.15.1 → 23.16.0: English **30 % faster**, Arabic **33 % faster at the median and 50 % faster for the slowest
10 %**, and **fewer recognition errors in both languages** (Arabic was not made faster at the cost of accuracy).
Beam size 2 is not faster on this machine (the encoder dominates), so the default stays 5.

Clean and noisy recordings separately (23.15.1 → 23.16.0, median / CER):

| | English clean | English noisy | Arabic clean | Arabic noisy |
|---|---|---|---|---|
| 23.15.1 | 2,237 ms / 0.016 | 2,236 ms / 0.087 | 2,428 ms / 0.406 | 2,388 ms / 0.607 |
| 23.16.0 | 1,521 ms / 0.010 | 1,588 ms / 0.077 | 1,577 ms / 0.367 | 1,630 ms / 0.572 |

"Arabic" only (language fixed, 88 Arabic recordings): the old server already encoded once in this mode, so the
median is the same (23.15.1 1,454 ms, 23.16.0 1,527 ms, CER 0.420 → 0.418); the slowest recording went from 6,898 ms
to 1,832 ms because 23.16.0 caps the length of a command's transcription (a recognizer that starts repeating itself
used to run on for seconds).

## Local AI calls per command (the second cause)

Each version's real `VoiceService.handle` was run on the 49 dataset sentences, with the local AI replaced by one that
counts its calls and takes 1 s per call (a fast local model; a CPU-only 1.5B model is slower):

| | English navigation (20) | Arabic navigation (24) | Arabic, median time per command | Requests that need the AI (5) |
|---|---|---|---|---|
| 23.15.1 | 0 calls | **37 calls** (up to 2 per command) | **2,003 ms** | 1, 2, 2 calls ... |
| 23.16.0 | 0 calls | **0 calls** | **1 ms** | 1 call each (Arabic: 1 instead of 2) |

The command-matching step itself takes about 1 to 11 ms (English 11 ms median including the first build of the page
table, Arabic 1 ms). `tests/test_voice_fast_231600.py` checks on every build that no navigation command calls the AI.

## From the end of speech to the page opening

Measured parts on this machine, English and Arabic auto mode:

| Step | 23.15.1 | 23.16.0 |
|---|---:|---:|
| Silence that ends the command | 1,200 ms | 700 ms (setting) |
| Speech recognition (median) | 2,238 to 2,413 ms | 1,558 to 1,608 ms |
| Understanding a navigation command | English ~1 ms; Arabic one or more local AI calls (2,003 ms with a 1 s model) | ~1 to 11 ms, no AI |
| **Total, Arabic navigation** | **about 5.6 s** with a 1 s model, more with a slower one | **about 2.3 s** |

**The 1 to 2 second goal is not fully reached on this 4-core machine without a GPU:** 23.16.0 is about 2.2 to 2.3 s
from the end of speech for both languages, of which 0.7 s is the silence that tells it the command ended and about
1.5 s is the speech model. Ways to reach it on a given PC: a CUDA GPU (`Voice > Advanced: speed > Device: auto` uses
it with float16 when present, measured nowhere here because there is no GPU), a shorter end-of-speech silence (0.5 s
works for short commands), or a smaller speech model for English-only use.

## Where to see it in the application

Voice > **Advanced diagnostics: voice performance** shows, for the last 100 commands: the time of speech capture,
end of speech, recognition, matching and the AI (with the number of AI calls), the level used (1 instant, 2 fuzzy,
3 local AI), and the CPU and memory of the application and of the speech server. It is under the advanced section
only and does not show on the voice pages.

## End-to-end check on the recognized text (synthetic audio)

The transcripts of the 180 recordings were routed by the 23.16.0 router:

| | English (80 navigation recordings) | Arabic (80 navigation recordings) |
|---|---|---|
| Opened the right page at once | 75 | 14 |
| Asked "did you mean ...?" with the right page as a button | 1 | 11 |
| Opened a wrong page | **0** | **0** |
| Sent to the rules / local AI because the text was too garbled | 4 | 53 |

The Arabic figures are limited by the synthetic Arabic audio (the recognizer wrote, for example, "of health." for
"افتح صفحة API Testing"). With the same transcripts, the 23.15 path (rules on the word-list translation) would have opened 5
Arabic pages correctly and 1 wrong page, and sent 74 to the local AI. No wrong page was opened by 23.16.0 in either language.
