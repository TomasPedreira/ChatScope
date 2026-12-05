//! Explainable signal calibration, chat lag estimation and content-aware clip boundaries.
use crate::{
    clip_profiles::{ClipProfile, TimeRange},
    domain_models::{ClipCandidate, SignalPoint, VideoAnalysis},
    moment_detectors::detection_report,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase", deny_unknown_fields)]
pub struct FusionProfile {
    pub enabled: bool,
    pub transcript: bool,
    pub chat: bool,
    pub audio: bool,
    pub transcript_model: String,
    pub weights: BTreeMap<String, f64>,
    pub use_review_weights: bool,
    pub require_interest_evidence: bool,
    pub audio_classification: bool,
    pub semantic_context: bool,
    pub coincidence_window_seconds: f64,
    pub text_feature_weights: BTreeMap<String, f64>,
    pub minimum_score: f64,
    pub chat_lag_seconds: Option<f64>,
    pub maximum_chat_lag_seconds: u32,
}
impl Default for FusionProfile {
    fn default() -> Self {
        Self {
            enabled: true,
            transcript: true,
            chat: true,
            audio: true,
            transcript_model: "small".into(),
            use_review_weights: true,
            require_interest_evidence: true,
            audio_classification: true,
            semantic_context: true,
            coincidence_window_seconds: 6.0,
            text_feature_weights: [
                ("semanticAction".into(), 0.25),
                ("semanticPayoff".into(), 0.25),
                ("semanticReaction".into(), 0.35),
                ("lexicalReaction".into(), 0.15),
            ]
            .into(),
            weights: [
                ("heatmap".into(), 0.10),
                ("chat".into(), 0.40),
                ("transcript".into(), 0.05),
                ("audio".into(), 0.45),
            ]
            .into(),
            minimum_score: 0.35,
            chat_lag_seconds: None,
            maximum_chat_lag_seconds: 15,
        }
    }
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase", deny_unknown_fields)]
pub struct BoundaryProfile {
    pub mode: String,
    pub minimum_seconds: f64,
    /// Soft editorial preference; complete independent exchanges may be shorter.
    pub preferred_minimum_seconds: f64,
    pub maximum_seconds: f64,
    pub context_seconds: f64,
    pub pre_roll_seconds: f64,
    pub reaction_seconds: f64,
    pub event_gap_seconds: f64,
}
impl Default for BoundaryProfile {
    fn default() -> Self {
        Self {
            mode: "adaptive".into(),
            minimum_seconds: 5.0,
            preferred_minimum_seconds: 35.0,
            maximum_seconds: 90.0,
            context_seconds: 12.0,
            pre_roll_seconds: 8.0,
            reaction_seconds: 3.0,
            event_gap_seconds: 6.0,
        }
    }
}
pub fn validate_profiles(
    fusion: &FusionProfile,
    boundaries: &BoundaryProfile,
) -> Result<(), String> {
    if !fusion.minimum_score.is_finite()
        || !fusion.coincidence_window_seconds.is_finite()
        || !(2.0..=15.0).contains(&fusion.coincidence_window_seconds)
        || !(0.0..=1.0).contains(&fusion.minimum_score)
        || fusion.maximum_chat_lag_seconds > 30
        || fusion
            .chat_lag_seconds
            .is_some_and(|v| !v.is_finite() || !(0.0..=30.0).contains(&v))
        || !["tiny", "base", "small", "medium", "large-v3"]
            .contains(&fusion.transcript_model.as_str())
        || fusion.weights.is_empty()
        || fusion.weights.iter().any(|(k, v)| {
            !["heatmap", "audio", "chat", "transcript"].contains(&k.as_str())
                || !v.is_finite()
                || !(0.0..=1.0).contains(v)
        })
        || fusion.weights.values().sum::<f64>() <= 0.0
        || fusion.text_feature_weights.len() != 4
        || fusion.text_feature_weights.iter().any(|(name, value)| {
            ![
                "semanticAction",
                "semanticPayoff",
                "semanticReaction",
                "lexicalReaction",
            ]
            .contains(&name.as_str())
                || !value.is_finite()
                || !(0.0..=1.0).contains(value)
        })
        || fusion.text_feature_weights.values().sum::<f64>() <= 0.0
    {
        return Err("Perfil de signal fusion inválido.".into());
    }
    if !["adaptive", "fixed"].contains(&boundaries.mode.as_str())
        || [
            boundaries.minimum_seconds,
            boundaries.preferred_minimum_seconds,
            boundaries.maximum_seconds,
            boundaries.context_seconds,
            boundaries.pre_roll_seconds,
            boundaries.reaction_seconds,
            boundaries.event_gap_seconds,
        ]
        .iter()
        .any(|v| !v.is_finite())
        || !(5.0..=180.0).contains(&boundaries.minimum_seconds)
        || !(5.0..=180.0).contains(&boundaries.preferred_minimum_seconds)
        || !(boundaries.minimum_seconds..=180.0).contains(&boundaries.maximum_seconds)
        || !(0.0..=60.0).contains(&boundaries.context_seconds)
        || !(0.0..=30.0).contains(&boundaries.pre_roll_seconds)
        || boundaries.pre_roll_seconds >= boundaries.maximum_seconds
        || !(0.0..=15.0).contains(&boundaries.reaction_seconds)
        || !(0.1..=15.0).contains(&boundaries.event_gap_seconds)
    {
        return Err("Limites adaptativos inválidos.".into());
    }
    Ok(())
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Track {
    name: String,
    points: Vec<SignalPoint>,
    #[serde(default = "one")]
    quality: f64,
}
fn one() -> f64 {
    1.0
}
#[derive(Clone, Debug, Deserialize)]
struct Cue {
    start: f64,
    end: f64,
    text: String,
    #[serde(default = "one")]
    quality: f64,
    #[serde(default)]
    semantic: Value,
}
#[derive(Clone)]
struct CalibratedTrack {
    name: String,
    points: Vec<SignalPoint>,
    mean: f64,
    deviation: f64,
    quality: f64,
    contrast: f64,
}
impl CalibratedTrack {
    fn new(track: Track, profile: &ClipProfile) -> Option<Self> {
        let report = detection_report(&track.points, profile)?;
        if !report.eligible || !track.quality.is_finite() || !(0.0..=1.0).contains(&track.quality) {
            return None;
        }
        Some(Self {
            name: track.name,
            points: track.points,
            mean: report.mean,
            deviation: report.standard_deviation,
            contrast: report.contrast,
            quality: track.quality,
        })
    }
    fn calibrate(&self, value: f64) -> f64 {
        let total: f64 = self.points.iter().map(|p| p.end_time - p.start_time).sum();
        let below: f64 = self
            .points
            .iter()
            .filter(|p| p.value < value - 1e-12)
            .map(|p| p.end_time - p.start_time)
            .sum();
        let equal: f64 = self
            .points
            .iter()
            .filter(|p| (p.value - value).abs() < 1e-12)
            .map(|p| p.end_time - p.start_time)
            .sum();
        let percentile = (below + equal * 0.5) / total;
        let prominence = ((value - self.mean) / (3.0 * self.deviation)).clamp(0.0, 1.0);
        (0.6 * ((percentile - 0.5) * 2.0).max(0.0) + 0.4 * prominence).clamp(0.0, 1.0)
    }
    fn score(&self, start: f64, end: f64) -> Option<(f64, f64, f64)> {
        let in_window: Vec<_> = self
            .points
            .iter()
            .filter(|p| p.end_time > start && p.start_time < end)
            .collect();
        if in_window.is_empty() {
            return None;
        }
        let raw = in_window.iter().map(|p| p.value).fold(0.0, f64::max);
        let covered: f64 = in_window
            .iter()
            .map(|p| p.end_time.min(end) - p.start_time.max(start))
            .sum();
        Some((
            raw,
            0.65 * self.calibrate(raw)
                + 0.35
                    * in_window
                        .iter()
                        .map(|p| {
                            self.calibrate(p.value)
                                * (p.end_time.min(end) - p.start_time.max(start))
                        })
                        .sum::<f64>()
                    / covered,
            (covered / (end - start)).clamp(0.0, 1.0),
        ))
    }
}
fn correlation(a: &[f64], b: &[f64]) -> f64 {
    if a.len() < 3 || a.len() != b.len() {
        return 0.0;
    }
    let ma = a.iter().sum::<f64>() / a.len() as f64;
    let mb = b.iter().sum::<f64>() / b.len() as f64;
    let covariance: f64 = a.iter().zip(b).map(|(x, y)| (x - ma) * (y - mb)).sum();
    let va: f64 = a.iter().map(|x| (x - ma).powi(2)).sum();
    let vb: f64 = b.iter().map(|x| (x - mb).powi(2)).sum();
    if va * vb < 1e-12 {
        0.0
    } else {
        covariance / (va * vb).sqrt()
    }
}
fn lag_report(tracks: &mut [Track], bounds: TimeRange, profile: &FusionProfile) -> Value {
    let mut report = json!({"seconds":0.0,"method":"insufficient_evidence","correlation":null,"appliedTo":"detection_only"});
    let mut selected = profile.chat_lag_seconds;
    if selected.is_some() {
        report["method"] = json!("manual");
    } else if let (Some(audio), Some(chat)) = (
        tracks.iter().find(|t| t.name == "audio"),
        tracks.iter().find(|t| t.name == "chat"),
    ) {
        let length = (bounds.end - bounds.start).ceil().min(36000.0) as usize;
        let sample = |track: &Track| -> Vec<f64> {
            let mut values = vec![0.0_f64; length];
            for point in &track.points {
                let left = (point.start_time - bounds.start).floor().max(0.0) as usize;
                let right = ((point.end_time - bounds.start).ceil().max(0.0) as usize).min(length);
                for value in values.iter_mut().take(right).skip(left) {
                    *value = value.max(point.value);
                }
            }
            values
        };
        let a = sample(audio);
        let b = sample(chat);
        let event_count = |values: &[f64]| {
            if values.is_empty() {
                return 0;
            }
            let mean = values.iter().sum::<f64>() / values.len() as f64;
            let deviation = (values.iter().map(|v| (v - mean).powi(2)).sum::<f64>()
                / values.len() as f64)
                .sqrt();
            let threshold = mean + 0.5 * deviation;
            values
                .iter()
                .enumerate()
                .filter(|(i, value)| **value > threshold && (*i == 0 || values[i - 1] <= threshold))
                .count()
        };
        let events = event_count(&a).min(event_count(&b));
        report["independentEvents"] = json!(events);
        if events >= 3 {
            let mut correlations: Vec<_> = (0..=profile.maximum_chat_lag_seconds as usize)
                .filter(|lag| length > *lag + 10)
                .map(|lag| (lag, correlation(&a[..length - lag], &b[lag..])))
                .collect();
            correlations.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
            if let Some(&(lag, corr)) = correlations.first() {
                let alternate = correlations
                    .iter()
                    .filter(|(other, _)| other.abs_diff(lag) > 1)
                    .map(|(_, c)| *c)
                    .fold(-1.0, f64::max);
                report["correlation"] = json!(corr);
                report["margin"] = json!(corr - alternate);
                if corr >= 0.35 && corr - alternate >= 0.08 {
                    selected = Some(lag as f64);
                    report["method"] = json!("cross_correlation");
                } else {
                    report["method"] = json!("ambiguous_no_shift");
                }
            }
        }
    }
    if let Some(lag) = selected {
        report["seconds"] = json!(lag);
        for track in tracks.iter_mut().filter(|t| t.name == "chat") {
            for point in &mut track.points {
                point.start_time = (point.start_time - lag).max(bounds.start);
                point.end_time = (point.end_time - lag).min(bounds.end);
            }
            track.points.retain(|p| p.end_time > p.start_time);
        }
    }
    report
}
fn complete(text: &str) -> bool {
    text.trim_end().ends_with(['.', '!', '?', '…'])
}

fn continues_context(text: &str) -> bool {
    let text = text.trim().to_lowercase();
    [
        "and ",
        "but ",
        "because ",
        "so ",
        "then ",
        "that ",
        "it ",
        "he ",
        "she ",
        "they ",
        "yes",
        "yeah",
        "no,",
        "well,",
        "what do you mean",
        "what about",
        "how about",
        "why is that",
        "e ",
        "mas ",
        "porque ",
        "então ",
        "isso ",
        "ele ",
        "ela ",
        "sim",
        "não,",
        "o que queres dizer",
    ]
    .iter()
    .any(|prefix| text.starts_with(prefix))
}

fn starts_new_topic(text: &str) -> bool {
    let text = text.trim().to_lowercase();
    [
        "hello",
        "hi,",
        "hi!",
        "next ",
        "next,",
        "moving on",
        "on another topic",
        "let's move on",
        "olá",
        "próxima",
        "próximo",
        "a seguir",
        "mudando de assunto",
    ]
    .iter()
    .any(|prefix| text.starts_with(prefix))
}

fn reaction(text: &str) -> bool {
    crate::twitch_chat::is_reaction(text)
        || [
            "[laughter]",
            "[laughs]",
            "[risos]",
            "hahaha",
            "haha",
            "oh my god",
        ]
        .iter()
        .any(|word| text.to_lowercase().contains(word))
}

fn complete_exchange<'a>(cues: impl Iterator<Item = &'a Cue>) -> bool {
    let text = cues
        .map(|cue| cue.text.as_str())
        .collect::<Vec<_>>()
        .join(" ");
    complete(&text)
        && !text.trim_end().ends_with('?')
        && text.split_whitespace().count() >= 8
        && text
            .rsplit_once('?')
            .is_some_and(|(_, answer)| answer.split_whitespace().count() >= 2)
}

/// A sentence is a cue, not an event. Group setup, exchange and reaction before cutting.
fn transcript_events(cues: &[Cue], profile: &ClipProfile) -> Vec<(f64, f64)> {
    let mut events = vec![];
    let mut start = 0;
    for i in 0..cues.len() {
        let next = cues.get(i + 1);
        let question = cues[i].text.trim_end().ends_with('?');
        let followed_by_reaction = next.is_some_and(|n| {
            n.start - cues[i].end < profile.boundaries.event_gap_seconds && reaction(&n.text)
        });
        let duration = cues[i].end - cues[start].start;
        let resolved_exchange = complete_exchange(cues[start..=i].iter());
        let preferred = profile.boundaries.preferred_minimum_seconds.clamp(
            profile.boundaries.minimum_seconds,
            profile.boundaries.maximum_seconds,
        );
        let boundary = next.is_none()
            || next.is_some_and(|n| {
                let gap = n.start - cues[i].end;
                let natural_pause = gap >= profile.boundaries.event_gap_seconds
                    && !question
                    && complete(&cues[i].text)
                    && !continues_context(&n.text)
                    && (duration >= preferred || resolved_exchange);
                // Multiple questions and punchlines can belong to one interaction.
                // Neither punctuation nor reaching the preferred length ends it.
                let semantic_shift = n.semantic["topicShift"].as_f64().unwrap_or(0.0) >= 0.65
                    && gap >= 1.0
                    && duration >= preferred
                    && resolved_exchange;
                let topic_reset = (starts_new_topic(&n.text) || semantic_shift)
                    && !question
                    && complete(&cues[i].text)
                    && (duration >= preferred || resolved_exchange || gap >= 1.0);
                !followed_by_reaction
                    && (topic_reset
                        || natural_pause
                        || gap
                            >= profile
                                .boundaries
                                .context_seconds
                                .max(profile.boundaries.event_gap_seconds))
            })
            || next.is_some_and(|n| {
                n.end - cues[start].start
                    > profile.boundaries.maximum_seconds - profile.boundaries.reaction_seconds
            });
        if boundary {
            events.push((cues[start].start, cues[i].end));
            start = i + 1;
        }
    }
    events
}
fn segment(
    peak: f64,
    cues: &[Cue],
    events: &[(f64, f64)],
    tracks: &[CalibratedTrack],
    bounds: TimeRange,
    profile: &ClipProfile,
) -> (f64, f64, Value) {
    let b = &profile.boundaries;
    if b.mode == "fixed" {
        let w = profile.window(peak, bounds);
        return (
            w.start,
            w.end,
            json!({"method":"fixed_explicit","boundaryQuality":null}),
        );
    }
    let event = events
        .iter()
        .filter(|(s, e)| peak >= *s - b.context_seconds && peak <= *e + b.reaction_seconds)
        .min_by(|a, b| {
            let distance = |(s, e): &&(f64, f64)| {
                if peak < *s {
                    *s - peak
                } else if peak > *e {
                    peak - *e
                } else {
                    0.0
                }
            };
            distance(a).total_cmp(&distance(b))
        });
    let moment_start = event.map_or(peak, |(s, _)| *s);
    let required_start = (moment_start - b.pre_roll_seconds).max(bounds.start);
    let (mut start, mut end, method) = if let Some((s, e)) = event {
        let next_start = events
            .iter()
            .filter(|(left, _)| *left >= *e)
            .map(|(left, _)| *left)
            .fold(bounds.end, f64::min);
        let mut left = (peak - b.context_seconds)
            .min(*s - b.pre_roll_seconds)
            .max(bounds.start);
        // Never start halfway through a cue while adding the requested setup.
        if let Some(cue) = cues.iter().find(|c| c.start < left && c.end > left) {
            left = cue.start;
        }
        (
            left,
            (*e + b.reaction_seconds).min(next_start),
            "transcript_context_v2",
        )
    } else {
        let audio = tracks
            .iter()
            .find(|t| t.name == "audio")
            .or_else(|| tracks.iter().find(|t| t.name == "chat"));
        let mut s = (peak - b.context_seconds.max(b.pre_roll_seconds)).max(bounds.start);
        let mut e = (peak + b.reaction_seconds + 2.0).min(bounds.end);
        if let Some(audio) = audio {
            if let Some(p) = audio
                .points
                .iter()
                .filter(|p| {
                    p.end_time <= s && p.end_time >= s - b.context_seconds && p.value < audio.mean
                })
                .max_by(|a, b| a.end_time.total_cmp(&b.end_time))
            {
                s = p.end_time;
            }
            if let Some(p) = audio
                .points
                .iter()
                .filter(|p| {
                    p.start_time >= peak + b.reaction_seconds
                        && p.start_time <= peak + b.maximum_seconds / 2.0
                        && p.value < audio.mean
                })
                .min_by(|a, b| a.start_time.total_cmp(&b.start_time))
            {
                e = p.start_time + b.reaction_seconds;
            }
        }
        (s, e, "acoustic_boundaries_low_confidence")
    };
    start = start.max(bounds.start);
    end = end.min(bounds.end);
    start = start.min(peak);
    end = end.max((peak + 0.1).min(bounds.end));
    if end - start > b.maximum_seconds {
        // Optional setup may shrink, but the explicit preamble stays before
        // the detected moment. Prefer a complete cue ending within the limit.
        start = (end - b.maximum_seconds).min(required_start).max(start);
        if end - start > b.maximum_seconds {
            let limit = start + b.maximum_seconds;
            end = cues
                .iter()
                .filter(|c| c.end <= limit && c.end > peak)
                .map(|c| c.end)
                .max_by(f64::total_cmp)
                .unwrap_or(limit)
                .min(bounds.end);
        }
    }
    let minimum = b.minimum_seconds.min(bounds.end - bounds.start);
    if end - start < minimum {
        start = (start - (minimum - (end - start)) / 2.0).max(bounds.start);
        end = (start + minimum).min(bounds.end);
        start = (end - minimum).max(bounds.start);
    }
    let overlapping: Vec<_> = cues
        .iter()
        .filter(|c| c.end > start && c.start < end)
        .collect();
    let speech: f64 = overlapping
        .iter()
        .map(|c| c.end.min(end) - c.start.max(start))
        .sum();
    let whole = overlapping
        .iter()
        .all(|c| c.start >= start - 0.05 && c.end <= end + 0.05);
    let payoff = overlapping.last().is_some_and(|c| complete(&c.text));
    let event_count = events
        .iter()
        .filter(|(s, e)| *s < end && *e > start)
        .count();
    let has_text = !overlapping.is_empty();
    let standalone_exchange = complete_exchange(overlapping.iter().copied());
    let boundary_quality = if has_text {
        0.4 * if whole { 1.0 } else { 0.4 }
            + 0.35 * if payoff { 1.0 } else { 0.4 }
            + 0.25 / (event_count.max(1) as f64)
    } else {
        0.4
    };
    (
        start,
        end,
        json!({"version":2,"method":method,"preRollRequestedSeconds":b.pre_roll_seconds,"preRollActualSeconds":(moment_start-start).max(0.0),"momentStart":moment_start,"momentEnd":event.map(|(_,e)|*e).unwrap_or(peak),"preRollLimitedBySource":moment_start-bounds.start < b.pre_roll_seconds,"preferredMinimumSeconds":b.preferred_minimum_seconds,"belowPreferredDuration":end-start < b.preferred_minimum_seconds,"standaloneExchange":standalone_exchange,"hasTranscript":has_text,"contextCompleteness":if has_text{json!(if whole{1.0}else{0.4})}else{Value::Null},"payoffCompleteness":if has_text{json!(if payoff{1.0}else{0.4})}else{Value::Null},"eventFocus":if has_text{json!(event_count)}else{Value::Null},"boundaryQuality":boundary_quality,"nonSpeechRatio":if has_text{json!((1.0-speech/(end-start)).clamp(0.0,1.0))}else{Value::Null},"note":"Context preference is soft: independent complete exchanges may be shorter. Metrics remain discourse heuristics."}),
    )
}

fn window_scores(
    tracks: &[CalibratedTrack],
    start: f64,
    end: f64,
    profile: &ClipProfile,
) -> (f64, f64, serde_json::Map<String, Value>) {
    let mut numerator = 0.0;
    let mut denominator = 0.0;
    let mut scores = serde_json::Map::new();
    for track in tracks {
        let Some((raw, calibrated, coverage)) = track.score(start, end) else {
            continue;
        };
        let weight = *profile.fusion.weights.get(&track.name).unwrap_or(&0.0);
        let effective = weight * track.quality * coverage;
        numerator += effective * calibrated;
        denominator += effective;
        scores.insert(track.name.clone(),json!({"raw":raw,"calibrated":calibrated,"quality":track.quality,"coverage":coverage,"weight":weight,"effectiveWeight":effective}));
    }
    (numerator, denominator, scores)
}

/// Recompute comparable temporal features for a reviewed MP4 without changing
/// its interval, bytes or review identity. Negatives remain scoreable below the
/// production threshold; otherwise rejected clips would disappear from training.
pub fn rescore_reviewed_interval(
    mut candidate: ClipCandidate,
    evidence: &Value,
    bounds: TimeRange,
    profile: &ClipProfile,
) -> Result<ClipCandidate, String> {
    profile.validate()?;
    if !candidate.start.is_finite()
        || !candidate.end.is_finite()
        || !candidate.peak.is_finite()
        || !bounds.start.is_finite()
        || !bounds.end.is_finite()
        || candidate.start < bounds.start
        || candidate.end > bounds.end + 0.001
        || candidate.end <= candidate.start
    {
        return Err("Intervalo revisto inválido.".into());
    }
    let mut tracks: Vec<Track> =
        serde_json::from_value(evidence["tracks"].clone()).map_err(|e| e.to_string())?;
    if tracks.len() > 4 || tracks.iter().any(|t| t.points.len() > 36000) {
        return Err("Evidência de revisão demasiado extensa.".into());
    }
    let lag = lag_report(&mut tracks, bounds, &profile.fusion);
    let tracks: Vec<_> = tracks
        .into_iter()
        .filter_map(|t| CalibratedTrack::new(t, profile))
        .collect();
    let mut cues: Vec<Cue> =
        serde_json::from_value(evidence["transcript"]["segments"].clone()).unwrap_or_default();
    cues.retain(|c| c.quality.is_finite() && c.quality >= 0.45);
    let peak = candidate.peak.clamp(
        candidate.start,
        (candidate.end - 0.001).max(candidate.start),
    );
    let half = profile.fusion.coincidence_window_seconds / 2.0;
    let left = (peak - half).max(candidate.start);
    let right = (peak + half).min(candidate.end);
    let (numerator, denominator, scores) = window_scores(&tracks, left, right, profile);
    if denominator <= 0.0 {
        return Err("Sem sinais comparáveis para recalibrar esta avaliação.".into());
    }
    let events = transcript_events(&cues, profile);
    let (_, _, derived) = segment(peak, &cues, &events, &tracks, bounds, profile);
    let original = candidate.scoring.clone();
    let mut boundaries = original
        .as_ref()
        .map(|s| s["boundaries"].clone())
        .filter(Value::is_object)
        .unwrap_or_else(|| derived.clone());
    for key in ["momentStart", "momentEnd"] {
        boundaries[key] = derived[key].clone();
    }
    boundaries["preRollActualSeconds"] =
        json!((derived["momentStart"].as_f64().unwrap_or(peak) - candidate.start).max(0.0));
    boundaries["reviewedIntervalUnchanged"] = json!(true);
    let interest = numerator / denominator;
    let quality = boundaries["boundaryQuality"].as_f64().unwrap_or(0.4);
    let score = interest * (0.85 + 0.15 * quality);
    candidate.scoring = Some(
        json!({"version":2,"featureSchema":"temporal_window_v1","stage":"reviewed_interval", "clipScore":score*100.0,"interestScore":interest,
        "signalScores":scores,"boundaries":boundaries,"chatLag":lag,"temporalWindow":{"start":left,"end":right,"seconds":profile.fusion.coincidence_window_seconds},
        "evidenceCoverage":(denominator/profile.fusion.weights.values().sum::<f64>()).clamp(0.0,1.0),"probability":false,
        "originalScoring":original,"rescoredFromStoredEvidence":true,"legacyEvidenceFallback":evidence["legacyEvidenceFallback"]}),
    );
    candidate.strength = score;
    Ok(candidate)
}

pub fn rank(
    analysis: &mut VideoAnalysis,
    bounds: TimeRange,
    profile: &ClipProfile,
) -> Result<(), String> {
    if !profile.fusion.enabled {
        return Ok(());
    }
    let mut tracks: Vec<Track> = serde_json::from_value(
        analysis
            .evidence
            .get("tracks")
            .cloned()
            .unwrap_or(json!([])),
    )
    .map_err(|e| format!("Sinais inválidos: {e}"))?;
    let allowed = ["heatmap", "audio", "chat", "transcript"];
    let mut names = std::collections::HashSet::new();
    if tracks.len() > 4
        || tracks.iter().any(|t| {
            !allowed.contains(&t.name.as_str())
                || t.points.len() > 36000
                || !names.insert(&t.name)
                || !t.quality.is_finite()
                || !(0.0..=1.0).contains(&t.quality)
                || t.points.iter().enumerate().any(|(i, p)| {
                    p.start_time < bounds.start - 0.01
                        || p.end_time > bounds.end + 0.01
                        || (i > 0 && p.start_time < t.points[i - 1].end_time - 0.001)
                })
        })
    {
        return Err("Demasiados sinais ou amostras.".into());
    }
    if tracks.is_empty() {
        tracks.push(Track {
            name: if analysis.signal == "youtube_heatmap" {
                "heatmap"
            } else {
                "audio"
            }
            .into(),
            points: analysis.points.clone(),
            quality: 1.0,
        });
    }
    let lag = lag_report(&mut tracks, bounds, &profile.fusion);
    let mut cues: Vec<Cue> = serde_json::from_value(
        analysis
            .evidence
            .get("transcript")
            .and_then(|v| v.get("segments"))
            .cloned()
            .unwrap_or(json!([])),
    )
    .map_err(|e| format!("Transcrição inválida: {e}"))?;
    if cues.len() > 20000
        || cues.iter().enumerate().any(|(i, c)| {
            !c.start.is_finite()
                || !c.end.is_finite()
                || c.start < bounds.start - 0.01
                || c.end > bounds.end + 0.01
                || c.end <= c.start
                || c.text.len() > 10000
                || (i > 0 && c.start < cues[i - 1].start)
        })
    {
        return Err("Timeline da transcrição inválida.".into());
    }
    cues.retain(|cue| cue.quality.is_finite() && cue.quality >= 0.45);
    let primary_collected = tracks.iter().any(|t| {
        (t.name == "audio" || t.name == "chat") && !t.points.is_empty() && t.quality > 0.0
    });
    let tracks: Vec<_> = tracks
        .into_iter()
        .filter_map(|t| CalibratedTrack::new(t, profile))
        .collect();
    let events = transcript_events(&cues, profile);
    let mut anchors = vec![];
    for track in &tracks {
        let threshold =
            track.mean + profile.detection.standard_deviation_multiplier * track.deviation;
        for (i, p) in track.points.iter().enumerate() {
            if p.value >= threshold
                && i.checked_sub(1)
                    .is_none_or(|j| p.value > track.points[j].value)
                && track.points.get(i + 1).is_none_or(|n| p.value >= n.value)
            {
                anchors.push((p.start_time + p.end_time) / 2.0);
            }
        }
    }
    // Text can propose candidates independently from loudness or audience peaks.
    for (start, end) in &events {
        if tracks
            .iter()
            .find(|t| t.name == "transcript")
            .and_then(|t| t.score(*start, *end))
            .is_some_and(|(raw, _, _)| raw >= 0.55)
        {
            anchors.push((start + end) / 2.0);
        }
    }
    anchors.sort_by(f64::total_cmp);
    anchors.dedup_by(|a, b| (*a - *b).abs() < 0.5);
    let expected: f64 = profile.fusion.weights.values().sum();
    let mut candidates = vec![];
    let mut incomplete_short_events = 0;
    for peak in anchors {
        if peak < bounds.start || peak >= bounds.end {
            continue;
        }
        let (start, end, boundaries) = segment(peak, &cues, &events, &tracks, bounds, profile);
        if peak < start || peak >= end {
            continue;
        }
        if boundaries["hasTranscript"] == true
            && boundaries["belowPreferredDuration"] == true
            && boundaries["standaloneExchange"] != true
        {
            incomplete_short_events += 1;
            continue;
        }
        let window_seconds = profile.fusion.coincidence_window_seconds;
        let scoring_start = (peak - window_seconds / 2.0).max(start);
        let scoring_end = (peak + window_seconds / 2.0).min(end);
        let (numerator, denominator, scores) =
            window_scores(&tracks, scoring_start, scoring_end, profile);
        if denominator <= 0.0 {
            continue;
        }
        // Sentence shape supplies context, not independent evidence of interest.
        let primary_available = primary_collected;
        if profile.fusion.require_interest_evidence
            && primary_available
            && !scores.iter().any(|(name, value)| {
                (name == "audio" || name == "chat")
                    && value["effectiveWeight"].as_f64().unwrap_or(0.0) > 0.0
                    && value["calibrated"].as_f64().unwrap_or(0.0) >= profile.fusion.minimum_score
            })
        {
            continue;
        }
        let stage = if profile.fusion.require_interest_evidence && !primary_available {
            "prospect"
        } else {
            "verified_signals"
        };
        if stage == "prospect" && !scores.contains_key("heatmap") {
            continue;
        }
        let interest = numerator / denominator;
        let boundary_quality = boundaries["boundaryQuality"].as_f64().unwrap_or(0.5);
        let score = (interest * (0.85 + 0.15 * boundary_quality)).clamp(0.0, 1.0);
        if score < profile.fusion.minimum_score {
            continue;
        }
        let names = scores.keys().cloned().collect::<Vec<_>>().join(", ");
        let coincident = scores
            .iter()
            .filter(|(name, value)| {
                (*name == "audio" || *name == "chat")
                    && value["calibrated"].as_f64().unwrap_or(0.0) >= profile.fusion.minimum_score
            })
            .count();
        candidates.push(ClipCandidate{start,end,peak,strength:score,signal:"signal_fusion".into(),reason:format!("{} {:.0}/100 · {names} · {:.1}s",if stage=="prospect"{"Prospect"}else{"ClipScore"},score*100.0,end-start),scoring:Some(json!({"version":2,"featureSchema":"temporal_window_v1","stage":stage,"clipScore":score*100.0,"interestScore":interest,"temporalWindow":{"start":scoring_start,"end":scoring_end,"seconds":window_seconds,"coincidentPrimarySignals":coincident,"aggregation":"0.65 calibrated peak + 0.35 calibrated mean in the same window"},"evidenceCoverage":(denominator/expected).clamp(0.0,1.0),"signalScores":scores,"boundaries":boundaries,"chatLag":lag,"probability":false}))});
    }
    candidates.sort_by(|a, b| {
        b.strength
            .total_cmp(&a.strength)
            .then(a.start.total_cmp(&b.start))
    });
    let mut selected: Vec<ClipCandidate> = vec![];
    for candidate in candidates {
        if selected.iter().all(|c| {
            let overlap = (candidate.end.min(c.end) - candidate.start.max(c.start)).max(0.0);
            overlap / (candidate.end - candidate.start).min(c.end - c.start) < 0.6
        }) {
            selected.push(candidate);
        }
        if profile
            .max_moments
            .is_some_and(|limit| selected.len() >= limit)
        {
            break;
        }
    }
    analysis.clip_candidates = selected;
    analysis.evidence["fusionReport"] = json!({"version":1,"boundaryVersion":2,"rejectedIncompleteShortEvents":incomplete_short_events,"calibration":"duration_weighted_percentile_and_prominence_v1","minimumScore":profile.fusion.minimum_score,"weights":profile.fusion.weights,"chatLag":lag,"tracks":tracks.iter().map(|t|json!({"name":t.name,"mean":t.mean,"standardDeviation":t.deviation,"contrast":t.contrast,"quality":t.quality,"sampleCount":t.points.len()})).collect::<Vec<_>>(),"candidateCount":analysis.clip_candidates.len(),"boundaryMode":profile.boundaries.mode});
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distant_audio_and_chat_peaks_cannot_add_up_across_a_long_interaction() {
        let profile = ClipProfile::default();
        let cues = json!([{"start":10,"end":20,"text":"Why did that surprising thing happen?"},{"start":20,"end":70,"text":"Because the entire interaction had an unexpected and very funny ending!"}]);
        let audio = points(100, &[(20, 22, 0.9)]);
        let mut aligned = analysis(
            json!([{"name":"audio","quality":0.9,"points":audio},{"name":"chat","quality":0.9,"points":points(100,&[(20,22,0.9)])}]),
            cues.clone(),
            &profile,
        );
        let mut distant = analysis(
            json!([{"name":"audio","quality":0.9,"points":points(100,&[(20,22,0.9)])},{"name":"chat","quality":0.9,"points":points(100,&[(50,52,0.9)])}]),
            cues,
            &profile,
        );
        rank(
            &mut aligned,
            TimeRange {
                start: 0.0,
                end: 100.0,
            },
            &profile,
        )
        .unwrap();
        rank(
            &mut distant,
            TimeRange {
                start: 0.0,
                end: 100.0,
            },
            &profile,
        )
        .unwrap();
        assert!(aligned.clip_candidates[0].strength > distant.clip_candidates[0].strength + 0.20);
        assert_eq!(
            aligned.clip_candidates[0].scoring.as_ref().unwrap()["temporalWindow"]["coincidentPrimarySignals"],
            2
        );
        assert!(distant.clip_candidates.iter().all(
            |c| c.scoring.as_ref().unwrap()["temporalWindow"]["coincidentPrimarySignals"] == 1
        ));
    }
    #[test]
    fn uncertain_asr_does_not_define_context_boundaries() {
        let profile = ClipProfile::default();
        let mut value = analysis(
            json!([{"name":"audio","quality":0.9,"points":points(100,&[(40,43,0.9)])}]),
            json!([{"start":10,"end":80,"text":"A suspicious invented story.","quality":0.1}]),
            &profile,
        );
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 100.0,
            },
            &profile,
        )
        .unwrap();
        assert!(!value.clip_candidates.is_empty());
        assert_eq!(
            value.clip_candidates[0].scoring.as_ref().unwrap()["boundaries"]["hasTranscript"],
            false
        );
    }
    #[test]
    fn rejected_legacy_cuts_can_receive_temporal_features_without_changing_the_cut() {
        let profile = ClipProfile::default();
        let value = analysis(
            json!([{"name":"audio","quality":0.45,"points":points(100,&[(50,53,0.9)])},{"name":"chat","quality":0.9,"points":points(100,&[(70,73,0.9)])}]),
            json!([]),
            &profile,
        );
        let candidate = ClipCandidate {
            start: 5.0,
            end: 30.0,
            peak: 10.0,
            strength: 0.9,
            signal: "signal_fusion".into(),
            reason: "Legacy cut".into(),
            scoring: Some(json!({"version":1,"boundaries":{"version":2,"boundaryQuality":0.4}})),
        };
        let scored = rescore_reviewed_interval(
            candidate,
            &value.evidence,
            TimeRange {
                start: 0.0,
                end: 100.0,
            },
            &profile,
        )
        .unwrap();
        assert_eq!((scored.start, scored.end, scored.peak), (5.0, 30.0, 10.0));
        assert_eq!(scored.strength, 0.0);
        assert_eq!(scored.scoring.as_ref().unwrap()["version"], 2);
        assert_eq!(
            scored.scoring.as_ref().unwrap()["originalScoring"]["version"],
            1
        );
    }
    #[test]
    fn transcript_structure_alone_cannot_claim_an_interesting_moment() {
        let mut profile = ClipProfile::default();
        let mut value = analysis(
            json!([{"name":"transcript","quality":0.9,"points":points(100,&[(10,45,0.9)])}]),
            json!([{"start":10,"end":20,"text":"Why did that happen?"},{"start":20,"end":45,"text":"Because the entire explanation was different from what we had expected!"}]),
            &profile,
        );
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 100.0,
            },
            &profile,
        )
        .unwrap();
        assert!(value.clip_candidates.is_empty());
        profile.fusion.require_interest_evidence = false;
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 100.0,
            },
            &profile,
        )
        .unwrap();
        assert!(!value.clip_candidates.is_empty());
    }
    #[test]
    fn preamble_precedes_event_onset_and_survives_the_duration_limit() {
        let mut profile = ClipProfile::default();
        profile.boundaries.context_seconds = 0.0;
        let cues = vec![
            Cue {
                start: 50.0,
                end: 55.0,
                text: "Why did it happen?".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
            Cue {
                start: 55.0,
                end: 75.0,
                text: "Because we chose the wrong answer!".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
        ];
        let events = vec![(50.0, 75.0)];
        let (start, end, metadata) = segment(
            56.0,
            &cues,
            &events,
            &[],
            TimeRange {
                start: 0.0,
                end: 100.0,
            },
            &profile,
        );
        assert_eq!(start, 42.0);
        assert!(end >= 75.0);
        assert_eq!(metadata["preRollActualSeconds"], 8.0);
        profile.boundaries.maximum_seconds = 20.0;
        let (start, end, _) = segment(
            56.0,
            &cues,
            &events,
            &[],
            TimeRange {
                start: 0.0,
                end: 100.0,
            },
            &profile,
        );
        assert!(start <= 42.0 && end > 56.0 && end - start <= 20.0);
        let (_, _, metadata) = segment(
            56.0,
            &cues,
            &events,
            &[],
            TimeRange {
                start: 47.0,
                end: 100.0,
            },
            &profile,
        );
        assert_eq!(metadata["preRollActualSeconds"], 3.0);
        assert_eq!(metadata["preRollLimitedBySource"], true);
    }

    #[test]
    fn sentence_punctuation_does_not_turn_each_line_into_a_clip() {
        let profile = ClipProfile::default();
        let cues = vec![
            Cue {
                start: 2.0,
                end: 7.0,
                text: "There is some setup to this story.".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
            Cue {
                start: 7.0,
                end: 12.0,
                text: "But he had a different plan.".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
            Cue {
                start: 12.0,
                end: 17.0,
                text: "Then everything started going wrong.".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
            Cue {
                start: 17.0,
                end: 23.0,
                text: "So he tried the obvious solution.".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
            Cue {
                start: 23.0,
                end: 29.0,
                text: "And that made the ending even funnier!".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
        ];
        let events = transcript_events(&cues, &profile);
        assert_eq!(events, vec![(2.0, 29.0)]);
        let (start, end, metadata) = segment(
            24.0,
            &cues,
            &events,
            &[],
            TimeRange {
                start: 0.0,
                end: 40.0,
            },
            &profile,
        );
        assert!(start <= 2.0 && end >= 29.0);
        assert_eq!(metadata["version"], 2);
    }

    #[test]
    fn an_isolated_short_reply_is_not_a_standalone_moment() {
        let profile = ClipProfile::default();
        let mut value = analysis(
            json!([{"name":"audio","quality":0.9,"points":points(60,&[(40,42,0.9)])}]),
            json!([{"start":40,"end":42,"text":"Yeah, exactly."}]),
            &profile,
        );
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 60.0,
            },
            &profile,
        )
        .unwrap();
        assert!(value.clip_candidates.is_empty());
        assert!(
            value.evidence["fusionReport"]["rejectedIncompleteShortEvents"]
                .as_u64()
                .unwrap()
                > 0
        );
    }

    #[test]
    fn audio_valley_cannot_remove_the_requested_setup() {
        let profile = ClipProfile::default();
        let track = CalibratedTrack::new(
            Track {
                name: "audio".into(),
                points: points(60, &[(20, 25, 0.9)]),
                quality: 0.9,
            },
            &profile,
        )
        .unwrap();
        let (start, end, _) = segment(
            20.5,
            &[],
            &[],
            &[track],
            TimeRange {
                start: 0.0,
                end: 60.0,
            },
            &profile,
        );
        assert!(start <= 20.5 - profile.boundaries.context_seconds);
        assert!(end >= 25.0);
    }

    #[test]
    fn complete_independent_exchanges_may_remain_below_the_soft_preference() {
        let profile = ClipProfile::default();
        let cues = vec![
            Cue {
                start: 3.0,
                end: 6.0,
                text: "Why is that funny?".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
            Cue {
                start: 6.0,
                end: 10.0,
                text: "Because it was the wrong person!".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
            Cue {
                start: 20.0,
                end: 23.0,
                text: "What was the price?".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
            Cue {
                start: 23.0,
                end: 28.0,
                text: "It was free!".into(),
                quality: 1.0,
                semantic: Value::Null,
            },
        ];
        assert_eq!(
            transcript_events(&cues, &profile),
            vec![(3.0, 10.0), (20.0, 28.0)]
        );
        let (start, end, _) = segment(
            7.0,
            &cues,
            &transcript_events(&cues, &profile),
            &[],
            TimeRange {
                start: 0.0,
                end: 40.0,
            },
            &profile,
        );
        assert!(end - start < profile.boundaries.preferred_minimum_seconds);
        assert!(
            end <= 20.0,
            "Do not end halfway through the next independent question"
        );
    }
    fn points(length: usize, spikes: &[(usize, usize, f64)]) -> Vec<SignalPoint> {
        (0..length)
            .map(|i| SignalPoint {
                start_time: i as f64,
                end_time: (i + 1) as f64,
                value: spikes
                    .iter()
                    .find(|(s, e, _)| i >= *s && i < *e)
                    .map_or(0.0, |(_, _, v)| *v),
            })
            .collect()
    }
    fn analysis(tracks: Value, cues: Value, profile: &ClipProfile) -> VideoAnalysis {
        serde_json::from_value(json!({"clipProfile":profile,"availability":"available","heatmap":[],"points":[],"signal":"audio_energy","timeOrigin":"source","moments":[],"extractorVersion":"fixture","evidence":{"tracks":tracks,"transcript":{"segments":cues}}})).unwrap()
    }
    #[test]
    fn same_raw_value_is_calibrated_against_each_signal_distribution() {
        let profile = ClipProfile::default();
        let low = CalibratedTrack::new(
            Track {
                name: "audio".into(),
                points: points(100, &[(0, 99, 0.1), (99, 100, 0.8)]),
                quality: 1.0,
            },
            &profile,
        )
        .unwrap();
        let high = CalibratedTrack::new(
            Track {
                name: "heatmap".into(),
                points: points(100, &[(0, 50, 0.8), (50, 100, 0.95)]),
                quality: 1.0,
            },
            &profile,
        )
        .unwrap();
        assert!(low.calibrate(0.8) > high.calibrate(0.8) + 0.4);
    }
    #[test]
    fn separates_two_complete_events_in_a_minute_into_short_different_clips() {
        let mut profile = ClipProfile::default();
        profile.duration_seconds = 60.0;
        let cues = json!([{"start":6,"end":10,"text":"Why did you do that?"},{"start":10,"end":18,"text":"Because I did not see it!"},{"start":39,"end":43,"text":"What did he say?"},{"start":43,"end":48,"text":"He said it was free!"}]);
        let tracks = json!([{"name":"audio","quality":0.9,"points":points(60,&[(10,12,0.9),(44,46,0.8)])},{"name":"transcript","quality":0.9,"points":points(60,&[(6,18,0.8),(39,48,0.85)])}]);
        let mut value = analysis(tracks, cues, &profile);
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 60.0,
            },
            &profile,
        )
        .unwrap();
        assert_eq!(value.clip_candidates.len(), 2);
        assert!(value.clip_candidates.iter().all(|c| c.end - c.start < 25.0));
        assert!(
            value
                .clip_candidates
                .iter()
                .any(|c| c.start <= 6.0 && c.end >= 18.0)
        );
        assert!(
            value
                .clip_candidates
                .iter()
                .any(|c| c.start <= 39.0 && c.end >= 48.0)
        );
    }
    #[test]
    fn unavailable_signals_renormalize_without_zero_votes_or_fake_confidence() {
        let profile = ClipProfile::default();
        let mut value = analysis(
            json!([{"name":"heatmap","quality":0.9,"points":points(60,&[(20,23,0.9)])}]),
            json!([]),
            &profile,
        );
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 60.0,
            },
            &profile,
        )
        .unwrap();
        assert!(!value.clip_candidates.is_empty());
        let scoring = value.clip_candidates[0].scoring.as_ref().unwrap();
        assert_eq!(scoring["signalScores"].as_object().unwrap().len(), 1);
        assert!(scoring["evidenceCoverage"].as_f64().unwrap() < 0.5);
        assert_eq!(scoring["probability"], false);
    }
    #[test]
    fn flat_signals_never_fill_a_clip_quota() {
        let profile = ClipProfile::default();
        let mut value = analysis(
            json!([{"name":"audio","quality":1,"points":points(60,&[(0,60,0.8)])}]),
            json!([]),
            &profile,
        );
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 60.0,
            },
            &profile,
        )
        .unwrap();
        assert!(value.clip_candidates.is_empty());
    }
    #[test]
    fn chat_lag_is_estimated_with_independent_events_and_not_for_flat_activity() {
        let profile = FusionProfile::default();
        let mut tracks = vec![
            Track {
                name: "audio".into(),
                points: points(70, &[(10, 12, 0.9), (27, 29, 0.7), (49, 51, 1.0)]),
                quality: 1.0,
            },
            Track {
                name: "chat".into(),
                points: points(70, &[(14, 16, 0.9), (31, 33, 0.7), (53, 55, 1.0)]),
                quality: 1.0,
            },
        ];
        let report = lag_report(
            &mut tracks,
            TimeRange {
                start: 0.0,
                end: 70.0,
            },
            &profile,
        );
        assert_eq!(report["seconds"], 4.0);
        assert_eq!(report["method"], "cross_correlation");
        assert_eq!(
            tracks[1]
                .points
                .iter()
                .find(|p| p.value > 0.5)
                .unwrap()
                .start_time,
            10.0
        );
        let mut flat = vec![
            Track {
                name: "audio".into(),
                points: points(70, &[(0, 70, 0.5)]),
                quality: 1.0,
            },
            Track {
                name: "chat".into(),
                points: points(70, &[(0, 70, 0.5)]),
                quality: 1.0,
            },
        ];
        let report = lag_report(
            &mut flat,
            TimeRange {
                start: 0.0,
                end: 70.0,
            },
            &profile,
        );
        assert_eq!(report["seconds"], 0.0);
        assert_ne!(report["method"], "cross_correlation");
    }
    #[test]
    fn fixed_mode_and_invalid_policies_remain_explicit() {
        let mut profile = ClipProfile::default();
        profile.boundaries.mode = "fixed".into();
        let mut value = analysis(
            json!([{"name":"audio","quality":1,"points":points(60,&[(25,27,0.9)])}]),
            json!([]),
            &profile,
        );
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 60.0,
            },
            &profile,
        )
        .unwrap();
        assert!(
            (value.clip_candidates[0].end - value.clip_candidates[0].start - 30.0).abs() < 0.001
        );
        profile.fusion.weights.insert("audio".into(), f64::NAN);
        assert!(profile.validate().is_err());
    }

    #[test]
    fn adjacent_question_answer_pairs_stay_in_one_interaction() {
        let profile = ClipProfile::default();
        let mut value = analysis(
            json!([{"name":"audio","quality":0.9,"points":points(40,&[(10,12,0.9),(24,26,0.85)])},{"name":"transcript","quality":0.9,"points":points(40,&[(6,16,0.8),(18,28,0.85)])}]),
            json!([{"start":6,"end":10,"text":"Why did that happen?"},{"start":10,"end":16,"text":"Because he had no idea!"},{"start":18,"end":22,"text":"What was the price?"},{"start":22,"end":28,"text":"He said it was free!"}]),
            &profile,
        );
        rank(
            &mut value,
            TimeRange {
                start: 0.0,
                end: 40.0,
            },
            &profile,
        )
        .unwrap();
        assert_eq!(value.clip_candidates.len(), 1);
        assert!(value.clip_candidates[0].start <= 6.0 && value.clip_candidates[0].end >= 28.0);
    }

    #[test]
    fn one_burst_is_not_enough_to_calibrate_lag_and_duplicates_are_rejected() {
        let profile = ClipProfile::default();
        let mut tracks = vec![
            Track {
                name: "audio".into(),
                points: points(60, &[(10, 20, 0.9)]),
                quality: 1.0,
            },
            Track {
                name: "chat".into(),
                points: points(60, &[(14, 24, 0.9)]),
                quality: 1.0,
            },
        ];
        let report = lag_report(
            &mut tracks,
            TimeRange {
                start: 0.0,
                end: 60.0,
            },
            &profile.fusion,
        );
        assert_eq!(report["seconds"], 0.0);
        assert_eq!(report["method"], "insufficient_evidence");
        let mut value = analysis(
            json!([{"name":"audio","quality":1,"points":points(60,&[(10,20,0.9)])},{"name":"audio","quality":1,"points":points(60,&[(10,20,0.9)])}]),
            json!([]),
            &profile,
        );
        assert!(
            rank(
                &mut value,
                TimeRange {
                    start: 0.0,
                    end: 60.0
                },
                &profile
            )
            .is_err()
        );
    }
}
