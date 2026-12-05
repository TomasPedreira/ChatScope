//! Heatmaps propose bounded regions; acquired audio/chat decide final candidates.
use crate::{
    clip_profiles::ClipProfile,
    domain_models::{AnalysisMediaWindow, MediaSource, VideoAnalysis},
    media_worker_client::run_media_worker,
    production_paths::generate_job_id,
};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
};

pub fn has_prospects(analysis: &VideoAnalysis) -> bool {
    analysis
        .clip_candidates
        .iter()
        .any(|c| c.scoring.as_ref().is_some_and(|s| s["stage"] == "prospect"))
}

/// (owned start/end, acquisition start/end). Ownership never overlaps; media
/// halos preserve preamble/payoff at processing boundaries, with <=600s per job.
pub fn refinement_windows(
    analysis: &VideoAnalysis,
    source: &MediaSource,
    profile: &ClipProfile,
) -> Vec<(f64, f64, f64, f64)> {
    let end = source.end.unwrap_or(source.start);
    let halo = (profile.boundaries.maximum_seconds
        + profile.boundaries.pre_roll_seconds
        + profile.boundaries.reaction_seconds)
        .min(200.0);
    let mut regions: Vec<_> = analysis
        .clip_candidates
        .iter()
        .filter(|c| c.scoring.as_ref().is_some_and(|s| s["stage"] == "prospect"))
        .map(|c| ((c.peak - halo).max(source.start), (c.peak + halo).min(end)))
        .collect();
    regions.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut merged: Vec<(f64, f64)> = vec![];
    for (s, e) in regions {
        if let Some(last) = merged.last_mut().filter(|last| s <= last.1) {
            last.1 = last.1.max(e);
        } else {
            merged.push((s, e));
        }
    }
    let mut result = vec![];
    for (s, e) in merged {
        if e - s <= 600.0 {
            result.push((s, e, s, e));
            continue;
        }
        let step = 600.0 - 2.0 * halo;
        let mut left = s;
        while left < e {
            let right = (left + step).min(e);
            result.push((
                left,
                right,
                (left - halo).max(source.start),
                (right + halo).min(end),
            ));
            left = right;
        }
    }
    result
}

fn merge_cues(mut cues: Vec<Value>) -> Vec<Value> {
    cues.sort_by(|a, b| {
        a["start"]
            .as_f64()
            .unwrap_or(0.0)
            .total_cmp(&b["start"].as_f64().unwrap_or(0.0))
            .then(
                b["quality"]
                    .as_f64()
                    .unwrap_or(0.5)
                    .total_cmp(&a["quality"].as_f64().unwrap_or(0.5)),
            )
            .then(b["semantic"].is_object().cmp(&a["semantic"].is_object()))
    });
    let mut result: Vec<Value> = vec![];
    for mut cue in cues {
        let (Some(mut start), Some(end)) = (cue["start"].as_f64(), cue["end"].as_f64()) else {
            continue;
        };
        if let Some(last) = result.last_mut() {
            let previous = last["end"].as_f64().unwrap_or(start);
            if cue["text"] == last["text"] && start <= previous + 0.1 {
                last["end"] = json!(previous.max(end));
                if cue["semantic"].is_object() {
                    last["semantic"] = cue["semantic"].clone();
                }
                continue;
            }
            start = start.max(previous);
            cue["start"] = json!(start);
        }
        if end > start {
            result.push(cue);
        }
    }
    result
}

