param([switch]$Build)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$appExe = Join-Path $projectRoot 'dist/ChatScope.exe'
$activeBuildPath = Join-Path $projectRoot 'dist/active-build.json'
if (-not $Build -and (Test-Path -LiteralPath $activeBuildPath)) {
    $activeBuild = Get-Content -LiteralPath $activeBuildPath -Raw | ConvertFrom-Json
    if ($activeBuild.executable -notmatch '^ChatScope(?:-[A-Za-z0-9_-]+)?\.exe$') {
        throw 'O nome do executável ativo é inválido.'
    }
    $candidate = Join-Path (Join-Path $projectRoot 'dist') $activeBuild.executable
    if (-not (Test-Path -LiteralPath $candidate) -or (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash -ne $activeBuild.sha256) {
        throw 'O executável ativo não está disponível ou foi alterado. Volta a compilar a app.'
    }
    $appExe = $candidate
}
$buildRoot = Join-Path $env:LOCALAPPDATA 'Clipping/Cache/chatscope-target'
if ($Build -or -not (Test-Path -LiteralPath $appExe)) {
    cargo build --release --manifest-path (Join-Path $projectRoot 'Cargo.toml') --target-dir $buildRoot
    if ($LASTEXITCODE -ne 0) { throw 'A compilação falhou.' }
    New-Item -ItemType Directory -Path (Join-Path $projectRoot 'dist') -Force | Out-Null
    Move-Item -LiteralPath (Join-Path $buildRoot 'release/chatscope.exe') -Destination $appExe -Force
    # GNU builds use a dynamic WebView2 loader; MSVC builds may link it statically.
    $webViewLoader = Join-Path $buildRoot 'release/WebView2Loader.dll'
    if (Test-Path -LiteralPath $webViewLoader) {
        Copy-Item -LiteralPath $webViewLoader -Destination (Join-Path $projectRoot 'dist/WebView2Loader.dll') -Force
    }
    @{executable='ChatScope.exe';sha256=(Get-FileHash -LiteralPath $appExe -Algorithm SHA256).Hash} |
        ConvertTo-Json | Set-Content -LiteralPath $activeBuildPath -Encoding utf8
}
Start-Process -FilePath $appExe -WorkingDirectory $projectRoot

