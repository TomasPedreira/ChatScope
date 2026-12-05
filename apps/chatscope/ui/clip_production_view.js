import {
  $,
  formatMediaTime,
  createTextElement,
  showToast,
  formatClipTimestamp,
} from "./dom_helpers.js";
import { invokeTauriCommand } from "./tauri_client.js";
import { getSubtitleEditor } from "./subtitle_editor_view.js";

export function createClipProductionView(getSessionSnapshot) {
  const subtitleEditor=getSubtitleEditor();
  let isProductionRunning = false;
  let lastProductionSignature = "";
  let chatArchivePath = null;
  async function refreshProductionState() {
    try {
      if (!chatArchivePath) {
        const snapshot = getSessionSnapshot();
        const capture = snapshot?.video?.chatStatus;
        if (capture) {
          $("chat-archive").textContent = "Chat: " + capture.status
            + (capture.appearance === "native" ? " · painel original" : " · arquivo de mensagens, não uma gravação do painel")
            + (capture.detail ? " · " + capture.detail : "");
        } else if ($("render-chat").checked && snapshot?.source?.kind?.endsWith("_live")) {
          $("chat-archive").textContent = "Este bloco não tem captura de chat. Importa um arquivo ou analisa um novo bloco.";
        } else {
          $("chat-archive").textContent = "Chat da fonte";
        }
      }
      const job = await invokeTauriCommand("get_production");
      if (!job) return;
      isProductionRunning = job.busy;
      $("render-selection").disabled =
        !getSessionSnapshot()?.source || isProductionRunning;
      $("render-all").disabled =
        !getSessionSnapshot()?.moments?.length || isProductionRunning;
      $("render-cancel").classList.toggle(
        "hidden",
        !isProductionRunning || job.writable === false,
      );
      $("render-retry").classList.toggle(
        "hidden",
        isProductionRunning ||
          !["interrupted", "cancelled", "error", "partial"].includes(
            job.status,
          ),
      );
      const clips = job.clips || [];
      const ready = clips.filter((clip) => clip.status === "ready").length;
      const labels = {
        idle: "sem uploads automáticos",
        running: "em curso",
        complete: "concluída",
        partial: "parcial",
        cancelled: "cancelada",
        interrupted: "interrompida",
        error: "erro",
      };
      $("production-summary").textContent =
        `Produção local · ${labels[job.status] || job.status}${clips.length ? ` · ${ready}/${clips.length} MP4 prontos` : ""}${job.detail ? ` · ${job.detail}` : ""}`;
      const key = JSON.stringify(clips);
      if (key === lastProductionSignature) return;
      lastProductionSignature = key;
      $("production-clips").replaceChildren(
        ...clips.map((clip,index)=>({clip,index})).sort((a,b)=>(a.clip.moment?.start||0)-(b.clip.moment?.start||0)||(a.clip.moment?.end||0)-(b.clip.moment?.end||0)).map(({clip,index}) => {
          const row = document.createElement("div");
          row.className = "production-clip";
          const details = document.createElement("div");
          details.className = "production-clip-details";
          const actions = document.createElement("div");
          actions.className = "production-clip-actions";
          row.append(details, actions);
          const statuses = {
            queued: "em fila",
            acquiring: "a adquirir vídeo",
            rendering: "a editar",
            ready: "pronto",
            error: "erro",
            cancelled: "cancelado",
            interrupted: "interrompido",
          };
          details.append(
            createTextElement(
              "span",
              "",
              `${formatClipTimestamp(clip.moment?.start)} · até ${formatMediaTime(clip.moment?.end)} · ${statuses[clip.status] || clip.status}${clip.error ? ` · ${clip.error}` : ""}`,
            ),
          );
          if (clip.chat) {
            const originLabels = { official_live: "gravação da live", official_replay: "captura do replay oficial", external_recording: "gravação importada" };
            const presentation = clip.chat.fallback === "without_chat"
              ? "Sem chat · painel original indisponível"
              : clip.chat.appearance === "native"
              ? "Chat original · " + (originLabels[clip.chat.captureOrigin] || clip.chat.status)
              : clip.status === "ready" && clip.chat.messageCount > 0
                ? "Chat reconstruído · arquivo antigo"
                : "Chat: " + clip.chat.status;
            details.append(createTextElement("span", "", presentation
              + (clip.chat.detail ? " · " + clip.chat.detail : "")));
          }
          if (clip.status === "ready") {
            const open = createTextElement("button", "open-clip", "Rever MP4 ↗");
            open.type = "button";
            open.addEventListener("click", () =>
              invokeTauriCommand("open_media_output", { index }).catch(
                (error) => showToast(String(error)),
              ),
            );
            actions.append(open);
            if(clip.captions?.status==='ready'){
              const edit=createTextElement('button','edit-subtitles','Editar legendas');
              edit.type='button';edit.addEventListener('click',()=>subtitleEditor.open({index,jobId:job.id}));
              actions.append(edit);
            }
            for (const [decision,label] of [["approved","Aprovar"],["rejected","Rejeitar"]]) {
              const review=createTextElement("button",decision==='approved'?'approve-clip':'reject-clip',label);
              review.type="button";
              review.addEventListener("click",()=>window.dispatchEvent(new CustomEvent("production-review",{detail:{decision,candidate:clip.moment,index}})));
              actions.append(review);
            }
          }
          return row;
        }),
      );
    } catch (error) {
      $("production-summary").textContent =
        `Produção indisponível: ${String(error)}`;
    }
  }
  for (const [id, all] of [
    ["render-selection", false],
    ["render-all", true],
  ])
    $(id).addEventListener("click", async () => {
      try {
        await invokeTauriCommand("create_clips", {
          start: $("render-start").value || null,
          end: $("render-end").value || null,
          all,
          renderProfile: {
            aspect: $("render-aspect").value,
            fit: $("render-fit").value,
            captions: $("render-captions").checked,
            captionProfile: {
              sourceLanguage: $("caption-source-language").value,
              targetLanguage: $("caption-target-language").value,
              model: "small",
              style: $("caption-style").value,
            },
            chatProfile: $("render-chat").checked ? {
              enabled: true,
              layout: "stacked",
              appearance: "native",
              offsetSeconds: Number($("chat-offset").value),
              required: false,
              archivePath: chatArchivePath,
            } : undefined,
          },
          topic: $("render-topic").value,
        });
        $("production-results").open = true;
        window.dispatchEvent(new CustomEvent('app:navigate', {detail:{page:'production-results'}}));
        await refreshProductionState();
      } catch (error) {
        showToast(String(error));
      }
    });
  $("render-cancel").addEventListener("click", () =>
    invokeTauriCommand("cancel_production")
      .then(refreshProductionState)
      .catch((error) => showToast(String(error))),
  );
  function updateChatControls() {
    for (const id of ["chat-offset", "chat-import", "chat-clear"]) {
      $(id).disabled = !$("render-chat").checked;
    }
  }
  $("render-chat").addEventListener("change", updateChatControls);
  $("chat-import").addEventListener("click", async () => {
    try {
      const selected = await invokeTauriCommand("pick_chat_archive");
      if (selected) {
        chatArchivePath = selected;
        $("chat-archive").textContent = selected;
      }
    } catch (error) { showToast(String(error)); }
  });
  $("chat-clear").addEventListener("click", () => {
    chatArchivePath = null;
    $("chat-archive").textContent = "Chat da fonte";
  });
  updateChatControls();
  function updateCaptionLanguageControls() {
    $("caption-source-language").disabled = !$("render-captions").checked;
    $("caption-target-language").disabled = !$("render-captions").checked;
    $("caption-style").disabled = !$("render-captions").checked;
    const portugueseOption = $("caption-target-language").querySelector(
      'option[value="pt"]',
    );
    portugueseOption.disabled = $("caption-source-language").value === "en";
    if (
      portugueseOption.disabled &&
      $("caption-target-language").value === "pt"
    )
      $("caption-target-language").value = "en";
  }
  $("render-captions").addEventListener(
    "change",
    updateCaptionLanguageControls,
  );
  $("caption-source-language").addEventListener(
    "change",
    updateCaptionLanguageControls,
  );
  updateCaptionLanguageControls();
  $("render-retry").addEventListener("click", () =>
    invokeTauriCommand("retry_production")
      .then(refreshProductionState)
      .catch((error) => showToast(String(error))),
  );
  $("open-output").addEventListener("click", () =>
    invokeTauriCommand("open_media_output").catch((error) =>
      showToast(String(error)),
    ),
  );

  refreshProductionState();
  setInterval(refreshProductionState, 1000);
  return { isRunning: () => isProductionRunning };
}
