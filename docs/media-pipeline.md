# Pipeline local de media

O desktop identifica momentos e cria MP4 locais. Publicação é uma operação
separada, nunca uma consequência de analisar ou renderizar.

A análise usa [signal fusion, transcrições, chat multiplataforma, calibração
de atraso e cortes adaptativos](signal-fusion.md). As aprovações/rejeições e
momentos perdidos ficam numa base SQLite local, com métricas de revisão.

```mermaid
flowchart TB
  UI[Desktop HTML / JavaScript] -->|IPC Tauri| R[Backend Rust]
  R --> P[SourceProvider / ProviderRegistry]
  P --> T[Twitch chat]
  P --> W[Worker Python isolado]
  W --> A[MediaSource / MediaSourceRegistry]
  A --> Y[yt-dlp: YouTube / Twitch / Kick]
  A --> L[Ficheiro local]
  Y --> S[Heatmap ou áudio normalizado]
  L --> S
  T --> D[MomentDetector]
  S --> D
  C[ClipProfile] --> D
  D --> M[ClipCandidate: início / fim / pico / motivo]
  M --> U[Timeline / revisão / corte manual]
  U --> J[ClipProductionManager: lote persistente e cancelável]
  J --> V[Aquisição de master local]
  V --> F[FFmpegRenderer]
  E[RenderProfile: formato / enquadramento / legendas] --> F
  Q[WhisperTranscriber opcional] --> F
  F --> O[MP4 + manifest + hash + índice local]
  O --> H[Revisão humana]
```

## Responsabilidades

- `source_providers.rs`: `SourceProvider` valida/escolhe a origem. O resultado vídeo
  usa `domain_models::VideoAnalysis`, independente da plataforma.
- `domain_models.rs`: contratos `MediaSource`, `SignalPoint`, `ClipCandidate`, `VideoAnalysis`.
- `moment_detectors.rs`: `ChatActivityDetector`, `HeatmapDetector`, `AudioEnergyDetector`.
- `clip_profiles.rs`: `ClipProfile`, duração 5–180 s, contexto e política de threshold versionada.
- `media_worker_client.rs` e `clip_production.rs`: protocolo JSON e lifecycle;
  `production_store.rs` mantém persistência e `clip_profiles.rs` os perfis.
- `pipeline/media_sources.py`: `MediaSource` é uma ABC; adquire ficheiros locais e
  devolve o offset original. O renderer não conhece URLs/plataformas.
- `pipeline/audio_signals.py`: energia RMS do áudio por segundo, normalizada em dB.
- `pipeline/video_renderer.py`: `Renderer` / `FFmpegRenderer`, 1080×1920, 1920×1080 ou
  1080×1080, preservar imagem ou recorte central, áudio AAC normalizado.
- `pipeline/speech_transcriber.py`: `Transcriber` / `WhisperTranscriber` opcional;
  reconhecimento e tradução de fala para inglês. `caption_service.py` mantém
  extração de áudio, SRT e proveniência; `caption_models.py` mantém os contratos.
- `pipeline/worker.py` encaminha pedidos; `clip_production.py` mantém os lotes;
  `job_storage.py` e `review_index.py` mantêm manifests e índice local.

Rust mantém coordenação e regras editoriais. Python reutiliza yt-dlp/Whisper.
FFmpeg é um processo especializado. A instalação existente `.venv-youtube`
é reutilizada. Os módulos Python ficam incorporados no executável e são
extraídos para uma runtime com hash. O protocolo usa stdin/stdout JSON, sem
shell ou servidor HTTP interno. Não se leem cookies pessoais automaticamente.

## Modos e limites

| Origem | Sinais | Aquisição/rendering |
| --- | --- | --- |
| YouTube gravado/processado | Heatmap; sem heatmap, áudio até 600 s | Download dos cortes escolhidos, render comum |
| YouTube Live | Captura local de 30–600 s; áudio | Cortes no master guardado, sem depender do futuro VOD |
| Twitch VOD/clip, modo chat | Chat | Clip usa offsets e vídeo do VOD original |
| Twitch, modo vídeo/áudio | Áudio do vídeo adquirido | Master local e render comum |
| Twitch live, modo chat | Apenas chat | Para MP4 usar modo vídeo/áudio ou coletor avançado `study/` |
| Ficheiro local | Áudio até 600 s; corte manual possível | Original preservado, render comum |
| Kick live / VOD / clip | Áudio do master, sem assumir chat/heatmap | Adapter kick_scoper; mesmo renderer e recuperação |

Num direto, tempos são relativos ao master local, não ao início do broadcast.
A captura termina após o bloco pedido; ainda não há buffer contínuo com rolling
storage. Novos blocos podem ser iniciados pela rotina. Sem heatmap, vídeos longos
devem ser analisados em intervalos até 600 s. Sem áudio, pode escolher corte manual.

Volume pode significar música/ruído. Não há classificação semântica de humor,
história ou qualidade. Nunca se fabricam candidatos para preencher o máximo.

## Produção e recuperação

