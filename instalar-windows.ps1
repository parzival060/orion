# Instalador de Orión para Windows. En PowerShell, desde la carpeta del repo:
#   powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1
# Revisa e instala lo necesario con winget (te pregunta antes), escribe %USERPROFILE%\.orion\config.json,
# arma tu vault si no tienes, prepara la voz (Vosk, ~50 MB) y te dice cómo instalar la app.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$Repo = $PSScriptRoot
$Orion = Join-Path $HOME '.orion'
New-Item -ItemType Directory -Force -Path $Orion | Out-Null
function Paso($t) { Write-Host "`n$t" -ForegroundColor Cyan }
function Si($t) { (Read-Host "$t [s/N]") -match '^[sS]' }
function Hay($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Winget($id, $nombre) {
  if (-not (Hay 'winget')) { Write-Host "Instala $nombre a mano (no encontré winget)."; return }
  if (Si "Falta $nombre. ¿Lo instalo con winget?") { winget install -e --id $id --accept-source-agreements --accept-package-agreements }
}

Paso '1/6 · Revisando lo que necesitas'
# Python de verdad (no el atajo de la Microsoft Store, que solo abre la tienda)
$py = $null
foreach ($c in @('py', 'python')) {
  if (Hay $c) {
    try { $exe = & $c -c "import sys; assert sys.version_info >= (3, 9); print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0 -and (Test-Path $exe)) { $py = $exe; break } } catch {}
  }
}
if (-not $py) { Winget 'Python.Python.3.12' 'Python 3.12'; Write-Host 'Cierra y vuelve a abrir PowerShell, y corre otra vez este instalador.'; exit 1 }
if (-not (Hay 'git')) { Winget 'Git.Git' 'Git (Claude Code lo usa para correr comandos)' }
if (-not (Hay 'claude')) {
  Write-Host 'No encuentro Claude Code (el cerebro de Orión; usa tu suscripción Pro o Max).'
  if (Si '¿Lo instalo con el instalador oficial (irm https://claude.ai/install.ps1 | iex)?') {
    Invoke-RestMethod https://claude.ai/install.ps1 | Invoke-Expression
  } else { Write-Host 'Instálalo y vuelve a correr esto: https://docs.claude.com/es/docs/claude-code'; exit 1 }
}
if (-not (Hay 'ffmpeg')) { Write-Host 'Aviso: sin ffmpeg Orión no puede tomar fotos con la cámara ("¿qué ves?").'; Winget 'Gyan.FFmpeg' 'ffmpeg (opcional)' }

Paso '2/6 · Tus datos'
$cfgPath = Join-Path $Orion 'config.json'
if ((Test-Path $cfgPath) -and -not (Si 'Ya tienes config.json. ¿Lo vuelvo a crear?')) {
  Write-Host 'Me quedo con tu config actual.'
} else {
  $usuario = Read-Host '¿Cómo te llamas?'
  $asis = Read-Host '¿Cómo se llama tu asistente? [Orión]'; if (-not $asis) { $asis = 'Orión' }
  $ciudadTxt = Read-Host '¿En qué ciudad vives? (para el clima) [Monterrey]'; if (-not $ciudadTxt) { $ciudadTxt = 'Monterrey' }
  Write-Host "Tu vault de Obsidian es la memoria de ${asis}: quién eres, cómo trabajas, tus proyectos."
  $vault = Read-Host "Ruta de tu vault (Enter para crear uno nuevo en Documentos\$asis Vault)"
  if (-not $vault) {
    $vault = Join-Path ([Environment]::GetFolderPath('MyDocuments')) "$asis Vault"
    if (-not (Test-Path $vault)) {
      Copy-Item -Recurse (Join-Path $Repo 'vault-plantilla') $vault
      if ($asis -ne 'Orión') { Get-ChildItem (Join-Path $vault 'Proyectos') -Filter 'Orión - *.md' | ForEach-Object { Rename-Item $_.FullName ($_.Name -replace '^Orión - ', "$asis - ") } }
      Write-Host "Listo: $vault. Ábrelo en Obsidian y llena las notas de Yo\ (tu asistente las lee)."
    }
  }
  $ciudad = @{ nombre = $ciudadTxt; lat = 25.67; lon = -100.31 }
  try {  # coordenadas de la ciudad (Open-Meteo, gratis, sin llave)
    $r = (Invoke-RestMethod "https://geocoding-api.open-meteo.com/v1/search?name=$([uri]::EscapeDataString($ciudadTxt))&count=1&language=es").results[0]
    $ciudad = @{ nombre = $r.name; lat = [math]::Round($r.latitude, 2); lon = [math]::Round($r.longitude, 2) }
  } catch { Write-Host 'No pude ubicar la ciudad; quedó Monterrey. Cámbiala en config.json (ciudad).' }
  $cfg = [ordered]@{
    usuario = $(if ($usuario) { $usuario } else { 'amigo' }); asistente = $asis; palabra = $asis.ToLower(); vault = ($vault -replace '\\', '/')
    repo = ($Repo -replace '\\', '/'); puerto = 8791; ciudad = $ciudad; voz = @{ mac = 'Juan (Enhanced)'; windows = 'Microsoft Raul' }
    sensibles = @(); conector = @{ puerto = 8787; activo = $false }
    funciones = @{ proactivo = $true; holograma = $true; centinela = $true; pelea = $true; manos = $true; caras = $true; remota = $false; clima = $true }
  }
  [IO.File]::WriteAllText($cfgPath, ($cfg | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding $false))
  Write-Host "Guardé $cfgPath"
}

Paso '3/6 · Oído de Orión (obligatorio en Windows: reconocimiento de voz local, sin internet)'
$venvPy = Join-Path $Orion 'venv\Scripts\python.exe'
if (-not (Test-Path $venvPy)) { & $py -m venv (Join-Path $Orion 'venv') }
& $venvPy -m pip install --upgrade pip -q
& $venvPy -m pip install -q vosk
& $venvPy (Join-Path $Repo 'servidor\server.py') --bajar-modelo

Paso '4/6 · Extras opcionales'
$extras = @()
if (Si '¿Huella de tu voz? Para que solo tu voz confirme lo riesgoso (~300 MB)') { $extras += 'resemblyzer', 'numpy' }
if (Si '¿Reconocer caras en vivo y modo centinela? (~600 MB)') { $extras += 'insightface', 'onnxruntime', 'opencv-python-headless', 'numpy' }
if ($extras.Count) { & $venvPy -m pip install -q $extras }
Write-Host 'Voz: Windows trae "Microsoft Raul" y "Microsoft Sabina" en español. Si no aparecen: Configuración → Hora e idioma → Voz → Agregar voces → Español (México).'

Paso '5/6 · La app'
$rel = $null
try { $rel = (Invoke-RestMethod 'https://api.github.com/repos/parzival060/orion/releases')[0] } catch {}
$exe = $rel.assets | Where-Object { $_.name -like '*setup.exe' } | Select-Object -First 1
if ($exe -and (Si "¿Bajo e instalo la app ($($exe.name), $([math]::Round($exe.size / 1MB, 1)) MB, de GitHub)?")) {
  $dest = Join-Path $Orion $exe.name
  Invoke-WebRequest $exe.browser_download_url -OutFile $dest
  Start-Process $dest -Wait
} else {
  Write-Host 'Baja el instalador de la app (*_x64-setup.exe) de https://github.com/parzival060/orion/releases y ábrelo.'
}

Paso '6/6 · Que use tu suscripción de Claude'
Write-Host 'La app corre sin terminal, así que necesita un token de tu cuenta (dura un año).'
if (Si "¿Lo creamos ahora? (corre 'claude setup-token' y luego lo guarda)") {
  claude setup-token
  Read-Host 'Copia el token que te dio (empieza con sk-ant-oat) y presiona Enter'
  & $venvPy (Join-Path $Repo 'servidor\bin\orion-login')
}
Write-Host "`nListo. Abre la app, busca el cerebro flotante abajo a la derecha y di 'oye $asis'."
Write-Host 'La primera vez Windows te pide permiso de micrófono y cámara: acéptalos.'
Write-Host "Guía completa: $(Join-Path $Repo 'README.md')"
