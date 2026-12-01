# Chat nos clips de streams

Implementação da branch `stream_chat`. O chat é uma faixa sincronizada e
reutilizável, independente de legendas, deteção de momentos e aquisição do vídeo.

## Composição pedida

O **vídeo fica em cima e o chat em baixo, com a mesma altura**. Os dois painéis
têm a mesma largura e o conjunto fica centrado verticalmente no canvas de saída.
O vídeo mantém a proporção original. As legendas são
compostas **sobre a parte inferior da imagem do vídeo**, antes de adicionar as
margens e o painel de chat; não ficam na margem preta do Short.

```text
             Canvas 9:16
┌─────────────────────────────────────┐
│          margem superior            │
├─────────────────────────────────────┤
│                VÍDEO                │
│                                     │
│       LEGENDAS SOBRE IMAGEM         │
├─────────────────────────────────────┤
│                CHAT                 │
│             user: …                 │
│             user: …                 │
├─────────────────────────────────────┤
│          margem inferior            │
└─────────────────────────────────────┘
```

`StackedLayout` calcula os retângulos a partir do canvas e da proporção da fonte.
Também funciona em 16:9, 1:1 e com fontes verticais; se o grupo exceder a altura
disponível, reduz os dois painéis em conjunto e centra-os nas duas direções.
O perfil avançado `layout: "side_by_side"` mantém disponível a composição lateral
para pedidos guardados que a selecionem explicitamente. A UI usa `stacked`.

## Contratos e módulos

```mermaid
flowchart LR
  T["Twitch: replay GQL / IRC WSS"] --> P["ChatProvider"]
  Y["YouTube: chat continuations"] --> P
  K["Kick: descoberta de socket / histórico"] --> P
  P --> J["ChatTimeline / chat-source.json"]
  I["Arquivo JSON importado"] --> J
  J --> S["ChatService: fonte / relógio / janela / política"]
  S --> A["ChatOverlayRenderer: ASS temporizado"]
  L["StackedLayout"] --> A
  L --> R["FFmpegRenderer"]
  C["CaptionService: imagem do vídeo"] --> R
  A --> R
  R --> O["MP4 + chat.json + proveniência"]
```

Todos os módulos Python estão em `apps/chatscope/pipeline/`:

| Módulo | Responsabilidade |
| --- | --- |
| `chat_models.py` | `ChatProfile`, `ChatMessage`, `ChatTimeline`, normalização e limites. |
| `chat_providers.py` | Contrato `ChatProvider` e registry. |
| `youtube_chat_provider.py` | Continuations live/replay e parsing através do yt-dlp fixado no setup. |
| `twitch_chat_provider.py` | Replay GraphQL e live IRC sobre WSS, sem escrever no chat. |
| `kick_chat_provider.py` | Descoberta do transporte live e leitura limitada de histórico. |
| `chat_fetch.py` | Processo isolado de aquisição de rede e checkpoints. |
| `chat_service.py` | Lifecycle, importação, validação da fonte, janela e arquivos reutilizáveis. |
| `clip_layout.py` | Geometria comum de vídeo/chat; não conhece plataformas. |
| `chat_overlay.py` | Texto seguro e eventos ASS, scrolling e visibilidade. |
| `video_renderer.py` | Legendas na imagem, composição com vídeo em cima e chat em baixo e encoding final. |

Rust mantém o perfil tipado e a validação em `clip_profiles.rs`, passa a intenção
de captura durante a análise e inclui os módulos Python na runtime. A UI usa
os mesmos contratos da CLI. Os pedidos antigos continuam sem chat por defeito.

## Aquisição por plataforma

