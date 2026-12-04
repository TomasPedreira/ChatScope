//! In-memory analysis state and the compatibility-preserving IPC snapshot.
use crate::{
    clip_profiles, domain_models,
    moment_detectors::{self, MomentDetector},
    twitch_chat,
};
use serde::Serialize;
use std::{
    sync::{Arc, Mutex, atomic::AtomicBool},
    time::Instant,
};
use twitch_chat::{ChatMessage, MediaSource};
#[derive(Default)]
pub(crate) struct AnalysisSession {
    pub(crate) clip_profile: clip_profiles::ClipProfile,
    pub(crate) provider: String,
    pub(crate) video_analysis: Option<domain_models::VideoAnalysis>,
    pub(crate) generation: u64,
    pub(crate) source: Option<MediaSource>,
    pub(crate) chat_messages: Vec<ChatMessage>,
    pub(crate) status: String,
    pub(crate) detail: String,
    pub(crate) position_seconds: f64,
    pub(crate) cancellation_requested: Arc<AtomicBool>,
    pub(crate) started: Option<Instant>,
    pub(crate) started_at_utc: Option<f64>,
    pub(crate) finished: Option<Instant>,
    pub(crate) chat_analysis: twitch_chat::Analysis,
    pub(crate) analyzed_message_count: usize,
}

impl AnalysisSession {
    pub(crate) fn clip_candidates(&self) -> Vec<domain_models::ClipCandidate> {
        if let Some(analysis) = &self.video_analysis {
            return analysis.clip_candidates.clone();
        }
        let Some(source) = &self.source else {
            return vec![];
        };
        let bounds = clip_profiles::TimeRange {
            start: source.start,
            end: source
                .end
                .or(source.duration)
                .unwrap_or(self.position_seconds)
                .max(source.start),
        };
        let analysis = if self.analyzed_message_count == self.chat_messages.len() {
            self.chat_analysis.clone()
        } else {
            twitch_chat::analyze_signals(&self.chat_messages)
        };
        if self.clip_profile.fusion.enabled && !self.chat_messages.is_empty() {
            let first = self.chat_messages.first().unwrap().offset.max(bounds.start);
            let last = self.chat_messages.last().unwrap().offset.min(bounds.end);
            let step = ((last - first) / 36000.0).ceil().max(1.0);
            let count = ((last - first) / step).ceil() as usize + 1;
            let mut buckets =
                vec![(0usize, 0usize, std::collections::HashSet::<String>::new()); count];
            for message in &self.chat_messages {
                if message.offset < first || message.offset > last {
                    continue;
                }
                let i = ((message.offset - first) / step) as usize;
                if let Some(bucket) = buckets.get_mut(i) {
                    bucket.0 += 1;
                    bucket.1 += usize::from(message.reaction);
                    bucket.2.insert(message.user.to_lowercase());
                }
            }
            let points: Vec<_> = buckets
                .iter()
                .enumerate()
                .filter_map(|(i, (total, reactions, users))| {
                    let start = first + i as f64 * step;
                    let end = (start + step).min(bounds.end);
                    if end <= start {
                        return None;
                    }
                    let value = if users.len() < 2 {
                        0.0
                    } else {
                        0.45 * ((*total as f64).ln_1p() / 21.0_f64.ln()).min(1.0)
                            + 0.35 * (*reactions as f64 / (*total).max(1) as f64)
                            + 0.2 * (users.len() as f64 / 5.0).min(1.0)
                    };
                    Some(serde_json::json!({"start_time":start,"end_time":end,"value":value}))
                })
                .collect();
            if let Ok(mut fused) = serde_json::from_value::<domain_models::VideoAnalysis>(
                serde_json::json!({"clipProfile":self.clip_profile,"availability":"available","heatmap":[],"points":[],"signal":"chat_activity","timeOrigin":"source","moments":[],"extractorVersion":"native-chat-v1","evidence":{"tracks":[{"name":"chat","quality":0.9,"points":points}],"transcript":{"segments":[]}}}),
            ) {
                if crate::signal_fusion::rank(&mut fused, bounds, &self.clip_profile).is_ok() {
                    return fused.clip_candidates;
                }
            }
        }
        moment_detectors::ChatActivityDetector.detect(&analysis, bounds, &self.clip_profile)
    }
}

pub(crate) type SharedAnalysisSession = Arc<Mutex<AnalysisSession>>;

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct SessionSnapshot {
    pub(crate) clip_profile: clip_profiles::ClipProfile,
    pub(crate) provider: String,
    #[serde(rename = "youtube")]
    pub(crate) legacy_youtube_analysis: Option<domain_models::VideoAnalysis>,
    #[serde(rename = "video")]
    pub(crate) video_analysis: Option<domain_models::VideoAnalysis>,
    #[serde(rename = "moments")]
    pub(crate) clip_candidates: Vec<domain_models::ClipCandidate>,
    pub(crate) can_export: bool,
    pub(crate) source: Option<MediaSource>,
    pub(crate) status: String,
    pub(crate) detail: String,
    pub(crate) total: usize,
    pub(crate) matched: usize,
    #[serde(rename = "position")]
    pub(crate) position_seconds: f64,
    pub(crate) elapsed: f64,
    #[serde(rename = "messages")]
    pub(crate) chat_messages: Vec<ChatMessage>,
    #[serde(rename = "analysis")]
    pub(crate) chat_analysis: twitch_chat::Analysis,
}
