//! Detectors consume normalized signals, independent of the acquisition transport.
use crate::{
    clip_profiles::{ClipProfile, TimeRange},
    domain_models::{ClipCandidate, SignalPoint},
};
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct DetectionReport {
    pub method: String,
    pub version: u8,
    pub mean: f64,
    pub standard_deviation: f64,
    pub threshold: f64,
    pub contrast: f64,
    pub minimum_contrast: f64,
    pub standard_deviation_multiplier: f64,
    pub eligible: bool,
    pub sample_count: usize,
}

/// Weight by represented seconds so a cropped edge bin is not a full sample.
pub fn detection_report(points: &[SignalPoint], profile: &ClipProfile) -> Option<DetectionReport> {
    if points.is_empty()
        || points.iter().any(|point| {
            !point.value.is_finite()
                || !(0.0..=1.0).contains(&point.value)
                || !point.start_time.is_finite()
                || !point.end_time.is_finite()
                || point.end_time <= point.start_time
        })
    {
        return None;
    }
    let seconds: f64 = points
        .iter()
        .map(|point| point.end_time - point.start_time)
        .sum();
    let mean = points
        .iter()
        .map(|point| point.value * (point.end_time - point.start_time))
        .sum::<f64>()
        / seconds;
    let variance = points
        .iter()
        .map(|point| (point.value - mean).powi(2) * (point.end_time - point.start_time))
        .sum::<f64>()
        / seconds;
    let standard_deviation = variance.max(0.0).sqrt();
    let minimum = points
        .iter()
        .map(|point| point.value)
        .fold(f64::INFINITY, f64::min);
    let maximum = points
        .iter()
        .map(|point| point.value)
        .fold(f64::NEG_INFINITY, f64::max);
    let contrast = maximum - minimum;
    let policy = &profile.detection;
    Some(DetectionReport {
        method: policy.method.clone(),
        version: policy.version,
        mean,
        standard_deviation,
        threshold: mean + policy.standard_deviation_multiplier * standard_deviation,
        contrast,
        minimum_contrast: policy.minimum_contrast,
        standard_deviation_multiplier: policy.standard_deviation_multiplier,
        eligible: standard_deviation > 1e-12 && contrast >= policy.minimum_contrast,
        sample_count: points.len(),
    })
}

