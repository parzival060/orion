# Contrato entre las piezas del kit

Documento interno de construcción. Cada pieza lo respeta; si una necesita cambiarlo, se cambia aquí primero.

## Qué es el kit

Orión es un asistente de voz tipo JARVIS. Funciona así:
- Un **servidor local** en Python (solo biblioteca estándar en el núcleo) habla con **Claude Code** (la suscripción de cada quien).
- Una **página** (Three.js) dibuja el cerebro, los hologramas, la mesa de las manos, la pelea y la música.
- Una **app de escritorio** la muestra flotando: Swift en Mac y Tauri en Windows.

El kit sale de una instalación personal y debe quedar **sin nada personal de nadie**.

## Reglas de limpieza (para todas las piezas)

- **Sin datos personales.** No van nombres de personas reales, de empresas, de clientes ni de gobierno. Tampoco proyectos personales ni del trabajo, rutas de una Mac en particular, tokens, correos ni teléfonos.
- **De dónde salen los nombres.** El nombre de la persona sale de `config.usuario` y el del asistente de `config.asistente`. Cualquier asistente externo se llama "tu asistente externo" (opcional).
- **Lo sensible es configurable.** Los filtros de "gobierno" (`GOB`, `GOB_CAMBIA` y la lista en `orion-ver`) pasan a `config.sensibles`: una lista de palabras o regex que el usuario llena, vacía por defecto. Las reglas de "sin rastros de IA en repos de gobierno" se quitan.
- **Personalidad y protocolos.** Las reglas de personalidad y la jerga regia se quedan como **ejemplo** en la plantilla del vault (`vault-plantilla/Proyectos/Asistente - personalidad.md`), no en el código. El prompt base del código queda neutral, en español mexicano.
- **Idioma.** Los comentarios y textos van en español, como el original.

## Configuración: `~/.orion/config.json`

Mac, Windows y Linux usan la misma carpeta: `Path.home() / '.orion'`. Ahí también van los datos: tokens, pláticas, voz, caras, pelea.json, etc. **Nada en la carpeta del repo.**

```json
{
  "usuario": "Ana",
  "asistente": "Orión",
  "palabra": "orión",
  "vault": "C:/Users/ana/Documents/Mi Vault",
  "puerto": 8791,
  "ciudad": {"nombre": "Monterrey", "lat": 25.67, "lon": -100.31},
  "voz": {"mac": "Juan (Enhanced)", "windows": "Microsoft Raul"},
  "sensibles": [],
  "conector": {"puerto": 8787, "activo": false},
  "funciones": {"proactivo": true, "holograma": true, "centinela": true, "pelea": true,
                "manos": true, "caras": true, "remota": false, "clima": true}
}
```

- Si falta el archivo, el servidor arranca con estos valores, con `usuario` "amigo" y `vault` vacío (sin vault, se apagan las funciones que lo usan), y escribe `config.ejemplo.json` en `~/.orion/`.
- `palabra` es la palabra para despertarlo, en minúsculas, y se deriva de `asistente` si falta.
- `proactivo.json` (horarios de los avisos) sigue igual, también en `~/.orion/`.

## API del servidor (`http://127.0.0.1:<puerto>`)

**Se queda igual.** Todo lo que hoy usan la página y la app de Mac:
- `/api/events` (SSE)
- `/api/voz`, `/api/voz/prep`, `/api/voz/corta`, `/api/voz/proactivo`
- `/api/holo/prueba`, `/api/caras/quien`, `/api/pelea/fin`, `/api/diagrama/fondo`, `/api/centinela`, `/api/centinela/error`, `/api/vault`, `/api/vista/<f>`
- `/pelea.js`, `/assets/ual2.glb`, `/voz`
- `/orion/voz` (remota, para el iPhone)

**Nuevo, para la página:**
- `GET /api/config` responde `{"usuario", "asistente", "palabra", "funciones", "plataforma": "mac" | "windows" | "linux"}`, nunca rutas ni tokens. La página lo usa para los nombres de la persona y del asistente.

**Notas del vault que lee el servidor.** Todas van con el nombre del asistente (`<A>` = `config.asistente`):
- `Proyectos/<A> - personalidad.md`
- `Proyectos/<A> - protocolos.md`
- `Proyectos/<A> - memoria.md`
- `Buzón/` (opcional, para el asistente externo)

**Nuevo, para el cliente de voz de Windows** (y cualquier navegador). Lo usa `pagina/voz-cliente.js`:

| Método y ruta | Qué hace |
|---|---|
| `GET /voz-cliente.js` | Sirve `pagina/voz-cliente.js`, igual que `/pelea.js`. |
| `POST /api/oido/trozo?s=<sesion>` | Recibe un pedazo de audio PCM s16le mono a 16 kHz (unos 200 ms). Responde JSON `{"estado": "dormido" \| "despierto" \| "escuchando", "parcial": "...", "final": "texto o null", "despierta": bool}`. |
| `POST /api/oido/reset?s=<sesion>` | Vuelve a dormir: solo escucha la palabra de despertar. |
| `POST /api/habla` | Recibe `{"texto": "...", "animo": "..."}` y responde `audio/wav` con la voz del sistema. Mac usa `say -v <voz> -o`; Windows, System.Speech en un PowerShell que se queda abierto. |

