//! MediaSource routing and data contracts shared by the platform-specific adapters.
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct MediaSource {
    pub url: String,
    pub kind: String,
    pub id: String,
    pub channel: String,
    pub title: String,
    pub duration: Option<f64>,
    pub start: f64,
    pub end: Option<f64>,
}

pub struct SourceInput {
    pub provider: &'static str,
    pub url: String,
}
impl SourceInput {
    pub fn provider(&self) -> &'static str {
        self.provider
    }
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SignalPoint {
    pub start_time: f64,
    pub end_time: f64,
    pub value: f64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ClipCandidate {
    pub start: f64,
    pub end: f64,
    pub peak: f64,
    /// Relative ranking signal, never a probability or an audience percentage.
    pub strength: f64,
    pub signal: String,
    pub reason: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub scoring: Option<serde_json::Value>,
}

/// Platform-neutral evidence plus the private local master needed for live cuts.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct VideoAnalysis {
    #[serde(default, skip_serializing)]
    pub media_windows: Vec<AnalysisMediaWindow>,
    pub clip_profile: crate::clip_profiles::ClipProfile,
    pub availability: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub detection_report: Option<crate::moment_detectors::DetectionReport>,
    #[serde(default)]
    pub heatmap: Vec<SignalPoint>,
    #[serde(default)]
    pub points: Vec<SignalPoint>,
    #[serde(default)]
    pub signal: String,
    #[serde(default)]
    pub evidence: serde_json::Value,
    #[serde(default)]
    pub time_origin: String,
    #[serde(rename = "moments")]
    pub clip_candidates: Vec<ClipCandidate>,
    pub extractor_version: String,
    #[serde(default, skip_serializing)]
    pub local_media: Option<String>,
    #[serde(default, skip_serializing)]
    #[serde(rename = "mediaOrigin")]
    pub master_source_offset_seconds: f64,
    #[serde(default, skip_serializing)]
    pub local_chat: Option<String>,
    #[serde(default, skip_serializing)]
    pub recording_started_at: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub chat_status: Option<serde_json::Value>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AnalysisMediaWindow {
    pub path: String,
    pub start: f64,
    pub end: f64,
    pub origin: f64,
}
