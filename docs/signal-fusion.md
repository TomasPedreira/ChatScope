# Signal fusion, adaptive clipping and human review

The production pipeline proposes reviewable candidates. Scores are heuristic rankings, not probabilities of quality or virality. Collection failures are recorded as unavailable evidence and do not become zero votes. No paid model API is used.

```mermaid
flowchart TD
  S[SourceProvider] --> P[Python evidence providers]
  P --> H[Heatmap]
  P --> A[Audio energy]
  P --> C[YouTube / Twitch / Kick chat messages]
  P --> T[Public YouTube captions / local Whisper]
  H --> R[Rust calibration and candidate anchors]
  A --> R
  C --> R
  T --> R
  R --> E[Transcript event segmentation / acoustic boundaries]
  E --> F[ClipScore and evidence coverage]
  F --> Q[Duplicate suppression]
  Q --> O[MP4 and manifest]
  O --> U[Human approval / rejection / missed moments]
  U --> D[Local SQLite review history and evaluation]
```

## Acquisition

`TranscriptService` prefers public original-language YouTube captions, manual before automatic. Its second provider uses an already cached faster-whisper model with `task=transcribe`. Analysis never translates text or implicitly downloads models. Text is collected once: native captions and Whisper are alternative providers, not independent votes. Repeated jobs reuse transcripts keyed by source, interval, model, schema and local-file identity where applicable. Failures are not cached as successful transcripts.

The current text analyzer is **discourse heuristics v1**, not a semantic LLM or a humor classifier. It uses question/answer proximity, completed sentences, reaction expressions and discourse markers. Its limitations are exposed as `textAnalyzer` and `semanticModel:false` in evidence. It can propose candidate anchors independently from audio peaks; the default final interest gate also requires audio, chat or heatmap evidence. Multilingual speech recognition is provided by Whisper; the current discourse lexicon principally covers English and Portuguese.

`ChatProviderRegistry` supplies actual timestamped YouTube/Twitch/Kick messages. One-second activity features combine message count, reaction ratio and distinct participants; a single participant cannot create a chat peak through repetition alone. Live message collection starts with the media recording and is rebased to its clock. This evidence is independent from the original chat panel used for rendering: no reconstructed chat is introduced.

Expensive audio/transcription and chat acquisition is bounded to 600 seconds per request. Heatmaps and available public YouTube captions can analyze a longer recorded video without a full-video download. Without either, long sources require explicit bounded intervals. There is no continuous rolling buffer yet.

## Calibration and fusion

Rust validates tracks and computes duration-weighted mean, population standard deviation and contrast. Flat or low-contrast tracks are not useful evidence. Each raw value is calibrated using its duration-weighted midrank percentile and standardized prominence:

```text
tail = max(0, 2 × (percentile - 0.5))
prominence = clamp((raw - mean) / (3 × standardDeviation), 0, 1)
calibrated = 0.6 × tail + 0.4 × prominence
effectiveWeight = configuredWeight × evidenceQuality × temporalCoverage
interestScore = sum(effectiveWeight × calibrated) / sum(effectiveWeight)
ClipScore = 100 × interestScore × (0.85 + 0.15 × boundaryQuality)
```

Initial experimental weights are heatmap 0.30, chat 0.20, transcript 0.10 and audio 0.40. They are configurable per profile and renormalized over usable evidence. `evidenceCoverage` reports the usable quality-weighted contribution relative to configured evidence; it is not confidence in virality. Provider quality constants are engineering priors, not learned probabilities. Versioned review models may replace the defaults only after the configured validation.

Candidate anchors are the union of per-signal peaks above `mean + k × standardDeviation`, plus qualifying transcript discourse events. The final minimum ClipScore is separately configurable. No candidate count is filled. Raw/calibrated values, weights, quality, temporal coverage, calibration version and boundary metrics are saved with candidates and production manifests.

## Chat delay

Cross-correlation searches positive delays up to 15 seconds by default. Automatic correction requires at least three distinct activity bursts, correlation ≥ 0.35 and a ≥ 0.08 margin over alternative delays more than one second away. Weak or ambiguous evidence produces no automatic shift. A manual delay of 0–30 seconds is supported.

The correction applies **only to detection**. The official chat recording and its original visual sequence remain on the media timeline. The report records delay, method, correlation, margin and supporting event count where available.

## Adaptive duration

The default `adaptive` mode treats a coherent interaction as the editorial unit. It may contain several questions, answers, jokes and reactions. Punctuation, a new question, a punchline or reaching the preferred length do not end it. Explicit topic resets or new greetings with supporting context, sustained pauses (six seconds by default) and the configured maximum can end an event. Setup and payoff stay together. These are conservative EN/PT discourse heuristics, not semantic understanding. Separate interactions can still produce separate clips inside a minute.

