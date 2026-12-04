//! Editorial preferences are independent of the media provider and detector.
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase", deny_unknown_fields)]
pub struct ClipProfile {
    #[serde(rename = "duration")]
    pub duration_seconds: f64,
    #[serde(rename = "beforePeak")]
    pub seconds_before_peak: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_moments: Option<usize>,
    pub detection: MomentDetectionProfile,
    pub fusion: crate::signal_fusion::FusionProfile,
    pub boundaries: crate::signal_fusion::BoundaryProfile,
}

impl Default for ClipProfile {
    fn default() -> Self {
        Self {
            duration_seconds: 30.0,
            seconds_before_peak: 20.0,
            max_moments: None,
            detection: MomentDetectionProfile::default(),
            fusion: crate::signal_fusion::FusionProfile::default(),
            boundaries: crate::signal_fusion::BoundaryProfile::default(),
        }
    }
}

/// A versioned quality rule, independent of clip length or a desired result count.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase", deny_unknown_fields)]
pub struct MomentDetectionProfile {
    pub method: String,
    pub version: u8,
    pub standard_deviation_multiplier: f64,
    pub minimum_contrast: f64,
}

impl Default for MomentDetectionProfile {
    fn default() -> Self {
        Self {
            method: "mean_stddev".into(),
            version: 1,
            standard_deviation_multiplier: 1.0,
            minimum_contrast: 0.02,
        }
    }
}

impl MomentDetectionProfile {
    pub fn validate(&self) -> Result<(), String> {
        if self.method != "mean_stddev" || self.version != 1 {
            return Err("Política de threshold não suportada.".into());
        }
        if !self.standard_deviation_multiplier.is_finite()
            || !(0.0..=4.0).contains(&self.standard_deviation_multiplier)
            || !self.minimum_contrast.is_finite()
            || !(0.0..=1.0).contains(&self.minimum_contrast)
        {
            return Err("Define o rigor do threshold entre 0 e 4 e contraste entre 0 e 1.".into());
        }
        Ok(())
    }
}

#[derive(Clone, Copy)]
pub struct TimeRange {
    pub start: f64,
    pub end: f64,
}

impl ClipProfile {
    pub fn validate(&self) -> Result<(), String> {
        if !self.duration_seconds.is_finite() || !(5.0..=180.0).contains(&self.duration_seconds) {
            return Err("A duração pretendida deve estar entre 5 e 180 segundos.".into());
        }
        if !self.seconds_before_peak.is_finite()
            || self.seconds_before_peak < 0.0
            || self.seconds_before_peak > self.duration_seconds
        {
            return Err(
                "O contexto antes do pico deve ficar entre zero e a duração do clip.".into(),
            );
        }
        if self
            .max_moments
            .is_some_and(|limit| !(1..=1000).contains(&limit))
        {
            return Err("O limite explícito deve ficar entre 1 e 1000 candidatos.".into());
        }
        self.detection.validate()?;
        crate::signal_fusion::validate_profiles(&self.fusion, &self.boundaries)?;
        Ok(())
    }

