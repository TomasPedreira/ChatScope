//! One editor session per window. Python owns versioned drafts and fixed-text rendering.
use serde_json::{Value, json};
use std::{
    path::PathBuf,
    sync::{Arc, Mutex, atomic::AtomicBool},
};

pub type SharedSubtitleEditor = Arc<Mutex<SubtitleEditor>>;
#[derive(Default)]
pub struct SubtitleEditor {
    pub document: Option<Value>,
    pub busy: bool,
    pub cancellation: Arc<AtomicBool>,
}
impl SubtitleEditor {
    pub fn reserve(&mut self, document_id: Option<&str>) -> Result<(), String> {
        if self.busy {
            return Err("Aguarda ou cancela a operação de legendas em curso.".into());
        }
        if let Some(id) = document_id {
            if self.document.as_ref().and_then(|d| d["id"].as_str()) != Some(id) {
                return Err("O documento de legendas aberto mudou.".into());
            }
        }
        self.busy = true;
        self.cancellation = Arc::new(AtomicBool::new(false));
        Ok(())
    }
    pub fn remember(&mut self, mut document: Value) {
        if let Some(previous) = &self.document {
            if document["id"] == previous["id"] {
                for key in ["selectedPath", "selectedSha256"] {
                    if document[key].is_null() {
                        document[key] = previous[key].clone();
                    }
                }
            }
        }
        self.document = Some(document);
    }
}

pub fn search_roots(output_root: PathBuf) -> Vec<PathBuf> {
    let mut roots = vec![output_root];
    if let Some(media) = crate::production_paths::daily_output_root().parent() {
        roots.push(media.to_path_buf());
    }
    roots.sort();
    roots.dedup();
    roots
}

pub fn worker_request(root: PathBuf, operation: &str) -> Value {
    json!({"action":"subtitles","operation":operation,"id":crate::production_paths::generate_job_id(),"root":root})
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn saving_text_preserves_the_opened_video_binding() {
        let mut editor = SubtitleEditor::default();
        editor.remember(
            json!({"id":"one","revision":0,"selectedPath":"copy.mp4","selectedSha256":"hash"}),
        );
        editor.remember(json!({"id":"one","revision":1,"selectedPath":null,"selectedSha256":null}));
        assert_eq!(
            editor.document.as_ref().unwrap()["selectedPath"],
            "copy.mp4"
        );
        assert_eq!(editor.document.as_ref().unwrap()["revision"], 1);
    }
    #[test]
    fn a_different_or_busy_editor_cannot_receive_another_clips_changes() {
        let mut editor = SubtitleEditor::default();
        editor.remember(json!({"id":"one"}));
        assert!(editor.reserve(Some("two")).is_err());
        editor.reserve(Some("one")).unwrap();
        assert!(editor.reserve(None).is_err());
    }
}