Cómo funciona `/api/oido/trozo`:
- **Motor:** Vosk, con su modelo pequeño de español (unos 40 MB), descargado la primera vez a `~/.orion/modelos/`.
- **Dormido:** un reconocedor con gramática limitada (`["<palabra>", "[unk]"]`) que gasta muy poco.
- **Despierto:** un reconocedor completo hasta que Vosk detecta el final de la frase. Ahí `final` trae el texto y el estado regresa a dormido.
- **Huella de voz:** el servidor guarda el audio de la última frase, igual que hoy `audio_fresco()`, para que siga funcionando la verificación de la voz en los "sí".
- **Recursos:** se carga solo si un cliente lo usa y se libera a los 2 minutos sin trozos.

**Autenticación** de `/api/voz`, `/api/voz/proactivo`, `/api/oido/*` y `/api/habla`:
- El cliente manda el encabezado `X-Jarvis: <token>`.
- El token vive en `~/.orion/voz.token`. La app de Windows lo lee del disco y lo inyecta en la página como `window.__ORION_TOKEN`.
- Se acepta con `Origin` ausente (app Mac) o `Origin` igual al propio servidor (`http://127.0.0.1:<puerto>` o `http://localhost:<puerto>`). Cualquier otro Origin recibe 403.

## Cómo la página carga el cliente de voz

La página termina con este gancho, una sola línea:

```js
if (window.__ORION_PLATAFORMA === 'windows' || new URLSearchParams(location.search).has('voz-web')) import('/voz-cliente.js').then(m => m.iniciar({ holo, voz, glow }));
```

`voz-cliente.js` exporta `iniciar(api)`, que hace todo esto:
- **Micrófono:** abre el micrófono (getUserMedia), lo convierte a 16 kHz en un AudioWorklet y manda trozos a `/api/oido/trozo`.
- **Estados:** usa `api.voz('escucha' | 'piensa' | 'habla' | 'listo')`, igual que hoy la app de Mac.
- **Preguntar:** con un `final`, hace POST a `/api/voz` (ndjson, como la app de Mac) y va hablando cada frase con `/api/habla`. Para tocarla usa WebAudio, con la misma cadena de la app de Mac: un semitono más grave, un eco corto y algo de sala.
- **Interrumpir:** si hablas mientras Orión habla, `/api/voz/corta` lo calla.
- **Hablar primero:** consulta `/api/voz/proactivo` cada 15 s.

## La app de Windows (`app-windows/`, Tauri v2)

- **Ventana:** sin marco, transparente, siempre encima y fuera de la barra de tareas, de 200×200 abajo a la derecha. Carga `http://127.0.0.1:<puerto>/?app&modo=widget`.
- **Gancho para la página:** antes de que cargue, inyecta `window.__ORION_PLATAFORMA = 'windows'` y `window.__ORION_TOKEN`.
- **Hologramas, pelea y mesa:** se comunica con la página igual que la app de Mac. La página manda `window.webkit?.messageHandlers?.jarvis?.postMessage(...)`; en Windows se emula con un objeto `window.webkit.messageHandlers.jarvis` inyectado que llama a `invoke('mensaje', {...})` de Tauri. Así la página no cambia.
  - `holo`: crece para el holograma, o pasa a pantalla completa para pelea y manos.
  - `holoFin` / `peleaFin`: regresa a widget (con `peleaFin`, además recarga).
  - `decir`: lo pasa a la página para que lo hable el cliente.
  - `alerta`: notificación de Windows.
  - `log`: lo escribe en el log.
- **Arranque:** abre el servidor como proceso hijo (`python servidor/server.py`), lo revive si se cae y lo cierra al salir.
- **Bandeja:** menú con Abrir/Regresar, Ocultar, Probar holograma y Salir.
- **Atajos:** `Ctrl+Alt+O` para abrir o regresar; `Esc` en pantalla completa regresa a widget.
- **Cámara:** WebView2 pide permiso. Se concede solo para el propio origen.
- **Compilación:** con un workflow de GitHub Actions en `windows-latest`, que produce el instalador `.msi` / `.exe` como artefacto en cada tag `v*`.

## Pendientes conocidos (se dicen en la guía, no se esconden)

- **Windows sin probar.** Nadie lo ha probado en una PC real. El primer compañero con Windows hace de probador.
- **Ducking en Windows.** Bajar el volumen de las otras apps mientras Orión habla no va en la v1. En Windows solo sube su propia voz.
- **Funciones con requisitos extra.** Caras, voz (huella) y pelea (modelo 3D) necesitan paquetes o descargas aparte, opcionales y con su instalador.