pub trait MomentDetector<T: ?Sized> {
    fn detect(&self, input: &T, bounds: TimeRange, profile: &ClipProfile) -> Vec<ClipCandidate>;
}
pub struct HeatmapDetector;
pub struct AudioEnergyDetector;
impl MomentDetector<[SignalPoint]> for AudioEnergyDetector {
    fn detect(
        &self,
        input: &[SignalPoint],
        bounds: TimeRange,
        profile: &ClipProfile,
    ) -> Vec<ClipCandidate> {
        let mut clip_candidates = detect_heatmap(input, bounds, profile);
        for moment in &mut clip_candidates {
            moment.signal = "audio_energy".into();
            moment.reason = "Pico de energia no áudio · confirmar contexto".into();
        }
        clip_candidates
    }
}
impl MomentDetector<[SignalPoint]> for HeatmapDetector {
    fn detect(
        &self,
        input: &[SignalPoint],
        bounds: TimeRange,
        profile: &ClipProfile,
    ) -> Vec<ClipCandidate> {
        detect_heatmap(input, bounds, profile)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn points(values: &[f64]) -> Vec<SignalPoint> {
        values
            .iter()
            .enumerate()
            .map(|(index, value)| SignalPoint {
                start_time: index as f64 * 10.0,
                end_time: (index + 1) as f64 * 10.0,
                value: *value,
            })
            .collect()
    }

    #[test]
    fn automatic_selection_is_not_truncated_to_eight_or_filled_to_a_quota() {
        let many = points(&[0.1, 0.9, 0.1].repeat(20));
        let profile = ClipProfile {
            duration_seconds: 5.0,
            seconds_before_peak: 2.0,
            ..Default::default()
        };
        assert_eq!(profile.max_moments, None);
        let found = HeatmapDetector.detect(
            &many,
            TimeRange {
                start: 0.0,
                end: 600.0,
            },
            &profile,
        );
        assert_eq!(found.len(), 20);
        let flat = points(&[0.5; 60]);
        assert!(
            HeatmapDetector
                .detect(
                    &flat,
                    TimeRange {
                        start: 0.0,
                        end: 600.0
                    },
                    &profile
                )
                .is_empty()
        );
        let mut strict = profile.clone();
        strict.detection.standard_deviation_multiplier = 4.0;
        assert!(
            HeatmapDetector
                .detect(
                    &many,
                    TimeRange {
                        start: 0.0,
                        end: 600.0
                    },
                    &strict
                )
                .is_empty()
        );
    }

    #[test]
    fn threshold_uses_represented_duration_and_records_its_policy() {
        let points = vec![
            SignalPoint {
                start_time: 0.0,
                end_time: 9.0,
                value: 0.0,
            },
            SignalPoint {
                start_time: 9.0,
                end_time: 10.0,
                value: 1.0,
            },
        ];
        let report = detection_report(&points, &ClipProfile::default()).unwrap();
        assert!((report.mean - 0.1).abs() < 1e-12);
        assert!((report.standard_deviation - 0.3).abs() < 1e-12);
        assert!((report.threshold - 0.4).abs() < 1e-12);
        assert_eq!(report.method, "mean_stddev");
        assert_eq!(report.version, 1);
        assert_eq!(report.sample_count, 2);
    }

    #[test]
    fn low_contrast_and_invalid_statistics_never_create_clips() {
        let low = points(&[0.5, 0.505, 0.5, 0.506, 0.5]);
        let profile = ClipProfile::default();
        assert!(!detection_report(&low, &profile).unwrap().eligible);
        assert!(
            HeatmapDetector
                .detect(
                    &low,
                    TimeRange {
                        start: 0.0,
                        end: 50.0
                    },
                    &profile
                )
                .is_empty()
        );
        assert!(detection_report(&points(&[f64::NAN]), &profile).is_none());
    }
    #[test]
    fn detector_uses_the_shared_duration_and_candidate_limit() {
        let points: Vec<_> = [0.1, 0.9, 0.1, 0.1, 0.1, 1.0, 0.1, 0.1, 0.8, 0.1]
            .iter()
            .enumerate()
            .map(|(index, value)| SignalPoint {
                start_time: index as f64 * 20.0,
                end_time: (index + 1) as f64 * 20.0,
                value: *value,
            })
            .collect();
        let profile = ClipProfile {
            duration_seconds: 40.0,
            seconds_before_peak: 25.0,
            max_moments: Some(2),
            ..Default::default()
        };
        let clip_candidates = HeatmapDetector.detect(
            points.as_slice(),
            TimeRange {
                start: 0.0,
                end: 200.0,
            },
            &profile,
        );
        assert_eq!(clip_candidates.len(), 2);
        assert!(
            clip_candidates
                .iter()
                .all(|moment| (moment.end - moment.start - 40.0).abs() < 0.001)
        );
        assert_eq!(clip_candidates[0].peak, 110.0);
    }
}
pub struct ChatActivityDetector;
impl MomentDetector<crate::twitch_chat::Analysis> for ChatActivityDetector {
    fn detect(
        &self,
        input: &crate::twitch_chat::Analysis,
        bounds: TimeRange,
        profile: &ClipProfile,
    ) -> Vec<ClipCandidate> {
        let mut clip_candidates: Vec<ClipCandidate> = vec![];
        for highlight in &input.highlights {
            let peak = (highlight.end - 5.0)
                .max(bounds.start)
                .min((bounds.end - 0.001).max(bounds.start));
            let window = profile.window(peak, bounds);
            if window.end > window.start
                && clip_candidates
                    .iter()
                    .all(|other| window.end <= other.start || window.start >= other.end)
            {
                clip_candidates.push(ClipCandidate {
                    start: window.start,
                    end: window.end,
                    peak,
                    strength: f64::from(highlight.score) / 100.0,
                    signal: "chat_activity".into(),
                    reason: highlight.reason.clone(),
                    scoring: None,
                });
                if profile
                    .max_moments
                    .is_some_and(|limit| clip_candidates.len() >= limit)
                {
                    break;
                }
            }
        }
        clip_candidates
    }
}

/// Local maxima above the versioned threshold. Result count follows evidence;
/// plateau grouping and non-overlap remove duplicate cuts of one event.
fn detect_heatmap(
    points: &[SignalPoint],
    bounds: TimeRange,
    profile: &ClipProfile,
) -> Vec<ClipCandidate> {
    let Some(report) = detection_report(points, profile) else {
        return vec![];
    };
    if !report.eligible {
        return vec![];
    }
    let threshold = report.threshold;
    let mut peaks = vec![];
    let mut index = 0;
    while index < points.len() {
        let first = index;
        while index + 1 < points.len()
            && (points[index + 1].value - points[first].value).abs() < 1e-9
        {
            index += 1;
        }
        let point = &points[first];
        let left = if first > 0 {
            points[first - 1].value
        } else {
            -1.0
        };
        let right = points.get(index + 1).map_or(-1.0, |point| point.value);
        if point.value + 1e-12 >= threshold && point.value > left && point.value > right {
            let peak = (point.start_time + points[index].end_time) / 2.0;
            let window = profile.window(peak, bounds);
            peaks.push(ClipCandidate {
                start: window.start,
                end: window.end,
                peak,
                strength: point.value,
                signal: "youtube_heatmap".into(),
                reason: format!(
                    "Pico de repetição · intensidade {:.3} ≥ threshold {:.3} (média {:.3} + {:.2}σ) · política v{}",
                    point.value, threshold, report.mean, report.standard_deviation_multiplier, report.version
                ),
                scoring: None,
            });
        }
        index += 1;
    }
    peaks.sort_by(|a, b| {
        b.strength
            .total_cmp(&a.strength)
            .then(a.peak.total_cmp(&b.peak))
    });
    let mut clip_candidates: Vec<ClipCandidate> = vec![];
    for candidate in peaks {
        if clip_candidates
            .iter()
            .all(|picked| candidate.end <= picked.start || candidate.start >= picked.end)
        {
            clip_candidates.push(candidate);
            if profile
                .max_moments
                .is_some_and(|limit| clip_candidates.len() >= limit)
            {
                break;
            }
        }
    }
    clip_candidates
}
