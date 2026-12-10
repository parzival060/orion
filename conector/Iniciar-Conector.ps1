# Arranca el conector (el servidor local) y el túnel de Cloudflare, si lo configuraste. Versión Windows.
# Para que arranque solo: Win+R → shell:startup → crea ahí un acceso directo a:
#   powershell -ExecutionPolicy Bypass -WindowStyle Hidden -File "<ruta>\Iniciar-Conector.ps1"
# Si ya están corriendo, no hace nada. Instrucciones completas: LEEME.md (en esta carpeta).
$ErrorActionPreference = 'Stop'
$aqui = $PSScriptRoot
$base = Join-Path $HOME '.orion\conector'
New-Item -ItemType Directory -Force -Path $base | Out-Null
$puerto = 8787
try {
  $cfg = Get-Content (Join-Path $HOME '.orion\config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($cfg.conector.puerto) { $puerto = [int]$cfg.conector.puerto }
} catch {}

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = (Get-Command py -ErrorAction SilentlyContinue).Source }
if (-not $python) { Write-Host 'No encuentro Python. Instálalo desde python.org (marca "Add python.exe to PATH").'; exit 1 }

if (-not (Get-NetTCPConnection -LocalPort $puerto -State Listen -ErrorAction SilentlyContinue)) {
  Start-Process -FilePath $python -ArgumentList @('-I', "`"$aqui\server.py`"", $puerto) -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $base 'server.out') -RedirectStandardError (Join-Path $base 'server.err')
  Write-Host "Conector: servidor iniciado en el puerto $puerto"
} else {
  Write-Host 'Conector: el servidor ya estaba corriendo'
}

$yml = Join-Path $base 'cloudflared.yml'
$cf = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (Test-Path $yml) {
  if (-not $cf) { Write-Host 'Falta cloudflared: winget install --id Cloudflare.cloudflared' }
  elseif (-not (Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" | Where-Object { $_.CommandLine -like "*$yml*" })) {
    Start-Process -FilePath $cf -ArgumentList @('tunnel', '--no-autoupdate', '--config', "`"$yml`"", 'run') -WindowStyle Hidden `
      -RedirectStandardOutput (Join-Path $base 'tunnel.out') -RedirectStandardError (Join-Path $base 'tunnel.log')
    Write-Host 'Conector: túnel iniciado'
  } else {
    Write-Host 'Conector: el túnel ya estaba corriendo'
  }
} else {
  Write-Host "Conector: falta configurar el túnel ($yml, ver cloudflared.ejemplo.yml)"
}
Write-Host 'Listo.'