| Fonte | Comportamento |
| --- | --- |
| Twitch VOD | Reutiliza primeiro mensagens da sessão desktop, quando disponíveis. Nos outros casos consulta o replay GraphQL por intervalo e cursor. |
| Twitch clip | O modo chat já resolve o VOD original. No modo vídeo, o adapter resolve o parent VOD e converte os tempos de volta para o clip. VOD removido significa chat indisponível. |
| Twitch live | Recolhe mensagens pelo IRC público sobre WSS durante o bloco de vídeo. |
| YouTube live/VOD de stream | Usa continuations de chat/replay com os parsers de página do yt-dlp. Só há chat se o YouTube o disponibilizar; comentários de uploads normais não são um chat sincronizado. |
| Kick live | Descobre o servidor Centrifugo usado pelo site, liga-se como visitante e subscreve a sala. O token anónimo é temporário, fica só em memória e não usa contas pessoais. |
| Kick VOD | Tenta histórico limitado por cursor e converte timestamps UTC usando o início do broadcast. Recusa mensagens de outra janela caso o servidor ignore o cursor. A retenção/disponibilidade do histórico não é garantida. |
| Kick clip | Precisa de arquivo importado com tempos relativos ao clip; a associação fiável ao VOD ainda não está implementada neste adapter. |
| Ficheiro local | Precisa de arquivo importado, identificado para esse ficheiro. |

Os endpoints públicos usados pelos sites podem mudar. Um chat desativado,
apagado, expirado ou bloqueado não é reconstruído nem substituído por mensagens
inventadas. As falhas ficam no manifest e na UI. Não há envio de mensagens,
uploads, leitura automática de cookies pessoais ou configuração de OAuth.

Instalação: `Setup-Media.ps1 -Chat`; para Kick, executar também `Setup-Kick.ps1`.
Whisper continua opcional através de `Setup-Media.ps1 -Captions`.

## Tempos e captura live

Nos VODs, `offset` é o tempo na fonte. Numa gravação live, é o tempo na gravação
local. A recolha de chat começa antes da aquisição; os timestamps são depois
convertidos usando o relógio registado imediatamente antes de iniciar FFmpeg.
Mensagens anteriores ao master são excluídas.

Esta sincronização usa relógio de captura e timestamps do serviço: buffering
e latência de entrega podem introduzir diferença em relação ao frame de vídeo.
`offsetSeconds` permite ajustar isso: um valor positivo mostra o chat mais tarde.
Não se promete sincronização ao milissegundo.

Ativar **Chat em baixo antes de analisar um direto**. Se for ativado apenas
depois, é necessário importar chat guardado da mesma gravação. Um arquivo de
outra gravação do mesmo canal é rejeitado pelo `originUtc`, além do ID e provider.

A aquisição corre num processo filho, com limites de tempo/mensagens e escrita
atómica de checkpoints. No executável Windows integra a árvore do Job Object:
cancelar ou fechar a app termina também a aquisição de chat.

## Perfil e utilização

```json
{
  "renderProfile": {
    "aspect": "9:16",
    "fit": "pad",
    "captions": true,
    "captionProfile": {
      "sourceLanguage": "auto",
      "targetLanguage": "en",
      "style": "word_highlight"
    },
    "chatProfile": {
      "enabled": true,
      "layout": "stacked",
      "maxMessages": 6,
      "messageSeconds": 8,
      "offsetSeconds": 0,
      "required": true,
      "archivePath": null
    }
  }
}
```

Na UI: **Chat em baixo → Configurar chat**. Escolher número de mensagens,
duração de visibilidade, atraso e, opcionalmente, um arquivo JSON.
Os controlos de produção aplicam-se também a todos os candidatos selecionados.

`required=true` impede entregar um clip quando o chat está indisponível, vazio
ou marcado como parcial. A UI, a CLI e o worker ativam essa política por defeito.
O renderer também rejeita um pedido obrigatório sem mensagens, mesmo quando é
chamado diretamente. Com `false` escolhido explicitamente,
um erro de chat permite produzir o vídeo, ficando o aviso no manifest. Não
garante que o serviço tenha devolvido todas as mensagens possíveis.

Quando o pedido inclui chat, manter `required=true`; não o desativar para
contornar uma falha de aquisição. Uma fonte sem replay precisa de outro arquivo
real identificado ou de clips da mesma emissão noutra plataforma com o seu
próprio replay. Neste segundo caso, os clips Twitch públicos usam o offset do
VOD original para vídeo e chat; a origem deve ficar explícita na galeria.
Não assumir que dois arquivos de plataformas diferentes têm os mesmos tempos.

Na galeria, o player deve usar `width: 100%`, `height: auto` e
`max-height: none`, preservando o aspect ratio do MP4. Uma altura fixa no player
pode encolher horizontalmente o conteúdo com `object-fit: contain`. Em mobile,
o vídeo ocupa a largura do viewport; o padding pertence aos títulos e controlos.