`preferredMinimumSeconds` defaults to 35 as a soft context preference, independent of the hard `minimumSeconds` limit. It is not a target duration or a reason to split a continuing interaction. Transcript-backed candidates below that preference require a completed question/answer exchange with at least eight words; isolated short replies are omitted rather than padded with unrelated footage. This lexical check is an explainable heuristic, not proof of a punchline or semantic completeness. `rejectedIncompleteShortEvents` records those omissions. Complete isolated interactions may remain shorter. Context pre-roll is snapped to whole cues and bounded by the previous interaction; reaction padding stops before the next one. Transcript-free cuts preserve the requested setup instead of moving it forward to the nearest quiet sample. Optional setup may shrink at the maximum duration; the explicit preamble is retained where media bounds permit. Boundary metadata is version 2.

Minimum and maximum durations constrain valid cuts; they are not targets. Context completeness, payoff punctuation, event focus, boundary quality and non-speech ratio are recorded. Silence is not automatically classified as dead time. Candidates overlapping by at least 60% of the shorter interval are treated as duplicate cuts; smaller context overlaps are allowed. Fixed duration remains explicitly selectable for older workflows.

```json
{
  "duration": 90,
  "beforePeak": 20,
  "fusion": {
    "enabled": true,
    "transcript": true,
    "chat": true,
    "audio": true,
    "transcriptModel": "small",
    "minimumScore": 0.35,
    "chatLagSeconds": null,
    "maximumChatLagSeconds": 15,
    "weights": {"heatmap": 0.30, "chat": 0.20, "transcript": 0.10, "audio": 0.40}
  },
  "boundaries": {
    "mode": "adaptive",
    "minimumSeconds": 5,
    "preferredMinimumSeconds": 35,
    "maximumSeconds": 90,
    "contextSeconds": 12,
    "reactionSeconds": 3,
    "eventGapSeconds": 6
  }
}
```

## Review and evaluation

For inexpensive policy iteration, `--media-job` also accepts `analysisPath`: the worker's saved `OUTPUT_ROOT/cache/ID/analysis.json`, or an exported source/video document. It validates source URL and interval identity, recalibrates the saved raw evidence with the new profile and skips acquisition/transcription. A private worker artifact retains cached master/chat paths, which can be reused for rendering when `outputRoot` is unchanged. Public exports intentionally omit those private paths and may require acquisition for rendering. Existing MP4s are preserved; use a distinct topic and delivery folder for comparisons. This does not train from feedback or imply that earlier cuts were individually rejected.

Use the app to approve/reject a candidate or produced MP4. To annotate a missed moment, set its start/end and use **Registar momento perdido**. Decisions and reasons are stored in `OUTPUT_ROOT/feedback/reviews.sqlite3`, using transactions, stable source/interval identities, upserts and an append-only decision history. Live identity includes the recording origin so sessions from the same channel cannot share labels accidentally.

`ChatScope --review-job request.json` exposes the same store for scripts. Requests accept `operation:record|metrics|analysis`, `outputRoot`, optional `output`, and the corresponding source, candidate, decision/reason or candidate-set/profile fields. Metrics work without a YouTube account.

Approval rate is approved divided by reviewed candidates. Rejection counts are exposed as a **false-positive review proxy**. Population false-positive rate is explicitly null because true-negative intervals have not been annotated. Recall is measured only against human-labeled positive intervals using at least 50% interval coverage. These are review metrics, not claims about all moments in a video. Versioned preference calibration now uses explicit selection labels, a reserved video and bounded updates. See [review gallery and learning](review-learning.md) for thresholds, scope, rollback and limitations.

Source contracts: [yt-dlp subtitles](https://github.com/yt-dlp/yt-dlp#subtitle-options), [faster-whisper transcription and word timestamps](https://github.com/SYSTRAN/faster-whisper).

## Interest and preamble policy update

The default weights now prioritize audio (40%) over text (10%), with heatmap 30%
and chat 20%. `requireInterestEvidence` defaults to true: at least one usable,
positively weighted audio/chat/heatmap signal must reach the configured minimum
calibrated score. Sentence structure alone cannot produce a clip. This is still
an excitement heuristic; loudness is not a humor classifier.

`boundaries.preRollSeconds` defaults to 8, configurable from 0 to 30. Adaptive cuts
start before the detected transcript interaction onset, or before the peak when
there is no transcript event. The preamble can include preceding context and is
kept when optional setup is shortened to respect the maximum. At the analysis
interval's start it is limited by available media; requested/actual pre-roll and
that limitation are recorded. With a hard maximum, the end may still be truncated;
whole cue endings are preferred when they fit after the peak. Explicit fixed mode
continues to use `beforePeak`. Existing exported MP4s are preserved.
