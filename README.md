# ChatScope

Aplicação Windows em Rust e Tauri para encontrar momentos em Twitch, YouTube,
Kick e ficheiros locais. Usa chat Twitch, heatmap público de repetição YouTube
e energia de áudio; permite capturar blocos de diretos para análise e clipping.
Cria MP4 locais, com perfis de corte/rendering e recuperação de trabalhos.
Abre `Start-ChatScope.ps1` na raiz para compilar e lançar a aplicação.

A app desktop usa um único executável: `apps/chatscope/dist/ChatScope.exe`.
Inclui análise, produção, revisão de clips e edição de legendas; os submenus
fazem parte da mesma aplicação. `active-build.json` identifica a versão testada
e o seu hash, e `WebView2Loader.dll` é uma dependência do executável Windows.
Estes ficheiros de distribuição são gerados localmente e não são versionados.

```text
apps/chatscope/
  src-tauri/        backend Rust e configuração Tauri
  ui/               interface
  providers/        adapter histórico de metadados YouTube
  pipeline/         aquisição multi-source, áudio, legendas e rendering local
  study/            recolha, edição e publicação de Shorts
  tests/fixtures/   dados de teste necessários
docs/triagem/       ferramentas e registos do piloto de triagem
```

Para compilar ou testar, segue o [README da app](apps/chatscope/README.md).
Para preparar a produção, executa `apps/chatscope/Setup-Media.ps1` uma vez.
A [arquitetura do pipeline](docs/media-pipeline.md) inclui diagrama, modos e limites.
A [prova do heatmap e arquitetura](docs/youtube-scoper.md) descreve a integração.
A [recolha em segundo plano](apps/chatscope/study/README.md) e a
[edição de Shorts](apps/chatscope/study/SHORTS.md) têm instruções próprias.
As gravações e os resultados ficam em `media/`, e as credenciais pessoais
ficam no perfil do Windows.

A [arquitetura e convenções de naming](docs/architecture.md) descreve os módulos atuais e onde ficam os candidatos e MP4.

O [chat original nos clips](docs/stream-chat.md) coloca o vídeo em cima e o painel oficial em baixo, com alturas iguais e o conjunto centrado na vertical. Só aceita gravação original ou captura do replay oficial; sem acesso, produz o clip sem chat. Não reconstrói o visual a partir de mensagens. Todos os tipos de fonte usam legendas ligadas por defeito, com a palavra ativa a amarelo, dentro da imagem do vídeo. O idioma segue o perfil escolhido.

A [seleção por threshold](docs/moment-selection.md) usa `mean + 1 × standard deviation` como política inicial ajustável. A quantidade resulta dos picos que passam o critério; não existe quota de oito clips.

O [guia da arquitetura e do clipping por plataforma](docs/guia-arquitetura-e-clipping.md) explica o fluxo end to end, os sinais de relevância e os pontos de extensão.