Limites: 1–10 mensagens visíveis; visibilidade 1–30 s;
ajuste de sincronização ±120 s; até 50 000 mensagens por aquisição e arquivos
JSON até 32 MB. A apresentação atualiza até 10 vezes por segundo, mantendo o
trabalho proporcional à duração do clip; o arquivo preserva as mensagens
recolhidas, incluindo as que não couberam visualmente. Apenas no perfil lateral
avançado, `widthPercent` permite reservar 20–60% da largura para o chat.

## Arquivo comum e outputs

Exemplo de arquivo importável:

```json
{
  "schemaVersion": 1,
  "provider": "youtube",
  "sourceId": "VIDEO_ID",
  "timeOrigin": "source",
  "status": "available",
  "messages": [
    {"id": "message-1", "offset": 601.25, "user": "Viewer", "text": "Great moment!", "color": "#88CCFF"}
  ]
}
```

Para captura live: `timeOrigin="recording"` e `originUtc` igual ao início do
master guardado pela análise. Imports raw de outros programas precisam primeiro
de um adapter para este contrato; não se presume um formato pelo nome do ficheiro.

Na cache de análise, `chat-source.json` guarda a captura. Em cada
`media/daily/YYYY-MM-DD/jobs/JOB/N/`:

- `chat.json`: mensagens da janela do clip, incluindo contexto anterior;
- `chat.ass`: apresentação sincronizada;
- `chat-overlay.json`: parâmetros, contagens e hash do ASS;
- `chat-error.json`: diagnóstico quando a política permite continuar sem chat.

O manifest inclui `chat`, hashes e `composition`, com os retângulos de vídeo e
chat e a indicação de legendas dentro da imagem. Retomar produção ou importar
o arquivo não precisa de voltar a recolher as mensagens.

As mensagens mantêm a língua original. Emotes aparecem como texto/nome; ainda
não há imagens de emotes, badges ou avatars. Texto de chat é tratado como dados:
comandos ASS, controlos e cores inválidas são neutralizados.

## Extensão e testes

Uma nova plataforma implementa `ChatProvider.collect()` e regista-se no registry.
O layout, legendas e renderer não mudam. Um novo formato de arquivo deve ser
normalizado para `ChatTimeline` e validar provider, ID e origem temporal.
O contrato também permite usar chat como sinal futuro; esta alteração trata
da apresentação e mantém os detectors de momentos existentes.

`tests/test_stream_chat.py` cobre relógios, mistura de fontes/gravações,
escaping, limites, adapters, densidade elevada, layout e MP4 real com legendas.
`tests/stream-chat-preview.mjs` cobre controlos, importação e pedidos IPC.
Os testes de rede são separados: disponibilidade de um sample não garante
disponibilidade de todos os VODs ou streams.

Validação registada em 2026-12-01:

- 26 testes Rust, 47 Python e quatro suites headless da UI passaram.
- A CLI nativa percorreu Rust → worker incorporado → arquivo de chat → FFmpeg
  e produziu um MP4 1080×1920 de 5 s; dimensões, duração e SHA-256 confirmados.
- A composição real foi verificada por frames: chat sincronizado, painéis com
  altura igual, vídeo em cima, chat em baixo, grupo centrado e legendas dentro
  da imagem. A prévia de layout
  usa vídeo, mensagens e texto sintéticos, identificados como dados de teste.
- Replay Twitch público devolveu 29 mensagens no intervalo pedido.
- Uma captura YouTube de 30 s devolveu quatro mensagens novas.
- O transporte Kick confirmou ligação e subscrição anónima da sala; não houve
  mensagens novas nesse intervalo de prova. Parsing e relógio também têm fixtures.
- Build release e verificação de dependências passaram. Mantém-se o aviso
  não fatal do linker GNU já existente no projeto.

Referências dos transportes: [yt-dlp](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/downloader/youtube_live_chat.py),
[contrato Twitch usado no projeto](../apps/chatscope/src-tauri/src/twitch_chat.rs)
e [investigação do cliente Kick](https://github.com/AnisAbdellatif/kicksdk/blob/main/docs/KICK.md).
