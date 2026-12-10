#!/bin/bash
# Instalador de Orión para Mac. Córrelo desde la carpeta del repo:  bash instalar-mac.sh
# Te pregunta lo mínimo, escribe ~/.orion/config.json, arma tu vault (si no tienes) y compila la app.
# Lo pesado (huella de voz, caras) es opcional y te pregunta antes de descargar nada.
set -e
REPO="$(cd "$(dirname "$0")" && pwd)"
ORION="$HOME/.orion"
mkdir -p "$ORION"
azul() { printf '\n\033[36m%s\033[0m\n' "$1"; }
si() { read -r -p "$1 [s/N] " r; [[ "$r" =~ ^[sS] ]]; }

azul "1/6 · Revisando lo que necesitas"
xcode-select -p >/dev/null 2>&1 || { echo "Faltan las herramientas de Apple. Se abre la ventana para instalarlas; vuelve a correr esto al terminar."; xcode-select --install; exit 1; }
PY=/usr/bin/python3
"$PY" -c 'import sys; assert sys.version_info >= (3, 9)' || { echo "Necesitas Python 3.9 o más nuevo."; exit 1; }
if ! command -v claude >/dev/null; then
  echo "No encuentro Claude Code (el cerebro de Orión; usa tu suscripción Pro o Max)."
  if si "¿Lo instalo con el instalador oficial (curl -fsSL https://claude.ai/install.sh | bash)?"; then
    curl -fsSL https://claude.ai/install.sh | bash
    export PATH="$HOME/.local/bin:$PATH"
  else
    echo "Instálalo y vuelve a correr esto: https://docs.claude.com/es/docs/claude-code"; exit 1
  fi
fi
command -v ffmpeg >/dev/null || echo "Aviso: sin ffmpeg, Orión no puede tomar fotos con la cámara (\"¿qué ves?\"). Si quieres: brew install ffmpeg"

azul "2/6 · Tus datos"
if [ -f "$ORION/config.json" ] && ! si "Ya tienes ~/.orion/config.json. ¿Lo vuelvo a crear?"; then
  echo "Me quedo con tu config actual."
else
  read -r -p "¿Cómo te llamas? " USUARIO
  read -r -p "¿Cómo se llama tu asistente? [Orión] " ASIS; ASIS="${ASIS:-Orión}"
  read -r -p "¿En qué ciudad vives? (para el clima) [Monterrey] " CIUDAD; CIUDAD="${CIUDAD:-Monterrey}"
  echo "Tu vault de Obsidian es la memoria de $ASIS: quién eres, cómo trabajas, tus proyectos."
  read -r -p "Ruta de tu vault (Enter para crear uno nuevo en ~/Documents/$ASIS Vault): " VAULT
  if [ -z "$VAULT" ]; then
    VAULT="$HOME/Documents/$ASIS Vault"
    if [ ! -d "$VAULT" ]; then
      mkdir -p "$(dirname "$VAULT")"
      cp -R "$REPO/vault-plantilla" "$VAULT"
      # las notas del asistente llevan su nombre
      for f in "$VAULT/Proyectos/Orión - "*.md; do [ -e "$f" ] && [ "$ASIS" != "Orión" ] && mv "$f" "${f/Orión - /$ASIS - }"; done
      echo "Listo: $VAULT. Ábrelo en Obsidian y llena las notas de Yo/ (tu asistente las lee)."
    fi
  fi
  USUARIO="$USUARIO" ASIS="$ASIS" CIUDAD="$CIUDAD" VAULT="$VAULT" REPO="$REPO" ORION="$ORION" "$PY" - <<'PYEOF'
import json, os, unicodedata, urllib.parse, urllib.request
e = os.environ
ciudad = {'nombre': e['CIUDAD'], 'lat': 25.67, 'lon': -100.31}
try:  # coordenadas de la ciudad (Open-Meteo, gratis, sin llave)
    q = urllib.parse.urlencode({'name': e['CIUDAD'], 'count': 1, 'language': 'es'})
    r = json.load(urllib.request.urlopen('https://geocoding-api.open-meteo.com/v1/search?' + q, timeout=8))['results'][0]
    ciudad = {'nombre': r['name'], 'lat': round(r['latitude'], 2), 'lon': round(r['longitude'], 2)}
except Exception:
    print('No pude ubicar la ciudad; quedó Monterrey. Cámbiala en ~/.orion/config.json (ciudad).')
palabra = ''.join(c for c in unicodedata.normalize('NFC', e['ASIS'].lower()))
cfg = {'usuario': e['USUARIO'] or 'amigo', 'asistente': e['ASIS'], 'palabra': palabra, 'vault': e['VAULT'],
       'repo': e['REPO'], 'puerto': 8791, 'ciudad': ciudad, 'voz': {'mac': 'Juan (Enhanced)', 'windows': 'Microsoft Raul'},
       'sensibles': [], 'conector': {'puerto': 8787, 'activo': False},
       'funciones': {'proactivo': True, 'holograma': True, 'centinela': True, 'pelea': True, 'manos': True,
                     'caras': True, 'remota': False, 'clima': True}}
p = os.path.join(e['ORION'], 'config.json')
json.dump(cfg, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('Guardé', p)
PYEOF
fi

azul "3/6 · Extras opcionales (se instalan en ~/.orion/venv)"
EXTRAS=()
si "¿Huella de tu voz? Para que solo tu voz confirme lo riesgoso (~300 MB)" && EXTRAS+=(resemblyzer numpy)
si "¿Reconocer caras en vivo y modo centinela? (~600 MB)" && EXTRAS+=(insightface onnxruntime opencv-python-headless numpy)
if [ ${#EXTRAS[@]} -gt 0 ]; then
  [ -x "$ORION/venv/bin/python3" ] || "$PY" -m venv "$ORION/venv"
  "$ORION/venv/bin/python3" -m pip install --upgrade pip -q
  "$ORION/venv/bin/python3" -m pip install -q "${EXTRAS[@]}"
fi

azul "4/6 · Voz de $([ -n "$ASIS" ] && echo "$ASIS" || echo tu asistente)"
echo "Para que suene mejor, baja una voz mejorada en español: Ajustes del Sistema → Accesibilidad → Contenido hablado →"
echo "Voz del sistema → Administrar voces → Español (México) → Juan o Paulina (Mejorada). Es opcional."

azul "5/6 · Compilando la app"
zsh "$REPO/app-mac/build.sh"

azul "6/6 · Que use tu suscripción de Claude"
echo "La app corre sin terminal, así que necesita un token de tu cuenta (dura un año):"
if si "¿Lo creamos ahora? (corre 'claude setup-token' y luego lo guarda)"; then
  claude setup-token
  read -r -p "Copia el token que te dio (empieza con sk-ant-oat) y presiona Enter… " _
  "$PY" "$REPO/servidor/bin/orion-login"
fi

echo
echo "Listo. Busca el cerebro flotante abajo a la derecha y di \"oye $(python3 -c "import json;print(json.load(open('$ORION/config.json'))['asistente'])" 2>/dev/null || echo Orión)\"."
echo "La primera vez macOS te pide permisos de micrófono, reconocimiento de voz y cámara: acéptalos."
echo "Guía completa: $REPO/README.md"
