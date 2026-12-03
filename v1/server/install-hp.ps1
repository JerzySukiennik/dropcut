# Dropcut studio install on the HP: Python environment, ffmpeg and a colour emoji font inside stacja\dropcut. Queued through `hp run`.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = Join-Path $env:USERPROFILE 'stacja\dropcut'
Set-Location $root
New-Item -ItemType Directory -Force -Path bin, jobs | Out-Null
if (-not (Test-Path 'venv\Scripts\python.exe')) { & py -3.13 -m venv venv }
& venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt
if (-not (Test-Path 'bin\ffprobe.exe')) {
  $zip = Join-Path $root 'ffmpeg.zip'
  & curl.exe -sSL -o $zip 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n9.1-latest-win64-gpl-9.1.zip'
  & tar.exe -xf $zip -C $root
  $d = Get-ChildItem -Path $root -Directory -Filter 'ffmpeg-*' | Select-Object -First 1
  Copy-Item (Join-Path $d.FullName 'bin\ffmpeg.exe') (Join-Path $root 'bin')
  Copy-Item (Join-Path $d.FullName 'bin\ffprobe.exe') (Join-Path $root 'bin')
  Remove-Item -Recurse -Force $d.FullName
  Remove-Item -Force $zip
}
if (-not (Test-Path 'engine\fonts\NotoColorEmoji.ttf')) {
  & curl.exe -sSLf -o 'engine\fonts\NotoColorEmoji.ttf' 'https://raw.githubusercontent.com/googlefonts/noto-emoji/main/2D/fonts/NotoColorEmoji.ttf'
}
(& bin\ffmpeg.exe -version | Select-Object -First 1)
& venv\Scripts\python.exe -X utf8 -c "import cv2, numpy, scipy, PIL, anthropic, starlette, websockets, yt_dlp, pillow_heif; print('deps ok', cv2.__version__, numpy.__version__)"
'install done'
