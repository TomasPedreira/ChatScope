//! Shared trusted review orchestration for desktop and CLI.
use crate::media_worker_client::run_media_worker;
use serde_json::{Value, json};
use std::sync::{Arc, atomic::AtomicBool};
pub async fn feedback_request(mut request: Value) -> Result<Value, String> {
    let operation = request["operation"]
        .as_str()
        .unwrap_or("metrics")
        .to_string();
    let result = if operation == "gallery_open" || operation == "gallery_record" {
        request["operation"] = json!("gallery_prepare");
        let prepared = run_media_worker(&request, Arc::new(AtomicBool::new(false)), 60).await?;
        let mut item = prepared["item"].clone();
        item["audioSummary"] = prepared["evidence"]["audioSummary"].clone();
        item["textContributions"] = prepared["evidence"]["tracks"]
            .as_array()
            .and_then(|tracks| tracks.iter().find(|t| t["name"] == "transcript"))
            .map(|t| t["features"].clone())
            .unwrap_or(Value::Null);
        if let Ok(candidate) =
            serde_json::from_value::<crate::domain_models::ClipCandidate>(item["moment"].clone())
        {
            let bounds = crate::clip_profiles::TimeRange {
                start: prepared["source"]["start"].as_f64().unwrap_or(0.0),
                end: prepared["source"]["end"]
                    .as_f64()
                    .or(prepared["source"]["duration"].as_f64())
                    .unwrap_or(candidate.end),
            };
            match crate::signal_fusion::rescore_reviewed_interval(
                candidate,
                &prepared["evidence"],
                bounds,
                &crate::clip_profiles::ClipProfile::default(),
            ) {
                Ok(candidate) => item["moment"] = json!(candidate),
                Err(detail) => {
                    if item["moment"]["scoring"].is_object() {
                        item["moment"]["scoring"]["learningEligible"] = json!(false);
                    }
                    item["scoringUnavailable"] = json!(detail);
                }
            }
        }
        if operation == "gallery_record" {
            request["operation"] = json!("record");
            request["source"] = prepared["source"].clone();
            request["candidate"] = item["moment"].clone();
            request["candidates"] = prepared["candidates"].clone();
            request["profile"] = prepared["profile"].clone();
            run_media_worker(&request, Arc::new(AtomicBool::new(false)), 60).await?
        } else {
            item
        }
    } else {
        run_media_worker(&request, Arc::new(AtomicBool::new(false)), 60).await?
    };
    Ok(result)
}