Selecionar um momento preenche o corte, que pode ser ajustado. **Criar este MP4**
usa esse intervalo; **Criar todos os sugeridos** usa os momentos calculados com
o ClipProfile. `RenderProfile` define formato, enquadramento e legendas.
As [legendas usam inglês por defeito](english-captions.md). `captionProfile` separa
língua falada e saída EN/PT. PT → EN está implementado; EN → PT aguarda um provider.
O [estilo clássico](caption-style.md) destaca a palavra ativa a amarelo. O texto
e a apresentação são independentes; transcrições aprovadas podem ser reutilizadas.

Só um lote escreve na pasta de produção de cada vez. Cada clip tem estado
`queued`, `acquiring`, `rendering`, `ready` ou `error`. O lote pode terminar
`complete`, `partial`, `error` ou `cancelled`. Ao reiniciar, trabalho em curso
fica `interrupted`. **Retomar incompletos** repete apenas os intervalos não
concluídos, num novo lote, preservando MP4 anteriores.

No Windows, um Job Object associa Python e filhos à app: cancelamento, timeout
ou fecho terminam também FFmpeg. Só se promove o MP4 final depois de verificar
formato/duração. Um erro não apaga outros clips. A escrita de estado é atómica
e tolera locks transitórios de Windows/OneDrive.

```text
media/daily/
  production.lock, current.json  exclusão de escrita e progresso
  requests/ID.json               pedidos para retoma
  cache/ID/                     masters de análise e proveniência
  runtime/HASH/                  módulos Python incorporados
  YYYY-MM-DD/
    clips/TEMA/ID-NN.mp4         entrega final
    jobs/ID/job.json             origem, perfis, cortes, estados, hashes
    jobs/ID/N/master/            media adquirida para o corte
    clips-index.md              índice gerado; preserva review.md humano
```

As datas usam Europe/Lisbon. Masters, transcrições e manifests permitem reedição.
Ainda falta uma política de retenção da cache; não se apagam originais ou
trabalhos anteriores automaticamente.

## CLI e rotina

O [chat opcional](stream-chat.md) é independente do detector de momentos.
ChatProfile exige captura/importação do painel original e controla a sincronização.
NativeChatRecording valida a identidade, o relógio e os hashes. Sem gravação
original ou replay oficial acessível, produz o clip sem chat; não usa mensagens para reconstruir o visual.
O vídeo fica em cima e o chat em baixo, com alturas iguais e o conjunto centrado na vertical;
as legendas são compostas dentro da imagem antes de criar o canvas final.
Nos diretos, ativar o chat antes de analisar para preservar a captura conjunta.

`ChatScope.exe --media-job pedido.json` usa o mesmo pipeline. O JSON aceita
`url`, `start`, `end`, `captureSeconds`, `clipProfile`, `renderProfile`, `topic`,
`produce`, `output` e opcionalmente `outputRoot` e `moments` explícitos.
Tempos são números de segundos; `output` recebe o resultado JSON. A saída é
diferente de zero se a produção pedida ficar incompleta.

```json
{
  "url": "https://www.youtube.com/watch?v=YE7VzlLtp-4",
  "start": 0,
  "end": 120,
  "clipProfile": {"duration": 30, "beforePeak": 20, "detection": {"method":"mean_stddev", "version":1, "standardDeviationMultiplier":1.0, "minimumContrast":0.02}},
  "renderProfile": {"aspect": "9:16", "fit": "pad", "captions": true},
  "topic": "animacao",
  "produce": true,
  "output": "resultado.json"
}
```

As automações Codex coordenam processos e o estado de `daily-clipping.md`;
não fazem parte do desktop nem garantem um modelo continuamente ativo. Usam
só as fontes indicadas para o dia, evitando repetir intervalos concluídos.
Upload é posterior, explícito e associado ao canal escolhido.

## Preparação e testes

`Setup-Media.ps1` instala yt-dlp com EJS, FFmpeg e tzdata no ambiente isolado.
Para YouTube, reutiliza Node do PATH para JavaScript. `-Captions` acrescenta
faster-whisper; o modelo small é descarregado só quando se pedem legendas.

- Rust: contratos, detectors, perfis, recuperação e exclusão entre instâncias.
- `tests/test_pipeline.py`: vídeo real sintético, áudio/silêncio, formatos,
  limites, falhas parciais, persistência e rendering de legendas com transcriber
  controlado. Não mede reconhecimento de fala real do Whisper.
- `tests/preview.mjs`, `tests/youtube-preview.mjs`: regressões da interface.
- `tests/media-native.mjs`: WebView2 oculto → IPC → Rust → Python → FFmpeg;
  MP4 verificado, cancelamento, retoma, reinício, hashes e layout compacto.
- `tests/youtube-native.mjs`: heatmap real, intervalos e cancelamento.

Provas de rede dependem de disponibilidade e não garantem cobertura de todos
os vídeos. Conteúdos indisponíveis ou bloqueados devolvem erros distintos.

A [organização atual dos módulos](architecture.md) documenta os nomes, fronteiras e aliases de compatibilidade. A aquisição de sinais por legendas/transcrições está planeada na [issue #3](https://github.com/TomasPedreira/ChatScope/issues/3).
