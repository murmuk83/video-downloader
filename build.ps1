# Crea la versione portatile: dist\VideoDownloaderPortable\VideoDownloader.exe
# Uso:  powershell -ExecutionPolicy Bypass -File build.ps1 [-WithFfmpeg]
param([switch]$WithFfmpeg)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { python -m venv .venv }
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -q --upgrade pip
& $py -m pip install -q -r requirements.txt

& $py -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name VideoDownloader `
    --collect-all yt_dlp `
    video_downloader.py

$out = "dist\VideoDownloaderPortable"
New-Item -ItemType Directory -Force $out | Out-Null
Copy-Item dist\VideoDownloader.exe $out -Force
Copy-Item README.md $out -Force

if ($WithFfmpeg) {
    # build "essentials" ufficiale di gyan.dev (link indicato su ffmpeg.org)
    $zip = Join-Path $env:TEMP "ffmpeg-essentials.zip"
    $tmp = Join-Path $env:TEMP "ffmpeg-extract"
    Invoke-WebRequest "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zip
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Expand-Archive $zip $tmp
    Get-ChildItem $tmp -Recurse -Filter ffmpeg.exe | Select-Object -First 1 | Copy-Item -Destination $out -Force
}

Write-Host "Pronto: $out"
