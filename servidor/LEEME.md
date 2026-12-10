# servidor

El cerebro local: un servidor HTTP en `127.0.0.1` (puerto de `config.puerto`, 8791 por defecto) que habla con Claude Code,
sirve la página (`../pagina/orion.html`) y guarda todo en `~/.orion`. Solo biblioteca estándar de Python 3.10+;
lo opcional está en `requisitos.txt`.

## Archivos

| Archivo | Qué es |
|---|---|
| `server.py` | El servidor: voz con Claude, oído Vosk (`/api/oido/*`), boca (`/api/habla`), hologramas, centinela, pelea. `python3 server.py` lo arranca; `--bajar-modelo` baja el modelo de Vosk. |
| `plataforma.py` | Config (`~/.orion/config.json`, con defaults) y todo lo que cambia entre Mac, Windows y Linux: ventanas, cámara, pantalla, voz del sistema, música, notificaciones. |
| `riesgo.py` | El guardia: hook `PreToolUse` de Claude. Lo riesgoso (borrar, push, sudo, `curl … \| sh`, PowerShell destructivo, cambiar `~/.orion`) espera tu "sí" de voz. |
| `bin/orion-*` | Comandos que el asistente corre (ver, buscar, diagrama, gráfica, encargo, música, pelea, silencio, voz, caras, login, iphone). Cada uno explica su uso en la primera línea. |
| `pelea.js` | El juego de box con la cámara (se descarga solo al pedirlo). |
| `voz-registro.html` | La página `/voz` para grabar la huella de tu voz. |
| `pruebas.py` | `python3 pruebas.py`: pruebas sin red en un `ORION_HOME` temporal, incluida una que falla si queda algo personal en el kit. |

## Cómo se encuentran los comandos

- El servidor arranca a Claude con `servidor/bin` primero en el `PATH`, más `ORION_HOME`, `ORION_PUERTO` y `PYTHONUTF8=1`.
- Los comandos empiezan con `#!/usr/bin/env python3`. En Mac y Linux eso basta.
- En Windows, Claude Code corre sus comandos en Git Bash, que sí lee el `#!`, pero Windows casi nunca trae `python3`. Por eso el
  servidor escribe en `~/.orion/bin` un `python3` (para Git Bash) y un `python3.cmd` (para cmd) que apuntan al Python que lo
  corre, y pone esa carpeta en el `PATH` también.
- Desde Python (el servidor) se llaman con `plataforma.comando(nombre, …)`: el intérprete explícito, sin depender del `#!`.
  `orion-voz` y `orion-caras` usan `~/.orion/venv` si existe.

## Datos (`~/.orion`, o `$ORION_HOME`)

```
config.json            tu config (config.ejemplo.json se escribe si falta)
voz.token              token de la app (encabezado X-Jarvis); voz-remota.token para el iPhone
claude-oauth-token     acceso de orion-login
voz-settings.json      settings de Claude para la voz (el hook del guardia, con rutas absolutas); se genera solo
platicas/ encargos/    pláticas y encargos en segundo plano
voz/ caras/            huella de tu voz y caras registradas
vista/ cache/          capturas de orion-ver; cache/ultimo.wav es lo último que dijiste
modelos/               el modelo de Vosk
bin/                   (solo Windows) los python3 de arriba
venv/                  (opcional) los paquetes de requisitos.txt
conector/              (opcional) el conector, si config.conector.activo
pelea.json animo.json voz.log …   historial y estado pequeño
```
