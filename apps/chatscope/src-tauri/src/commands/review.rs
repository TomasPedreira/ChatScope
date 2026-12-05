use crate::{
    analysis_session::SharedAnalysisSession, clip_production::SharedClipProduction,
    media_worker_client::run_media_worker, production_paths::generate_job_id,
};
use serde_json::{Value, json};
use std::sync::{Arc, atomic::AtomicBool};
use tauri::Manager;
use tauri::State;

fn same_interval(expected: &Value, submitted: &Value) -> bool {
    ["start", "end"].iter().all(
        |key| match (expected[key].as_f64(), submitted[key].as_f64()) {
            (Some(a), Some(b)) => a.is_finite() && b.is_finite() && (a - b).abs() < 0.001,
            _ => false,
        },
    )
}

#[tauri::command]
pub(crate) async fn record_review(
    candidate: Value,
    decision: String,
    reason: Option<String>,
    category: Option<String>,
    production_index: Option<usize>,
    state: State<'_, SharedAnalysisSession>,
    production: State<'_, SharedClipProduction>,
) -> Result<Value, String> {
    let mut candidate = candidate;
    let (source, candidates, profile) = if let Some(index) = production_index {
        let job = production
            .lock()
            .map_err(|_| "Produção indisponível.")?
            .snapshot();
        let clip = job["clips"].get(index).ok_or("Clip inexistente.")?;
        if clip["status"] != "ready" || !same_interval(&clip["moment"], &candidate) {
            return Err("O clip revisto não corresponde à produção atual.".into());
        }
        // JSON crosses JavaScript (2) and Python/Rust (2.0); compare numeric bounds.
        // Persist trusted manifest evidence rather than a client-supplied score.
        candidate = clip["moment"].clone();
        let mut source = job["source"].clone();
        if !job["recordingStartedAt"].is_null() {
            source["recordingStartedAt"] = job["recordingStartedAt"].clone();
        }
        (
            source,
            serde_json::from_value::<Vec<crate::domain_models::ClipCandidate>>(
                if job["analysisCandidates"].is_array() {
                    job["analysisCandidates"].clone()
                } else {
                    json!(
                        job["clips"]
                            .as_array()
                            .unwrap()
                            .iter()
                            .map(|c| c["moment"].clone())
                            .collect::<Vec<_>>()
                    )
                },
            )
            .map_err(|e| e.to_string())?,
            serde_json::from_value(job["clipProfile"].clone()).map_err(|e| e.to_string())?,
        )
    } else {
        let session = state.lock().map_err(|_| "Sessão indisponível.")?;
        let mut source = serde_json::to_value(
            session
                .source
                .as_ref()
                .ok_or("Analisa primeiro uma origem.")?,
        )
        .map_err(|e| e.to_string())?;
        if let Some(origin) = session
            .video_analysis
            .as_ref()
            .and_then(|a| a.recording_started_at)
        {
            source["recordingStartedAt"] = json!(origin);
        } else if let Some(origin) = session.started_at_utc {
            source["recordingStartedAt"] = json!(origin);
        }
        let trusted_candidates = session.clip_candidates();
        let trusted = trusted_candidates.iter().find_map(|value| {
            let value = serde_json::to_value(value).ok()?;
            same_interval(&value, &candidate).then_some(value)
        });
        if let Some(value) = trusted {
            candidate = value;
        } else {
            // Manual annotations can report missed cuts, but cannot supply
            // fabricated signal evidence for automatic weight fitting.
            candidate["scoring"] = Value::Null;
        }
        (source, trusted_candidates, session.clip_profile.clone())
    };
    let root = {
        production
            .lock()
            .map_err(|_| "Produção indisponível.")?
            .output_root
            .clone()
    };
    let root = crate::production_paths::calibration_root(&root);
    run_media_worker(&json!({"action":"feedback","operation":"analysis","id":generate_job_id(),"root":root,"source":source,"candidates":candidates,"profile":profile}),Arc::new(AtomicBool::new(false)),30).await?;
    run_media_worker(&json!({"action":"feedback","operation":"record","id":generate_job_id(),"root":root,"source":source,"candidate":candidate,"decision":decision,"category":category.unwrap_or_else(||"unspecified".into()),"reason":reason.unwrap_or_default()}),Arc::new(AtomicBool::new(false)),30).await
}

#[tauri::command]
pub(crate) async fn review_gallery(
    operation: String,
    date: Option<String>,
    item_id: Option<String>,
    decision: Option<String>,
    category: Option<String>,
    reason: Option<String>,
    enabled: Option<bool>,
    corrected_range: Option<Value>,
    production: State<'_, SharedClipProduction>,
    app: tauri::AppHandle,
) -> Result<Value, String> {
    if !["list", "open", "record", "toggle", "rollback"].contains(&operation.as_str()) {
        return Err("Operação de revisão inválida.".into());
    }
    let root = production
        .lock()
        .map_err(|_| "Produção indisponível.")?
        .output_root
        .clone();
    let root = crate::production_paths::calibration_root(&root);
    let media_root = if std::env::args().any(|arg| arg == "--isolated-test") {
        root.clone()
    } else {
        root.parent().unwrap_or(&root).to_path_buf()
    };
    let request = json!({"action":"feedback","operation":format!("gallery_{operation}"),"id":generate_job_id(),
        "root":root,"mediaRoot":media_root,"date":date.unwrap_or_else(||chrono::Local::now().format("%Y-%m-%d").to_string()),
        "itemId":item_id,"decision":decision,"category":category.unwrap_or_else(||"unspecified".into()),"reason":reason.unwrap_or_default(),"enabled":enabled,"correctedRange":corrected_range});
    let result = crate::review_service::feedback_request(request).await?;
    if operation == "open" {
        if let Some(path) = result["path"].as_str() {
            app.asset_protocol_scope()
                .allow_file(path)
                .map_err(|e| e.to_string())?;
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn interval_identity_accepts_json_integer_float_roundtrips_but_rejects_different_cuts() {
        assert!(same_interval(
            &json!({"start":2.0,"end":7.0}),
            &json!({"start":2,"end":7})
        ));
        assert!(!same_interval(
            &json!({"start":2.0,"end":7.0}),
            &json!({"start":2.1,"end":7})
        ));
        assert!(!same_interval(
            &json!({"start":2.0,"end":7.0}),
            &json!({"end":7})
        ));
    }
}

#[tauri::command]
pub(crate) async fn get_review_metrics(
    production: State<'_, SharedClipProduction>,
) -> Result<Value, String> {
    let root = {
        production
            .lock()
            .map_err(|_| "Produção indisponível.")?
            .output_root
            .clone()
    };
    run_media_worker(
        &json!({"action":"feedback","operation":"metrics","id":generate_job_id(),"root":root}),
        Arc::new(AtomicBool::new(false)),
        30,
    )
    .await
}
