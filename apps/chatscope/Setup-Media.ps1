param([switch]$Captions, [switch]$Chat, [switch]$AnalysisModels)
$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv-youtube'
$python = Join-Path $venv 'Scripts/python.exe'
if (!(Test-Path -LiteralPath $python)) {
    python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Não foi possível criar o ambiente Python.' }
}
& $python -m pip install -r (Join-Path $PSScriptRoot 'requirements-media.txt')
if ($LASTEXITCODE -ne 0) { throw 'A instalação das ferramentas de vídeo falhou.' }
if ($Chat) {
    & $python -m pip install -r (Join-Path $PSScriptRoot 'requirements-chat.txt')
    if ($LASTEXITCODE -ne 0) { throw 'A instalação da aquisição de chat falhou.' }
    if (!(Get-Command node -ErrorAction SilentlyContinue) -or !(Get-Command npm -ErrorAction SilentlyContinue)) {
        throw 'A captura do painel original exige Node e npm.'
    }
    Push-Location $PSScriptRoot
    try {
        & npm install --omit=dev --ignore-scripts
        if ($LASTEXITCODE -ne 0) { throw 'A instalação do browser de captura falhou.' }
        $edge = Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'
        if (!(Test-Path -LiteralPath $edge)) {
            & npx --no-install playwright install chromium
            if ($LASTEXITCODE -ne 0) { throw 'Não foi possível instalar o browser de captura.' }
        }
    } finally { Pop-Location }
}
if ($Captions) {
    & $python -m pip install -r (Join-Path $PSScriptRoot 'requirements-captions.txt')
    if ($LASTEXITCODE -ne 0) { throw 'A instalação das legendas falhou.' }
}
if ($AnalysisModels) {
    & $python -m pip install -r (Join-Path $PSScriptRoot 'requirements-analysis.txt')
    if ($LASTEXITCODE -ne 0) { throw 'A instalação da análise local falhou.' }
    Push-Location $PSScriptRoot
    try {
        & $python -m pipeline.model_assets --install
        if ($LASTEXITCODE -ne 0) { throw 'A instalação verificada dos modelos ONNX falhou.' }
    } finally { Pop-Location }
}
& $python -c 'from imageio_ffmpeg import get_ffmpeg_exe; print(get_ffmpeg_exe())'
if ($LASTEXITCODE -ne 0) { throw 'O FFmpeg não ficou disponível.' }
Write-Output 'Produção local preparada. As legendas descarregam o modelo apenas quando pedidas.'