    /// Shift at the edges instead of silently shortening a requested clip.
    /// A source/interval shorter than the target can only supply its own duration_seconds.
    pub fn window(&self, peak: f64, bounds: TimeRange) -> TimeRange {
        let length = self
            .duration_seconds
            .min((bounds.end - bounds.start).max(0.0));
        let start = (peak - self.seconds_before_peak)
            .clamp(bounds.start, (bounds.end - length).max(bounds.start));
        TimeRange {
            start,
            end: start + length,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn requested_duration_and_context_are_respected_including_edges() {
        let profile = ClipProfile {
            duration_seconds: 60.0,
            seconds_before_peak: 40.0,
            max_moments: Some(3),
            ..Default::default()
        };
        profile.validate().unwrap();
        let bounds = TimeRange {
            start: 100.0,
            end: 300.0,
        };
        let middle = profile.window(180.0, bounds);
        assert_eq!((middle.start, middle.end), (140.0, 200.0));
        let first = profile.window(101.0, bounds);
        let last = profile.window(299.0, bounds);
        assert_eq!((first.start, first.end), (100.0, 160.0));
        assert_eq!((last.start, last.end), (240.0, 300.0));
        let short = profile.window(
            110.0,
            TimeRange {
                start: 100.0,
                end: 119.0,
            },
        );
        assert_eq!((short.start, short.end), (100.0, 119.0));
    }
    #[test]
    fn invalid_profiles_are_rejected_before_starting_a_session() {
        for profile in [
            ClipProfile {
                duration_seconds: f64::NAN,
                ..Default::default()
            },
            ClipProfile {
                duration_seconds: 4.0,
                ..Default::default()
            },
            ClipProfile {
                seconds_before_peak: 31.0,
                ..Default::default()
            },
            ClipProfile {
                max_moments: Some(0),
                ..Default::default()
            },
            ClipProfile {
                max_moments: Some(1001),
                ..Default::default()
            },
        ] {
            assert!(profile.validate().is_err());
        }
    }

    #[test]
    fn saved_clip_profile_keeps_legacy_json_keys() {
        let saved = serde_json::json!({"duration":45.0,"beforePeak":15.0,"maxMoments":3});
        let profile: ClipProfile = serde_json::from_value(saved.clone()).unwrap();
        assert_eq!(profile.duration_seconds, 45.0);
        assert_eq!(profile.seconds_before_peak, 15.0);
        assert_eq!(profile.max_moments, Some(3));
        let updated = serde_json::to_value(profile).unwrap();
        for key in ["duration", "beforePeak", "maxMoments"] {
            assert_eq!(updated[key], saved[key]);
        }
        assert_eq!(updated["detection"]["method"], "mean_stddev");
    }

    #[test]
    fn saved_render_profile_keeps_legacy_json_keys() {
        let defaults = RenderProfile::default();
        assert!(defaults.include_captions);
        assert_eq!(defaults.caption_profile.style, "word_highlight");
        let saved = serde_json::json!({"aspect":"1:1","fit":"crop","captions":true});
        let profile: RenderProfile = serde_json::from_value(saved.clone()).unwrap();
        assert_eq!(profile.aspect_ratio, "1:1");
        assert_eq!(profile.framing_mode, "crop");
        assert!(profile.include_captions);
        assert_eq!(profile.caption_profile.target_language, "en");
        assert_eq!(serde_json::to_value(profile).unwrap(), saved);
    }

    #[test]
    fn foreign_caption_profile_round_trips_without_confusing_input_and_output() {
        let saved = serde_json::json!({"captions":true,"captionProfile":{"sourceLanguage":"pt","targetLanguage":"en","model":"small"}});
        let profile: RenderProfile = serde_json::from_value(saved).unwrap();
        profile.validate().unwrap();
        let encoded = serde_json::to_value(profile).unwrap();
        assert_eq!(encoded["captionProfile"]["sourceLanguage"], "pt");
        assert_eq!(encoded["captionProfile"]["targetLanguage"], "en");
    }

    #[test]
    fn caption_profile_rejects_unsupported_translation_targets_and_models() {
        for invalid in [
            serde_json::json!({"targetLanguage":"de"}),
            serde_json::json!({"model":"turbo"}),
            serde_json::json!({"model":"small.en"}),
            serde_json::json!({"sourceLanguage":"English"}),
        ] {
            let profile: CaptionProfile = serde_json::from_value(invalid).unwrap();
            assert!(profile.validate().is_err());
        }
    }

    #[test]
    fn portuguese_output_is_preserved_in_the_language_profile() {
        let saved =
            serde_json::json!({"sourceLanguage":"pt","targetLanguage":"pt","model":"small"});
        let profile: CaptionProfile = serde_json::from_value(saved.clone()).unwrap();
        profile.validate().unwrap();
        assert_eq!(serde_json::to_value(profile).unwrap(), saved);
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields, rename_all = "camelCase")]
pub struct RenderProfile {
    #[serde(rename = "aspect")]
    pub aspect_ratio: String,
    #[serde(rename = "fit")]
    pub framing_mode: String,
    #[serde(rename = "captions")]
    pub include_captions: bool,
    #[serde(default, skip_serializing_if = "CaptionProfile::is_default")]
    pub caption_profile: CaptionProfile,
    #[serde(default, skip_serializing_if = "ChatProfile::is_default")]
    pub chat_profile: ChatProfile,
}
impl Default for RenderProfile {
    fn default() -> Self {
        Self {
            aspect_ratio: "9:16".into(),
            framing_mode: "pad".into(),
            include_captions: true,
            caption_profile: CaptionProfile::default(),
            chat_profile: ChatProfile::default(),
        }
    }
}
impl RenderProfile {
    pub fn validate(&self) -> Result<(), String> {
        self.caption_profile.validate()?;
        self.chat_profile.validate()?;
        if !["9:16", "16:9", "1:1"].contains(&self.aspect_ratio.as_str())
            || !["pad", "crop"].contains(&self.framing_mode.as_str())
        {
            return Err("Formato ou enquadramento inválido.".into());
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields, rename_all = "camelCase")]
pub struct ChatProfile {
    pub enabled: bool,
    #[serde(
        default = "default_chat_layout",
        skip_serializing_if = "is_default_chat_layout"
    )]
    pub layout: String,
    #[serde(
        default = "default_chat_appearance",
        skip_serializing_if = "is_default_chat_appearance"
    )]
    pub appearance: String,
    pub position: String,
    pub width_percent: u32,
    pub max_messages: usize,
    pub message_seconds: f64,
    pub offset_seconds: f64,
    pub required: bool,
    pub archive_path: Option<String>,
}