pub async fn refine_prospects(
    source: &MediaSource,
    mut analysis: VideoAnalysis,
    profile: &ClipProfile,
    cancel: Arc<AtomicBool>,
    output_root: PathBuf,
) -> Result<VideoAnalysis, String> {
    if !has_prospects(&analysis) || source.kind.ends_with("_live") || source.kind == "live" {
        return Ok(analysis);
    }
    let windows = refinement_windows(&analysis, source, profile);
    let mut collected: BTreeMap<String, (f64, Vec<Value>)> = BTreeMap::new();
    let mut cues = analysis.evidence["transcript"]["segments"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    let mut reports = vec![];
    let mut failures = vec![];
    for (owned_start, owned_end, start, end) in &windows {
        if cancel.load(Ordering::Relaxed) {
            return Err("Refinamento cancelado; ficheiros anteriores preservados.".into());
        }
        let request = json!({"action":"analyze","id":generate_job_id(),"root":output_root,"url":source.url,
            "start":start,"end":end,"clipProfile":profile,"captureSeconds":120,"recordChat":false});
        let response = match run_media_worker(&request, cancel.clone(), 1800).await {
            Ok(value) => value,
            Err(error) => {
                let blocked = error.to_lowercase().contains("bot")
                    || error.to_lowercase().contains("sign in");
                failures.push(json!({"start":start,"end":end,"detail":error}));
                if blocked {
                    break;
                } else {
                    continue;
                }
            }
        };
        let part: VideoAnalysis =
            serde_json::from_value(response["analysis"].clone()).map_err(|e| e.to_string())?;
        if response["source"]["id"] != source.id || response["source"]["url"] != source.url {
            return Err("O refinamento devolveu outra origem.".into());
        }
        if let Some(path) = part.local_media.clone() {
            analysis.media_windows.push(AnalysisMediaWindow {
                path,
                start: response["source"]["start"].as_f64().unwrap_or(*start),
                end: response["source"]["end"].as_f64().unwrap_or(*end),
                origin: part.master_source_offset_seconds,
            });
        }
        for track in part.evidence["tracks"].as_array().into_iter().flatten() {
            let Some(name) = track["name"].as_str().filter(|name| *name != "heatmap") else {
                continue;
            };
            let quality = track["quality"].as_f64().unwrap_or(0.0);
            let entry = collected.entry(name.into()).or_insert((quality, vec![]));
            entry.0 = entry.0.min(quality);
            for point in track["points"].as_array().into_iter().flatten() {
                let left = point["start_time"]
                    .as_f64()
                    .unwrap_or(*owned_start)
                    .max(*owned_start);
                let right = point["end_time"]
                    .as_f64()
                    .unwrap_or(*owned_end)
                    .min(*owned_end);
                if right > left {
                    entry
                        .1
                        .push(json!({"start_time":left,"end_time":right,"value":point["value"]}));
                }
            }
        }
        cues.extend(
            part.evidence["transcript"]["segments"]
                .as_array()
                .into_iter()
                .flatten()
                .filter(|c| {
                    let mid = (c["start"].as_f64().unwrap_or(0.0)
                        + c["end"].as_f64().unwrap_or(0.0))
                        / 2.0;
                    mid >= *owned_start && mid < *owned_end
                })
                .cloned(),
        );
        reports.push(json!({"start":start,"end":end,"ownedStart":owned_start,"ownedEnd":owned_end,
            "audioEvents":part.evidence["audioEvents"],"semanticContext":part.evidence["semanticContext"],"transcriptQuality":part.evidence["transcript"]["qualityReport"]}));
    }
    if collected.values().all(|(_, points)| points.is_empty()) {
        analysis.evidence["refinement"] =
            json!({"status":"unavailable","windows":windows.len(),"failures":failures});
        return Ok(analysis);
    }
    let mut tracks: Vec<Value> = analysis.evidence["tracks"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|t| t["name"] == "heatmap")
        .cloned()
        .collect();
    for (name, (quality, mut points)) in collected {
        points.sort_by(|a, b| {
            a["start_time"]
                .as_f64()
                .unwrap_or(0.0)
                .total_cmp(&b["start_time"].as_f64().unwrap_or(0.0))
        });
        tracks.push(json!({"name":name,"quality":quality,"points":points}));
    }
    analysis.evidence["tracks"] = json!(tracks);
    let merged = merge_cues(cues);
    let duration: f64 = merged
        .iter()
        .map(|c| c["end"].as_f64().unwrap_or(0.0) - c["start"].as_f64().unwrap_or(0.0))
        .sum();
    let quality: f64 = merged
        .iter()
        .map(|c| {
            c["quality"].as_f64().unwrap_or(0.5)
                * (c["end"].as_f64().unwrap_or(0.0) - c["start"].as_f64().unwrap_or(0.0))
        })
        .sum::<f64>()
        / duration.max(0.001);
    analysis.evidence["semanticModel"] = json!(merged.iter().any(|c| c["semantic"].is_object()));
    analysis.evidence["transcript"]["quality"] = json!(quality);
    analysis.evidence["transcript"]["segments"] = json!(merged);
    analysis.evidence["refinement"] = json!({"status":if failures.is_empty(){"complete"}else{"partial"},"windowCount":windows.len(),"regions":reports,"failures":failures,"maximumAcquisitionSeconds":600});
    let analysis = crate::media_analysis::rank_cached_analysis(
        source,
        analysis,
        profile,
        cancel,
        output_root.clone(),
    )
    .await?;
    let mut cached = serde_json::to_value(&analysis).map_err(|e| e.to_string())?;
    cached["mediaWindows"] = json!(analysis.media_windows);
    cached["localMedia"] = json!(analysis.local_media);
    cached["mediaOrigin"] = json!(analysis.master_source_offset_seconds);
    let cache_id = format!("refined-{}", generate_job_id());
    crate::production_store::write_json_atomically(
        &output_root
            .join("cache")
            .join(cache_id)
            .join("analysis.json"),
        &json!({"source":source,"analysis":cached}),
    )?;
    Ok(analysis)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn overlapping_prospect_regions_have_bounded_media_and_nonoverlapping_ownership() {
        let source:MediaSource=serde_json::from_value(json!({"id":"a","kind":"youtube","url":"https://www.youtube.com/watch?v=YE7VzlLtp-4","title":"x","channel":"x","start":0,"end":2400,"duration":2400})).unwrap();
        let profile = ClipProfile::default();
        let analysis:VideoAnalysis=serde_json::from_value(json!({"clipProfile":profile,"availability":"available","extractorVersion":"fixture","moments":(0..20).map(|i|json!({"start":i*50,"end":i*50+30,"peak":i*50+15,"strength":0.9,"signal":"signal_fusion","reason":"prospect","scoring":{"stage":"prospect"}})).collect::<Vec<_>>()})).unwrap();
        let windows = refinement_windows(&analysis, &source, &profile);
        assert!(windows.len() > 1);
        assert!(windows.iter().all(|(s, e, a, b)| *a >= 0.0
            && *b <= 2400.0
            && b - a <= 600.00001
            && a <= s
            && b >= e));
        assert!(windows.windows(2).all(|pair| pair[0].1 <= pair[1].0));
    }
    #[test]
    fn duplicate_context_transcripts_keep_one_whole_cue_with_semantics() {
        let result = merge_cues(vec![
            json!({"start":10,"end":15,"text":"Hello","quality":0.8}),
            json!({"start":12,"end":17,"text":"Hello","quality":0.8,"semantic":{"topicShift":0.1}}),
        ]);
        assert_eq!(result.len(), 1);
        assert_eq!(result[0]["end"], 17.0);
        assert!(result[0]["semantic"].is_object());
    }
}
