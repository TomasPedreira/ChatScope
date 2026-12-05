# Correct saved subtitles

Use **Editar legendas** beside a produced clip, or **Abrir clip para editar legendas** to open an earlier ChatScope MP4. Renamed and OneDrive copies are matched to production metadata by SHA-256. The original workspace and transcript must still exist. A raw MP4 without its ChatScope project cannot have burned-in subtitles removed reliably.

The editor plays the opened clip and lists its timed text. Click a time to seek. Correct the text, then **Guardar rascunho**. Drafts persist across restarts. Cue times and language remain unchanged. **Gerar MP4 corrigido** aligns the corrected words to the original audio and creates a separate MP4 beside the opened clip, retaining the framing, original chat recording when present, and caption style. It does not transcribe or translate the corrected text again. The original clip and original transcript remain available.

**Exportar SRT** exports the current saved text. **Repor transcrição inicial** restores the initial text in the editor; saving creates another revision. Unsaved changes require confirmation before closing. A newer draft from another window causes a revision conflict rather than silently overwriting edits. Interrupted renders preserve the draft and can be retried. Repeated rendering of an already ready revision in the same folder reuses that copy.

Implementation:

- `ui/subtitle_editor_view.js`: editor, playback, text-only controls and corrected-copy preview.
- `commands/subtitles.rs` and `subtitle_editor.rs`: trusted open-document binding, async lifecycle and cancellation. The media protocol allows only selected clip files and ready corrected copies.
- `pipeline/subtitle_documents.py`: transactional SQLite drafts, immutable originals, revision checks and per-document rendering leases.
- `pipeline/subtitle_editing.py`: bounded production lookup, source/cut validation and copy rendering.
- `SavedCaptionService`, `CaptionStyler`, `WhisperWordAligner`, `FFmpegRenderer`: existing reusable rendering blocks. Corrections realign fixed text to audio, preserving yellow active words.

Drafts and render artifacts live under `OUTPUT_ROOT/subtitle-edits/`; generated copies are named `...-subtitles-rN-ID.mp4`. The CLI exposes the same service through `--subtitle-job request.json` with `operation: load|save|render|export`, optional `outputRoot`, and optional result `output`. `load` accepts `clipPath` and bounded `searchRoots`; subsequent operations use the returned document ID and revision. Text changes submit an ordered list of `{id,text}`. Rendering additionally binds `selectedPath` and `selectedSha256` to the opened copy.

If the original video cache is unavailable, the draft and SRT remain editable/exportable, but MP4 rendering is unavailable. Caption editing does not enable subtitles for clips that were deliberately produced without them, alter review decisions, or publish anything.

The local launcher can select a tested executable through `dist/active-build.json`, checking its filename and SHA-256. This lets the desktop update while an earlier executable finishes background production. `-Build` selects the newly compiled default executable. Binaries and the local selection file remain build artifacts.