impl Default for ChatProfile {
    fn default() -> Self {
        Self {
            enabled: false,
            layout: default_chat_layout(),
            appearance: default_chat_appearance(),
            position: "right".into(),
            width_percent: 30,
            max_messages: 6,
            message_seconds: 8.0,
            offset_seconds: 0.0,
            required: false,
            archive_path: None,
        }
    }
}

impl ChatProfile {
    fn is_default(&self) -> bool {
        self == &Self::default()
    }

    pub fn validate(&self) -> Result<(), String> {
        if !["stacked", "side_by_side"].contains(&self.layout.as_str())
            || self.appearance != "native"
            || !["left", "right"].contains(&self.position.as_str())
            || !(20..=60).contains(&self.width_percent)
            || !(1..=10).contains(&self.max_messages)
            || !self.message_seconds.is_finite()
            || !(1.0..=30.0).contains(&self.message_seconds)
            || !self.offset_seconds.is_finite()
            || !(-120.0..=120.0).contains(&self.offset_seconds)
            || self
                .archive_path
                .as_ref()
                .is_some_and(|path| path.trim().is_empty())
        {
            return Err("Perfil de chat inválido.".into());
        }
        Ok(())
    }
}

fn default_chat_layout() -> String {
    "stacked".into()
}
fn default_chat_appearance() -> String {
    "native".into()
}
fn is_default_chat_appearance(value: &str) -> bool {
    value == "native"
}
fn is_default_chat_layout(layout: &str) -> bool {
    layout == "stacked"
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields, rename_all = "camelCase")]
pub struct CaptionProfile {
    pub source_language: String,
    pub target_language: String,
    pub model: String,
    #[serde(
        default = "default_caption_style",
        skip_serializing_if = "is_default_caption_style"
    )]
    pub style: String,
}
fn default_caption_style() -> String {
    "word_highlight".into()
}
fn is_default_caption_style(style: &str) -> bool {
    style == "word_highlight"
}
impl Default for CaptionProfile {
    fn default() -> Self {
        Self {
            source_language: "auto".into(),
            target_language: "en".into(),
            model: "small".into(),
            style: default_caption_style(),
        }
    }
}
impl CaptionProfile {
    fn is_default(&self) -> bool {
        self == &Self::default()
    }
    pub fn validate(&self) -> Result<(), String> {
        if !["word_highlight", "plain"].contains(&self.style.as_str()) {
            return Err("Escolhe o estilo palavra amarela ou simples.".into());
        }
        if self.source_language != "auto"
            && (!(2..=3).contains(&self.source_language.len())
                || !self.source_language.bytes().all(|b| b.is_ascii_lowercase()))
        {
            return Err("Indica auto ou um código de língua de origem.".into());
        }
        if !["en", "pt"].contains(&self.target_language.as_str()) {
            return Err("Escolhe inglês (en) ou português (pt) para as legendas.".into());
        }
        if !["tiny", "base", "small", "medium", "large-v3"].contains(&self.model.as_str()) {
            return Err("Escolhe um modelo Whisper multilingue com tradução.".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod chat_profile_tests {
    use super::*;

    #[test]
    fn chat_profile_round_trips_without_changing_old_render_requests() {
        let value = serde_json::json!({"aspect":"9:16","chatProfile":{
            "enabled":true,"position":"left","widthPercent":40,
            "maxMessages":4,"messageSeconds":6.0,"offsetSeconds":-2.5,
            "required":true,"archivePath":null
        }});
        let profile: RenderProfile = serde_json::from_value(value.clone()).unwrap();
        profile.validate().unwrap();
        assert_eq!(profile.chat_profile.offset_seconds, -2.5);
        assert_eq!(profile.chat_profile.layout, "stacked");
        let enabled: ChatProfile =
            serde_json::from_value(serde_json::json!({"enabled":true})).unwrap();
        assert!(!enabled.required);
        assert_eq!(
            serde_json::to_value(profile).unwrap()["chatProfile"],
            value["chatProfile"]
        );
        let old: RenderProfile = serde_json::from_value(serde_json::json!({})).unwrap();
        assert!(
            serde_json::to_value(old)
                .unwrap()
                .get("chatProfile")
                .is_none()
        );
    }

    #[test]
    fn chat_profile_rejects_bad_layout_and_sync_values() {
        for value in [
            serde_json::json!({"widthPercent":90}),
            serde_json::json!({"maxMessages":0}),
            serde_json::json!({"offsetSeconds":121}),
            serde_json::json!({"messageSeconds":0}),
            serde_json::json!({"position":"arbitrary"}),
            serde_json::json!({"layout":"invalid"}),
            serde_json::json!({"appearance":"reconstructed"}),
            serde_json::json!({"archivePath":" "}),
        ] {
            let profile: ChatProfile = serde_json::from_value(value).unwrap();
            assert!(profile.validate().is_err());
        }
    }
}
