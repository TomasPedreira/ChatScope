# Chat original nos clips

Política escolhida: **chat original quando disponível; sem acesso, clip sem chat**.
Vídeo em cima, chat em baixo, alturas iguais e conjunto centrado verticalmente.
O vídeo mantém a largura do canvas. Todos os clips, com ou sem chat e de qualquer
plataforma, têm legendas por defeito com a palavra ativa a amarelo dentro da imagem.

## O que conta como original

- `official_live`: pixels do painel oficial gravados durante a live.
- `official_replay`: captura atual do replay oficial, enquanto o player avança
  no intervalo escolhido. É o replay apresentado hoje, não uma gravação histórica
  do browser de quem viu a emissão.
- `external_recording`: gravação original importada, com manifest de fonte e relógio.

Um JSON de mensagens não contém a interface original e não é aceite como faixa
de chat. Os providers de mensagens continuam disponíveis para análise e arquivos
antigos. Não existe fallback para ASS, HTML reconstruído, temas ou mensagens inventadas.

## Componentes

```mermaid
flowchart LR
  S[Source + intervalo] --> P[NativeChatProviderRegistry]
  P --> B[Browser: painel oficial]
  B --> C[NativeChatAcquisition]
  C --> A[NativeChatRecording: vídeo + relógio + hash]
  I[Gravação original importada] --> A
  A --> V[NativeChatService: identidade e cobertura]
  V --> L[NativeChatLayerRenderer]
  L --> F[FFmpegRenderer: vídeo em cima / chat em baixo]
  X[Chat indisponível] --> E[Produzir clip sem chat]
```

Os módulos Python ficam em `apps/chatscope/pipeline/`:

| Ficheiro | Responsabilidade |
| --- | --- |
| `native_chat_targets.py` | Adapters das páginas oficiais e parent VOD dos clips Twitch. |
| `native_chat_browser.cjs` | Playwright, validação do painel, relógio do player e captura de pixels. Não redesenha mensagens. |
| `native_chat_capture.py` | Lifecycle, limites, encoding e manifest. |
| `native_chat_recording.py` | Identidade, SHA-256, relógios e cobertura do intervalo. |
| `native_chat_service.py` | Captura/importação e preparação da faixa original do clip. |
| `clip_layout.py` | Geometria comum, independente da plataforma. |
| `video_renderer.py` | Junta a faixa original como vídeo, preservando o áudio da fonte. |

A runtime Rust inclui estes ficheiros. Python e Rust validam o perfil.
`appearance=reconstructed` é rejeitado. `required=false` é o comportamento
normal; pedidos explícitos com `required=true` podem exigir o chat.

## Disponibilidade

| Plataforma | Live | VOD |
| --- | --- | --- |
| YouTube | Popout oficial preparado antes do vídeo. | Watch page com iframe `/live_chat_replay` e player no mesmo intervalo. Sem replay, produz sem chat. |
| Twitch | Popout oficial do canal. | Página do VOD e painel de replay. Um clip resolve primeiro o parent VOD e offset. Acesso reservado ou sessão indisponível produz o clip sem chat. |
| Kick | Popout oficial; pode exigir sessão. | Captura automática de replay ainda não validada: produz sem chat, salvo gravação original importada. Nunca usa o chat atual num VOD passado. |

Se o DOM mudar ou o painel não puder ser verificado, a operação falha. Os
seletores precisam de testes de integração nas páginas oficiais.

O browser usa um contexto novo e não lê automaticamente cookies do browser
pessoal. Esta implementação não configura login nem contorna restrições. Fontes
que exijam autenticação precisam de gravação original importada; integração
explícita de sessões fica como trabalho futuro.

## Relógios e captura

Nas lives, o primeiro frame é gravado antes de sinalizar prontidão. Só depois
arranca o vídeo. O início UTC do master permite converter a gravação do chat
para o mesmo relógio. Outra sessão do mesmo canal é rejeitada.

Nos replays, o browser procura o intervalo no player oficial e captura a 1×.
Os frames ficam associados ao tempo do player; buffering não conta como avanço.
Duração incompatível, seek tardio, painel ausente ou timeout cancelam a faixa de chat. O clip continua sem chat, salvo pedido explícito com required=true.
A tolerância de seek é 0,5 s e a captura ronda 10 fps; não se promete alinhamento
ao milissegundo.

Grava-se um recorte real da região mais recente do painel, na proporção do
layout. Não é injetado CSS para recriar mensagens. O encoding redimensiona e
comprime os pixels capturados. No Windows, cancelamento e timeout terminam a
árvore de processos do trabalho; a runtime Rust mantém também o seu Job Object.

## Perfil e importação

```json
{
  "renderProfile": {
    "aspect": "9:16",
    "fit": "pad",
    "captions": true,
    "chatProfile": {
      "enabled": true,
      "appearance": "native",
      "layout": "stacked",
      "required": false,
      "offsetSeconds": 0,
      "archivePath": null
    }
  }
}
```

Ativar **Chat original em baixo** antes de analisar uma live. A importação usa
o JSON que acompanha o vídeo original, não um arquivo de mensagens. O manifest
inclui `kind: native_chat_recording`, provider, source ID, `timeOrigin`, intervalo,
UTC quando aplicável, `captureOrigin`, ficheiro de vídeo relativo e SHA-256.
O vídeo deve acompanhar o manifest na mesma pasta ou numa subpasta. Caminhos
externos, hashes alterados e cobertura insuficiente são rejeitados.

`offsetSeconds` desloca uma gravação existente, exigindo cobertura completa.
No replay automático, a captura já inclui esse ajuste. As contagens/tempos de
expiração dos perfis antigos não alteram os pixels e saíram da UI.

O manifest de produção identifica `appearance: native`, `captureOrigin`, origem
e hashes dos vídeos. Capturas indisponíveis ficam identificadas com fallback=without_chat e entregam o MP4 sem faixa de chat. Um pedido explícito com required=true mantém o bloqueio. Os clips anteriores com chat reconstruído permanecem arquivos
históricos; mudar o perfil não os torna gravações originais.

## Setup e testes

`Setup-Media.ps1 -Chat` prepara Python e Node/Playwright. Usa Edge no Windows ou
instala Chromium quando necessário. Nenhuma sessão pessoal é importada.

`tests/test_native_chat.py` cobre arquivos de mensagens rejeitados, identidade,
hashes, limites, sessões UTC, adapters e captura de uma página local de teste.
O teste FFmpeg em `test_stream_chat.py` verifica faixa original, posições,
duração e legendas opcionais dentro da imagem. Fixtures locais não substituem
os testes nas páginas oficiais.

Na galeria: `width: 100%`, `height: auto` e `max-height: none` no player. Uma
altura fixa pode reduzir a largura visível com `object-fit: contain`.

Referências: [Twitch](https://dev.twitch.tv/docs/embed/chat/),
[YouTube](https://support.google.com/youtube/answer/2524549),
[Kick](https://help.kick.com/en/articles/7978574-how-to-create-a-kick-chat-dock-in-obs).
