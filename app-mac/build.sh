#!/bin/zsh
# Compila la app del asistente en ~/Applications/<asistente>.app y la deja arrancando sola al iniciar sesión.
# Solo necesita las Command Line Tools de Xcode (xcode-select --install).
# Uso: ./build.sh                  compila, instala y arranca
#      DESTINO=/tmp/prueba ./build.sh   solo compila ahí, sin tocar el arranque automático
set -e
REPO="${0:A:h:h}"  # antes del cd: con una ruta relativa, después ya no resuelve bien
cd "${0:A:h}"
CFG=~/.orion/config.json
ASISTENTE=$( [ -f $CFG ] && plutil -extract asistente raw -o - $CFG 2>/dev/null || true )
[ -n "$ASISTENTE" ] || ASISTENTE="Orión"
LABEL=io.orion.asistente
APP="${DESTINO:-$HOME/Applications}/$ASISTENTE.app"

mkdir -p "$APP/Contents/MacOS"
swiftc -O -swift-version 5 -target "$(uname -m)-apple-macos13.0" main.swift -o "$APP/Contents/MacOS/Orion"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>$ASISTENTE</string>
  <key>CFBundleDisplayName</key><string>$ASISTENTE</string>
  <key>CFBundleIdentifier</key><string>$LABEL</string>
  <key>CFBundleExecutable</key><string>Orion</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><true/>
  <key>OrionRepo</key><string>$REPO</string>
  <key>NSCameraUsageDescription</key><string>Para controlar el diagrama con las manos y para ver lo que le pidas a $ASISTENTE.</string>
  <key>NSMicrophoneUsageDescription</key><string>Para escuchar cuando dices "$ASISTENTE".</string>
  <key>NSAppleEventsUsageDescription</key><string>Para bajar el volumen de tu música mientras $ASISTENTE te habla y ponerte canciones.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Para entender lo que le pides a Claude, en tu Mac y sin internet.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
# Firma: si creas en el llavero un certificado de firma de código llamado "Orion Local" (Acceso a Llaveros →
# Asistente de certificados → Crear un certificado → Firma de código), macOS reconoce la app aunque la recompiles
# y no vuelve a pedir permisos. Sin él va firma suelta: cada compilación cuenta como app nueva.
codesign --force -s "Orion Local" "$APP" 2>/dev/null || { echo "(sin firma fija: firma suelta)"; codesign --force -s - "$APP"; }
echo "compilada: $APP"
[ -n "$DESTINO" ] && exit 0

# Arranque al iniciar sesión. Si se cae, macOS la vuelve a abrir; si la cierras con "Salir", se queda cerrada.
PLA=~/Library/LaunchAgents/$LABEL.plist
mkdir -p ~/Library/LaunchAgents
cat > "$PLA" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$APP/Contents/MacOS/Orion</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
  <key>ProcessType</key><string>Interactive</string>
</dict></plist>
PLIST
launchctl bootout gui/$UID/$LABEL 2>/dev/null || true
launchctl bootstrap gui/$UID "$PLA"
echo "listo: $ASISTENTE arranca solo al iniciar sesión (busca el cerebro en la barra de menú)"
