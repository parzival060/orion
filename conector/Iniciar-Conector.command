#!/bin/zsh
# Arranca el conector (el servidor local) y el túnel de Cloudflare, si lo configuraste.
# Agrégalo a Ajustes del Sistema → General → Ítems de inicio para que arranque al prender la Mac.
# Si ya están corriendo, no hace nada. Instrucciones completas: LEEME.md (en esta carpeta).
AQUI="${0:A:h}"
BASE="$HOME/.orion/conector"
mkdir -p "$BASE"
PUERTO=$(plutil -extract conector.puerto raw -o - "$HOME/.orion/config.json" 2>/dev/null || echo 8787)

if ! lsof -nP -iTCP:$PUERTO -sTCP:LISTEN >/dev/null 2>&1; then
  nohup /usr/bin/python3 -I "$AQUI/server.py" $PUERTO >> "$BASE/server.out" 2>&1 &
  sleep 1
  echo "Conector: servidor iniciado en el puerto $PUERTO"
else
  echo "Conector: el servidor ya estaba corriendo"
fi

CF=$(command -v cloudflared || echo /opt/homebrew/bin/cloudflared)
if [ -f "$BASE/cloudflared.yml" ]; then
  if ! pgrep -f "cloudflared.*--config $BASE/cloudflared.yml" >/dev/null; then
    nohup "$CF" tunnel --no-autoupdate --config "$BASE/cloudflared.yml" run >> "$BASE/tunnel.log" 2>&1 &
    echo "Conector: túnel iniciado"
  else
    echo "Conector: el túnel ya estaba corriendo"
  fi
else
  echo "Conector: falta configurar el túnel ($BASE/cloudflared.yml, ver cloudflared.ejemplo.yml)"
fi
sleep 2
echo "Listo. Puedes cerrar esta ventana."
