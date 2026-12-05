use crate::{
    clip_production::SharedClipProduction,
    media_worker_client::run_media_worker,
    subtitle_editor::{self, SharedSubtitleEditor},
};
use serde_json::{Value, json};
use std::sync::atomic::Ordering;
use tauri::{Manager, State};

fn root(production: &SharedClipProduction) -> Result<std::path::PathBuf, String> {
    Ok(production
        .lock()
        .map_err(|_| "Produção indisponível.")?
        .output_root
        .clone())
}

#[tauri::command]
pub(crate) async fn open_clip_subtitles(
    index: Option<usize>,
    job_id: Option<String>,
    path: Option<String>,
    editor: State<'_, SharedSubtitleEditor>,
    production: State<'_, SharedClipProduction>,
    app: tauri::AppHandle,
) -> Result<Value, String> {
    let output_root = root(production.inner())?;
    let mut request = subtitle_editor::worker_request(output_root.clone(), "load");
    if let Some(index) = index {
        let job = production
            .lock()
            .map_err(|_| "Produção indisponível.")?
            .snapshot();
        if job_id.as_deref() != job["id"].as_str() {
            return Err("A produção mudou. Volta a selecionar o clip.".into());
        }
        let clip = job["clips"].get(index).ok_or("Clip inexistente.")?;
        if clip["status"] != "ready" {
            return Err("O clip ainda não está pronto.".into());
        }
        request["clipPath"] = clip["path"].clone();
        if let Some(folder) = job["folder"].as_str() {
            request["manifestPath"] = json!(std::path::Path::new(folder).join("job.json"));
        }
    } else {
        let selected = if let Some(path) = path {
            std::path::PathBuf::from(path)
        } else {
            let Some(selected) = rfd::AsyncFileDialog::new()
                .set_title("Abrir clip produzido para editar legendas")
                .add_filter("Clip MP4", &["mp4"])
                .pick_file()
                .await
            else {
                return Ok(Value::Null);
            };
            selected.path().to_path_buf()
        };
        request["clipPath"] = json!(selected);
    }
    request["searchRoots"] = json!(subtitle_editor::search_roots(output_root));
    let cancel = {
        let mut state = editor.lock().map_err(|_| "Editor indisponível.")?;
        state.reserve(None)?;
        state.cancellation.clone()
    };
    let result = run_media_worker(&request, cancel, 120).await;
    let mut state = editor.lock().map_err(|_| "Editor indisponível.")?;
    state.busy = false;
    let document = result?;
    if let Some(path) = document["selectedPath"].as_str() {
        app.asset_protocol_scope()
            .allow_file(path)
            .map_err(|e| e.to_string())?;
    }
    for version in document["versions"].as_array().into_iter().flatten() {
        if version["status"] == "ready" {
            if let Some(path) = version["path"].as_str() {
                app.asset_protocol_scope()
                    .allow_file(path)
                    .map_err(|e| e.to_string())?;
            }
        }
    }
    state.remember(document.clone());
    Ok(document)
}

#[tauri::command]
pub(crate) async fn save_clip_subtitles(
    document_id: String,
    revision: u64,
    segments: Value,
    editor: State<'_, SharedSubtitleEditor>,
    production: State<'_, SharedClipProduction>,
) -> Result<Value, String> {
    let mut request = subtitle_editor::worker_request(root(production.inner())?, "save");
    request["documentId"] = json!(document_id);
    request["revision"] = json!(revision);
    request["segments"] = segments;
    let cancel = {
        let mut state = editor.lock().map_err(|_| "Editor indisponível.")?;
        state.reserve(Some(&document_id))?;
        state.cancellation.clone()
    };
    let result = run_media_worker(&request, cancel, 30).await;
    let mut state = editor.lock().map_err(|_| "Editor indisponível.")?;
    state.busy = false;
    let document = result?;
    state.remember(document);
    Ok(state.document.clone().unwrap())
}

#[tauri::command]
pub(crate) async fn render_clip_subtitles(
    document_id: String,
    revision: u64,
    editor: State<'_, SharedSubtitleEditor>,
    production: State<'_, SharedClipProduction>,
    app: tauri::AppHandle,
) -> Result<Value, String> {
    let mut request = subtitle_editor::worker_request(root(production.inner())?, "render");
    let cancel = {
        let mut state = editor.lock().map_err(|_| "Editor indisponível.")?;
        state.reserve(Some(&document_id))?;
        let document = state.document.as_ref().unwrap();
        request["selectedPath"] = document["selectedPath"].clone();
        request["selectedSha256"] = document["selectedSha256"].clone();
        state.cancellation.clone()
    };
    request["documentId"] = json!(document_id);
    request["revision"] = json!(revision);
    let result = run_media_worker(&request, cancel, 3600).await;
    let mut state = editor.lock().map_err(|_| "Editor indisponível.")?;
    state.busy = false;
    let result = result?;
    if let Some(path) = result["version"]["path"].as_str() {
        app.asset_protocol_scope()
            .allow_file(path)
            .map_err(|e| e.to_string())?;
    }
    state.remember(result["document"].clone());
    Ok(result)
}

#[tauri::command]
pub(crate) fn cancel_subtitle_render(
    editor: State<'_, SharedSubtitleEditor>,
) -> Result<(), String> {
    editor
        .lock()
        .map_err(|_| "Editor indisponível.")?
        .cancellation
        .store(true, Ordering::Relaxed);
    Ok(())
}

#[tauri::command]
pub(crate) async fn export_clip_subtitles(
    document_id: String,
    revision: u64,
    editor: State<'_, SharedSubtitleEditor>,
    production: State<'_, SharedClipProduction>,
) -> Result<Value, String> {
    let mut request = subtitle_editor::worker_request(root(production.inner())?, "export");
    {
        let state = editor.lock().map_err(|_| "Editor indisponível.")?;
        if state.busy
            || state.document.as_ref().and_then(|d| d["id"].as_str()) != Some(document_id.as_str())
        {
            return Err("Abre primeiro o documento de legendas.".into());
        }
    }
    request["documentId"] = json!(document_id);
    request["revision"] = json!(revision);
    let result = run_media_worker(
        &request,
        std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false)),
        30,
    )
    .await?;
    let Some(selected) = rfd::AsyncFileDialog::new()
        .set_title("Exportar legendas corrigidas")
        .set_file_name("legendas-corrigidas.srt")
        .add_filter("Legendas SRT", &["srt"])
        .save_file()
        .await
    else {
        return Ok(Value::Null);
    };
    let path = selected.path().to_path_buf();
    if path
        .extension()
        .and_then(|s| s.to_str())
        .is_none_or(|s| !s.eq_ignore_ascii_case("srt"))
    {
        return Err("Guarda as legendas num ficheiro .srt.".into());
    }
    let temporary = path.with_extension(format!(
        "{}.tmp",
        crate::production_paths::generate_job_id()
    ));
    std::fs::write(
        &temporary,
        result["srt"].as_str().ok_or("Legendas indisponíveis.")?,
    )
    .map_err(|e| e.to_string())?;
    std::fs::rename(&temporary, &path).map_err(|e| e.to_string())?;
    Ok(json!({"path":path,"revision":revision}))
}
