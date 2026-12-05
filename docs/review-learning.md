# Review gallery and preference calibration

Open **Rever clips** in ChatScope. Choose the day and source, play each MP4 and
approve or reject it. A rejection requires a category; comments are optional.
The gallery loads daily production jobs and the deliveries referenced by that
day's `sources.json`/`statePath`. Clips without captions are also reviewable.
New deliveries appear while the gallery is open. **Editar legendas** opens the
existing versioned subtitle editor; generating a corrected copy is independent
of reviewing the original moment. The gallery previews the delivered original;
the editor previews corrected copies. Neither action publishes anything.

## Data flow

```mermaid
flowchart LR
  J[Production manifests and daily deliveries] --> G[Review gallery]
  G --> V[Verify file hash and trusted source / scoring]
  V --> R[(Local reviews SQLite)]
  R --> C[Fit selection preferences]
  C --> H[Validate on a reserved video]
  H --> M[(Versioned signal weights)]
  M --> F[Next fresh or cached analysis]
  F --> P[Signal fusion and adaptive boundaries]
```

`pipeline/review_catalog.py` resolves clip IDs to original production manifests;
the UI never supplies evidence or scores to the gallery review command. Before
opening/saving, the MP4 hash must match the manifest. `review_feedback.py` upserts
by source/interval identity, preserving an append-only label history. Live
recording origin remains part of that identity. Changing a verdict replaces its
current label, rather than counting a second vote.

`pipeline/review_calibration.py` uses only Python's standard library. The store is
`media/daily/feedback/reviews.sqlite3`, shared by project runs under `media/`.
Independent output roots and `--isolated-test` stores remain separate. Existing
stores are migrated additively. Tables `weight_models`, `calibration_scopes` and
`calibration_events` retain weights, parent versions, evaluation evidence and
rollbacks. The gallery can pause application of learned weights or roll back
the selected platform's active version. Models remain in history.

## What changes weights

- Approvals are positive selection labels; rejections for **Momento sem
  interesse** are negative selection labels.
- Context, duration, captions, production and duplicate problems stay recorded
  for review metrics but do not change interest weights. Legacy unspecified
  rejections are also excluded. Explicit corrected source times now support conservative preamble/reaction fitting; see [v3 policy](multimodal-detection-v3.md).
- Only supported temporal scoring version 2 / boundary version 2 with at least two valid
  calibrated signals is eligible. The latest 200 eligible labels are considered.
  Unreviewed clips and missed annotations without evidence never become examples.
- Scope is provider plus live/recorded. YouTube labels cannot alter Twitch/Kick
  weights. Windows from one video stay together; a recorded YouTube live replay
  is treated as recorded content, matching its source kind.
- At least 30 eligible labels are required: a training set of at least 20 from
  at least two videos with at least 5 approvals and 5 rejections, plus a separate
  reserved video with at least 8 labels including 3 of each decision.
  The reserved identity is chosen deterministically by counts/identity before
  fitting and then persisted. It never enters gradient fitting.
- Within-video approved/rejected pairs train a regularized logistic ranking
  loss. Pairs overlapping at least half the shorter interval are excluded. At
  most 512 deterministic pairs are used per split. Predictions use calibrated
  signal values weighted by quality × coverage, matching Rust's interest score.
- Missing/constant signals stay fixed; at least two informative signals are
  needed. Each fitted weight changes by at most 0.05 absolute per activation,
  remains nonnegative and total configured weight remains 1. In this chatless
  batch, chat weight cannot be learned.
- Activation requires at least 0.5% lower held-out pairwise log loss and no
  decrease in pairwise ordering accuracy. Otherwise current weights remain.
  After evaluation, fitting waits for 10 new/changed eligible reviews. An active
  version comparison prevents concurrent fits from overwriting one another.

`media_analysis::rank_cached_analysis` resolves effective weights for both new
and cached evidence. The effective profile and model version are saved in the
analysis, each candidate's scoring and production manifest. Set
`clipProfile.fusion.useReviewWeights: false` to opt out per request. Explicit
custom weight profiles are preserved; learned models apply to the default
profile family. Existing MP4s are preserved; reviews do not trigger renders.
Failure to fit cannot undo a saved review. Failure to resolve learned weights
uses the requested profile and records the error in analysis evidence.

## Limits

This learns relative ranking among human-reviewed candidates, with selection
bias. Reusing the reserved video across later evaluations is not an independent
scientific benchmark. The UI reports actual review approval rate; validation
does not prove an increase in future approval rate or predict virality. Global
false-positive rate stays null without true-negative intervals, and recall is
limited to annotated positives. Rejected context/duration labels are retained
for future boundary-policy work, not silently turned into weight updates.

The gallery runs in the local desktop app. OneDrive still provides access to
delivered MP4s on a phone; it does not host this local interactive review UI.

## Chronological review

Candidates are still selected and deduplicated by score. Presentation and production
use source-time order within each video/recording. Clip titles are HH:MM:SS.mmm,
using the cut's start in the original source timeline. Export filenames use
HH-MM-SS.mmm.mp4 because Windows forbids colons. Each source/recording has its own
folder under the requested topic; repeated exports receive a suffix and preserve
existing files. Live timestamps refer to the captured recording timeline.

The gallery shows the source separately and keeps review IDs based on source and
interval. Renaming deliveries does not change those IDs or their scores/labels.
Original masters and subtitle projects remain usable. The current model policy version 3 starts
from audio 45%, heatmap 10%, chat 40%, transcript 5%; older fitted models are kept
in history but are not applied automatically to the new baseline.
