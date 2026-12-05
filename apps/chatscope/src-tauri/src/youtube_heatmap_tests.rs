//! Public replay signals are optional. Missing data is not a network/extractor failure.
#[cfg(test)]
use crate::domain_models::MediaSource;
#[cfg(test)]
use crate::{
    clip_profiles::{ClipProfile, TimeRange},
    moment_detectors::{HeatmapDetector, MomentDetector},
};
#[cfg(test)]
use serde::Deserialize;

#[cfg(test)]
pub use crate::domain_models::SignalPoint as HeatPoint;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
#[cfg(test)]
pub struct VideoInfo {
    id: String,
    title: String,
    channel: String,
    duration: f64,
    #[serde(default)]
    heatmap: Option<Vec<HeatPoint>>,
    extractor_version: String,
}

use crate::domain_models::VideoAnalysis as Analysis;

#[cfg(test)]
pub fn analyze(
    info: VideoInfo,
    start: Option<f64>,
    end: Option<f64>,
) -> Result<(MediaSource, Analysis), String> {
    analyze_with_profile(info, start, end, &ClipProfile::default())
}

#[cfg(test)]
pub fn analyze_with_profile(
    info: VideoInfo,
    start: Option<f64>,
    end: Option<f64>,
    profile: &ClipProfile,
) -> Result<(MediaSource, Analysis), String> {
    profile.validate()?;
    if !info.duration.is_finite()
        || info.duration <= 0.0
        || info.id.len() != 11
        || !info
            .id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err("O YouTube devolveu metadados de vídeo inválidos.".into());
    }
    let start = start.unwrap_or(0.0);
    let end = end.unwrap_or(info.duration);
    if !start.is_finite() || !end.is_finite() || start < 0.0 || start >= end || end > info.duration
    {
        return Err("O intervalo tem de ficar dentro da duração do vídeo.".into());
    }
    let source = MediaSource {
        url: format!("https://www.youtube.com/watch?v={}", info.id),
        kind: "youtube".into(),
        id: info.id,
        title: info.title,
        channel: info.channel,
        duration: Some(info.duration),
        start,
        end: Some(end),
    };
    let mut heatmap = info.heatmap.unwrap_or_default();
    if heatmap.len() > 10_000
        || heatmap.iter().any(|point| {
            !point.start_time.is_finite()
                || !point.end_time.is_finite()
                || !point.value.is_finite()
                || point.start_time < 0.0
                || point.start_time >= point.end_time
                || point.end_time > info.duration + 1.0
                || !(0.0..=1.0).contains(&point.value)
        })
    {
        return Err("O YouTube devolveu um heatmap num formato inválido.".into());
    }
    heatmap.sort_by(|a, b| a.start_time.total_cmp(&b.start_time));
    if heatmap
        .windows(2)
        .any(|pair| pair[0].end_time > pair[1].start_time + 0.001)
    {
        return Err("O heatmap contém intervalos sobrepostos.".into());
    }
    let available = !heatmap.is_empty();
    heatmap.retain(|point| point.end_time > start && point.start_time < end);
    for point in &mut heatmap {
        point.start_time = point.start_time.max(start);
        point.end_time = point.end_time.min(end);
    }
    let clip_candidates =
        HeatmapDetector.detect(heatmap.as_slice(), TimeRange { start, end }, profile);
    Ok((
        source,
        Analysis {
            media_windows: vec![],
            points: heatmap.clone(),
            signal: "youtube_heatmap".into(),
            evidence: serde_json::json!({}),
            time_origin: "source".into(),
            local_media: None,
            local_chat: None,
            recording_started_at: None,
            chat_status: None,
            master_source_offset_seconds: 0.0,
            clip_profile: profile.clone(),
            availability: if available {
                "available"
            } else {
                "unavailable"
            }
            .into(),
            detection_report: crate::moment_detectors::detection_report(&heatmap, profile),
            heatmap,
            clip_candidates,
            extractor_version: info.extractor_version,
        },
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn info(values: &[f64]) -> VideoInfo {
        VideoInfo {
            id: "YE7VzlLtp-4".into(),
            title: "=unsafe title".into(),
            channel: "Blender".into(),
            duration: 100.0,
            extractor_version: "test".into(),
            heatmap: Some(
                values
                    .iter()
                    .enumerate()
                    .map(|(i, value)| HeatPoint {
                        start_time: i as f64 * 10.0,
                        end_time: (i + 1) as f64 * 10.0,
                        value: *value,
                    })
                    .collect(),
            ),
        }
    }
    #[test]
    fn missing_and_flat_heatmaps_do_not_invent_moments() {
        let mut video = info(&[]);
        video.heatmap = None;
        let (_, analysis) = analyze(video, None, None).unwrap();
        assert_eq!(analysis.availability, "unavailable");
        assert!(analysis.clip_candidates.is_empty());
        let (_, analysis) = analyze(info(&[0.5; 10]), None, None).unwrap();
        assert_eq!(analysis.availability, "available");
        assert!(analysis.clip_candidates.is_empty());
    }
    #[test]
    fn plateau_is_one_peak_and_candidates_are_ranked_non_overlapping_and_bounded() {
        let (_, analysis) = analyze(
            info(&[0.1, 0.1, 0.9, 0.9, 0.1, 0.1, 0.2, 1.0, 0.1, 0.1]),
            None,
            None,
        )
        .unwrap();
        assert_eq!(analysis.clip_candidates.len(), 2);
        assert_eq!(analysis.clip_candidates[0].peak, 75.0);
        assert_eq!(analysis.clip_candidates[1].peak, 30.0);
        for point in &analysis.clip_candidates {
            assert!(point.start >= 0.0 && point.end <= 100.0);
        }
    }
    #[test]
    fn range_clips_heatmap_and_context_and_rejects_invalid_data() {
        let (_, analysis) =
            analyze(info(&[0.1, 0.1, 0.9, 0.1, 0.1]), Some(20.0), Some(45.0)).unwrap();
        assert_eq!(analysis.heatmap[0].start_time, 20.0);
        assert!(
            analysis
                .clip_candidates
                .iter()
                .all(|point| point.start >= 20.0 && point.end <= 45.0)
        );
        assert!(analyze(info(&[f64::NAN]), None, None).is_err());
        assert!(analyze(info(&[1.1]), None, None).is_err());
        assert!(analyze(info(&[0.1]), Some(80.0), Some(110.0)).is_err());
    }
    #[test]
    fn exported_csv_keeps_timestamps_and_neutralizes_titles() {
        let (source, analysis) = analyze(info(&[0.1, 0.1, 0.9, 0.1]), None, None).unwrap();
        let csv =
            crate::session_exports::export_clip_candidates_csv(&source, &analysis.clip_candidates);
        assert!(csv.contains("'=unsafe title"));
        assert!(csv.contains("youtube_heatmap"));
        assert!(csv.contains("&t=5s"));
    }
    #[test]
    fn real_recorded_heatmap_produces_review_candidates() {
        let video: VideoInfo =
            serde_json::from_str(include_str!("../../tests/fixtures/youtube.json")).unwrap();
        let (source, analysis) = analyze(video, None, None).unwrap();
        assert_eq!(source.duration, Some(597.0));
        assert_eq!(analysis.heatmap.len(), 100);
        assert!(!analysis.clip_candidates.is_empty());
        assert!(
            analysis
                .clip_candidates
                .windows(2)
                .all(|pair| pair[0].strength >= pair[1].strength)
        );
        for (index, moment) in analysis.clip_candidates.iter().enumerate() {
            assert!(
                moment.start >= 0.0
                    && moment.start <= moment.peak
                    && moment.peak < moment.end
                    && moment.end <= 597.0
            );
            assert!(
                analysis.clip_candidates[index + 1..]
                    .iter()
                    .all(|other| moment.end <= other.start || moment.start >= other.end)
            );
        }
    }
}
