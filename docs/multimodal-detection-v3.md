# Multimodal detection v3: research, implementation and limits

This policy prioritizes audio/chat reactions. Heatmaps propose places to inspect;
fluent transcripts supply context rather than proof of a funny moment. Initial
configured weights are **audio .45, chat .40, heatmap .10, text .05**. Missing
signals are excluded, with quality/coverage weighting over available evidence.
These are engineering starting values, not coefficients proven optimal by papers.
Human reviews can fit bounded, versioned updates on held-out videos.

## Research decisions

- [Whisper paper](https://cdn.openai.com/papers/whisper.pdf) and
  [official decoding code](https://github.com/openai/whisper/blob/main/whisper/transcribe.py):
  use no-speech/log-probability together, compression/repetition diagnostics and
  decoding fallback. The implementation uses thresholds .6 / -1 / 2.4 from the
  decoder, VAD and word timestamps. A reliability score derived from these values
  is explicitly **not a calibrated word-accuracy probability**.
- [WhisperX](https://arxiv.org/abs/2303.00747) motivates VAD and better temporal
  alignment for long speech. ChatScope retains its fixed-text yellow-word aligner;
  it does not claim phoneme alignment or WhisperX benchmark accuracy. The
  [faster-whisper implementation](https://github.com/SYSTRAN/faster-whisper)
  provides the local decoder/VAD/word timing used here.
- [YAMNet documentation](https://www.tensorflow.org/hub/tutorials/yamnet) describes
  AudioSet sound-event inference. The
  [pinned ONNX export](https://huggingface.co/mydubber-org/yamnet-onnx) supplies
  the model and class map. Scores for laughter, excited vocalizations, speech,
  music, noise and silence improve on volume alone. This is sound classification,
  not proof that an interaction is funny.
- [Multilingual MiniLM](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2)
  and its [ONNX export](https://huggingface.co/Xenova/paraphrase-multilingual-MiniLM-L12-v2)
  provide sentence embeddings. The
  [TextTiling paper](https://people.ischool.berkeley.edu/~hearst/papers/tiling-acl94/acl94.html)
  motivates topic continuity; ChatScope combines embedding continuity with pauses,
  resolved exchanges and context constraints. Similarity to role descriptions is
  an experimental feature, not a trained humor or entailment classifier.

## Services

`transcript_quality.ReliableWhisperDecoder` is shared by analysis and captioning.
It records per-segment decoder diagnostics, rejects combined no-speech/poor-decoder
and severe repetition cases, and marks uncertain speech. A cached medium model
may retry at most two doubtful spans, at most 30 seconds each / 45 seconds total,
replacing text only when reliability improves. Retries never download models.
Public captions retain an explicitly labeled provider prior. Cache schema 2
prevents fresh analysis from reusing earlier diagnostic-free transcript entries.
Existing private analysis artifacts remain readable.

`audio_events.AudioEventClassifier` has a local `YamnetClassifier` implementation.
For each timestamped audio point:

```text
event = max(laughter, excitedSpeech)
suppression = max(music, noise, silence) × (1-event)
audio = [0.55×event + 0.30×energy×(0.25+0.75×speech) + 0.15×energy]
        × (1-0.75×suppression)
```

Coefficients are explicit experimental priors. The original energy signal and
class frames are saved. Unavailable models preserve an identified RMS fallback
with lower quality; classification is never invented from loudness.

`semantic_context.SentenceEncoder` / `OnnxSentenceEncoder` /
`CachedSentenceEncoder` support a replaceable encoder. Text embeddings are cached
by model revision and text. At most 160 reliable cues inside candidate windows
are encoded per request. Unprocessed cues remain available for conservative
boundaries. Continuity only supports a topic split when pause/context evidence
also supports it; one question or punchline does not end an interaction.

`text_signals.TextInterestScorer` exposes raw values, weights and contributions.
Default contributions are semantic action .25, payoff .25, reaction .35 and
lexical reaction .15, scaled by transcript reliability. Semantic roles are
contrasted with setup similarity. Bonuses for speech presence, punctuation,
questions, discourse markers and vocabulary size have been removed. The profile
accepts `fusion.textFeatureWeights`; these feature coefficients are configurable,
while automatic review fitting currently learns the four overall signal weights.

## Temporal agreement and prospects

All signals are scored in the **same six-second source-time window** around a
candidate anchor, after measured chat-lag correction. Each track contributes
`.65 × calibrated peak + .35 × duration-weighted calibrated mean` in that window.
Independent maxima at opposite ends of a long clip cannot accumulate as one
reaction. The candidate stores the common window, individual values, effective
weights and coincidence count. Scoring schema is version 2,
`featureSchema: temporal_window_v1`.

Heatmap-only output is labeled `stage: prospect`. Fresh long-source analysis
automatically refines these regions; cached analysis stays acquisition-free until
production requests verification. `media_refinement.rs` coalesces prospect
regions, uses at most 600 seconds per acquisition and nonoverlapping evidence
ownership with media halos. It merges transcripts without counting overlapping
regions twice. Cancellation is shared and a bot/sign-in block stops further
attempts. Failures are retained; they never become zero-valued successful signals.

Private `AnalysisMediaWindow` entries retain acquired masters for rendering.
Public exports omit their paths, while private refined cache artifacts preserve
them for later runs. Production rejects unverified automatic prospects; explicit
manual cuts remain possible. A source acquisition must contain video, preventing
an audio-only download from being reused as a video master.

## Learning cut limits

The gallery accepts optional **corrected start/end times in the original video**
when rejecting context or duration. Labels/history stay separate from selection
labels. Free text cannot establish a correction direction and never triggers a
guessed boundary change.

`boundary_calibration.BoundaryCalibrator` first learns preamble/reaction padding:
at least 18 eligible labels across three videos; training has at least 12 labels,
six explicit corrections and four approvals; the reserved video has at least six
labels, three corrections and two approvals. The video's identity is reserved
before fitting. Robust median targets change preamble by at most two seconds and
reaction padding by at most one second per activation. Held-out padding MAE must
improve by at least 5%, without materially worsening approved examples. Fits wait
for six changed labels after evaluation; models are versioned, reversible and
respect manual padding and duration budgets.

This first learner adjusts padding. A requested cut inside the estimated core
interaction is retained for resegmentation evaluation but does not fit padding;
it must not silently become a shorter-joke policy. Maximum duration and preferred
context stay explicit user controls. Validation is a padding-error proxy, not a
claim of higher future approval rate.

## Reviewing older clips

The gallery verifies the selected MP4 against its original manifest and prepares
trusted evidence for Rust. `rescore_reviewed_interval` uses the same temporal
scorer, retaining the exact existing start/end/peak and original scoring snapshot.
RMS-only archives are identified and downweighted; absent ASR diagnostics use a
source prior rather than fabricated confidence. Below-threshold rejected clips
remain scoreable for training. File bytes and source/interval review IDs remain
unchanged. Old schema-1 labels remain in history; re-review upgrades their feature
snapshot without creating an extra current vote.

**Sinais e contributos deste corte** shows the calibrated values, quality,
effective weights, common scoring window and available sound/text contributions.
The model's class scores and provider quality priors are not virality probabilities.

## Setup and execution cost

`Setup-Media.ps1 -Captions -AnalysisModels` prepares optional CPU inference.
`model_assets.py` pins revisions, exact byte sizes and SHA-256 for the ONNX graphs,
tokenizer and class map. Assets total about 151 MB and live inside the existing
venv's `chatscope-models`; weights are not committed. Runtime inference is local,
with no LLM/API calls or automatic asset downloads. English/PT transcription,
yellow-word subtitles, original-only chat composition and chronological filenames
remain supported. Existing MP4s are preserved.
