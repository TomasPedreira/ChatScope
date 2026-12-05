# Signal fusion, adaptive clipping and human review

The current policy is documented in [multimodal detection v3](multimodal-detection-v3.md),
including research sources, formulas, local models, limitations and validation.
Scores rank candidates; they do not predict virality or approval probabilities.

## Evidence and candidate verification

YouTube heatmaps propose regions to inspect. Bounded acquisition collects actual
audio/chat evidence and original-language public captions or cached local Whisper.
Fresh long-video analysis coalesces prospect regions into acquisitions up to 600
seconds each. Media halos preserve context; evidence ownership does not overlap.
Private masters can be reused for rendering and cached re-ranking. Unverified
heatmap prospects are identified and cannot become automatic MP4 deliveries.

Audio combines energy with local YAMNet sound classes. Text uses ASR reliability,
multilingual embedding continuity and explicit action/payoff/reaction features.
Sentence punctuation and questions do not earn interest bonuses. Inference is
local, with cached artifacts and no paid model API. `Setup-Media.ps1 -AnalysisModels`
explicitly installs pinned, checksum-verified assets; inference never downloads them.
Unavailable classifiers use an identified lower-quality energy fallback.

## Calibration and temporal fusion

Each signal uses a duration-weighted mean, population standard deviation and
contrast. Low-contrast/flat tracks do not propose peaks. Candidate anchors exceed
`mean + k × standardDeviation`, with `k=1` by default; quantity follows evidence.

```text
tail = max(0, 2 × (midrankPercentile - 0.5))
prominence = clamp((raw - mean)/(3 × standardDeviation), 0, 1)
calibrated = 0.6 × tail + 0.4 × prominence
windowValue = 0.65 × calibratedPeak + 0.35 × calibratedMean
effectiveWeight = configuredWeight × evidenceQuality × temporalCoverage
interestScore = sum(effectiveWeight × windowValue)/sum(effectiveWeight)
ClipScore = 100 × interestScore × (0.85 + 0.15 × boundaryQuality)
```

All values in a candidate are taken from the **same six-second window**, after
chat-lag correction. An early audio peak cannot combine with a distant chat peak
elsewhere in a long cut. Default weights are audio .45, chat .40, heatmap .10 and
text .05. Missing evidence is excluded and remaining weights are renormalized.
The default final threshold is 35/100; audio/chat must supply interest evidence.
Provider quality values and class scores are engineering estimates, not calibrated
clip-quality probabilities. Raw values, contributions and temporal window are saved.

Chat uses actual timestamped messages: activity .45, reaction proportion .35 and
participant diversity .20, requiring at least two participants. Lag estimation
searches 0–15 seconds, with at least three bursts, correlation >=.35 and margin
>=.08 over alternatives. Weak evidence applies no automatic shift. Manual lag up
to 30 seconds remains supported. Correction affects detection, not chat rendering.
Only the original platform chat panel is rendered when available.

## Adaptive cuts

A coherent interaction can contain several questions and jokes. Transcript
quality and semantic continuity support conservative topic/pause boundaries.
Default hard duration bounds are 5–90 seconds; preferred context of 35 seconds is
soft. Preamble defaults to eight seconds before event onset, limited by available
media, and reaction padding to three seconds. Hard limits remain explicit.
Below-preference transcript cuts require a complete exchange. Overlap of at least
60% of the shorter cut suppresses duplicates. Selection happens by score;
presentation, filenames and production follow source-time order.

## Cache and feedback

`--media-job` accepts a saved private `analysisPath`. Ranking reuses evidence;
production may refine unverified prospects. Private refined artifacts retain
`mediaWindows`; public exports omit master paths. Existing MP4s remain unchanged.

The review gallery verifies MP4 hashes, retains source/interval IDs and re-scores
older cuts with the same temporal scorer without re-rendering. Reviews live in
`media/daily/feedback/reviews.sqlite3`, with upserts and append-only history.
Selection labels fit versioned overall weights only after balanced reviews and
held-out-video validation. Explicit corrected source times support bounded
preamble/reaction learning. Comments alone never establish an adjustment direction.
See [review learning](review-learning.md) and [v3 details](multimodal-detection-v3.md).

Approval rate is approvals divided by reviewed clips. Rejections are a review
proxy, not population false-positive rate; FPR stays null without true-negative
intervals. Recall only covers annotated positive moments. Validation metrics do
not prove future approval improvement.