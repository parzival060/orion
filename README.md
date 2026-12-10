# Orión: tu asistente de voz tipo JARVIS

Un asistente que vive en tu computadora como un cerebro flotante. Le hablas, te contesta con voz, abre ventanas holográficas, te avisa cosas solo y hace trabajo por ti con **Claude Code**, usando **tu** suscripción de Claude (Pro o Max).

Funciona en **Mac** (app nativa) y **Windows** (app de escritorio). Cada quien lo configura a su gusto: tu nombre, cómo se llama tu asistente, tu vault y tu ciudad.

## Qué hace

| Le dices | Hace |
|---|---|
| "Oye Orión, ¿qué tengo hoy?" | Lee tu agenda (si conectas Google Calendar en Claude) y te la enseña en un holograma |
| "¿Cómo funciona X?" | Arma un diagrama que se construye parte por parte mientras te lo explica |
| "¿Cómo está la compu?" / "¿qué clima hace?" | Batería, disco, memoria, qué app gasta más / el clima de tu ciudad |
| "Pon algo de Linkin Park" | Lo pone en Spotify |
| "Investiga X y me avisas" | Lo hace en segundo plano y te avisa al terminar |
| "Modo manos" | Pantalla completa con tu cámara: agarras, mueves y avientas las ventanas con las manos |
| "Modo música" | Estiras cuerdas de luz con dos pellizcos y las tocas con el dedo |
| "Vamos a pelear" | Box contra tu asistente con la cámara |
| "Vigila mi compu" | Modo centinela: si se sienta alguien que no eres tú, te avisa |
| "¿Quién está aquí?" | Reconoce caras en vivo (las que registres) |

Además **habla primero** cuando vale la pena: te saluda en la mañana, te avisa antes de una junta, si va a llover o si la batería está baja. Todo lo riesgoso (borrar, enviar, push, tocar el sistema) **te pide un sí** antes.

## Antes de empezar

- **Claude Pro o Max** con **Claude Code**. El instalador lo instala si falta.
- **Mac:** macOS 13 o más nuevo y las herramientas de Apple (el instalador las pide).
- **Windows:** Windows 10 u 11, con micrófono. El instalador revisa Python, Git y ffmpeg con winget.
- **Obsidian** (gratis) para el vault, la memoria de tu asistente. Si no tienes vault, el instalador te crea uno.
- Una cámara solo si quieres manos, pelea, caras o centinela.

## Instalar

Clona el repo (o bájalo como .zip desde GitHub) y corre el instalador de tu sistema.

**Mac**, en Terminal:

```bash
git clone https://github.com/parzival060/orion.git && cd orion
bash instalar-mac.sh
```

**Windows**, en PowerShell:

```powershell
git clone https://github.com/parzival060/orion.git; cd orion
powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1
```

El instalador:
1. Revisa lo que falta y te pregunta antes de instalar algo.
2. Te pregunta tu nombre, el de tu asistente, tu ciudad y tu vault.
3. Guarda todo en `~/.orion/config.json` (en Windows `C:\Users\<tú>\.orion\config.json`).
4. Prepara la voz. En Windows baja el reconocimiento de voz local (Vosk, unos 50 MB, sin internet después).
5. Instala la app. En Mac la compila. En Windows te lleva al instalador de **Releases** en GitHub.
6. Conecta tu suscripción con `claude setup-token`, un token que dura un año.

Después, busca el cerebro flotante abajo a la derecha y di **"oye Orión"** (o el nombre que le pusiste).

## Hazlo tuyo

- **`~/.orion/config.json`**: tu nombre, el nombre del asistente, la palabra para despertarlo, la ciudad, la voz, y qué funciones prender o apagar (`funciones`).
  - `sensibles`: una lista de palabras (por ejemplo sistemas del trabajo) cuyas ventanas Orión nunca enseña ni captura.
- **Tu vault** (`vault-plantilla/` es el ejemplo):
  - `Yo/`: quién eres y cómo trabajas. Entre más llenes, mejor te conoce.
  - `Proyectos/Orión - personalidad.md`: cómo habla y cómo se comporta. Trae un ejemplo sarcástico regio que puedes borrar.
  - `Proyectos/Orión - protocolos.md`: "modo enfoque", "protocolo dormir"… Pasos que hace de un jalón cuando se lo pides.
  - `Proyectos/Orión - memoria.md`: lo que le pides que recuerde ("acuérdate de que…").
- Si cambias el nombre del asistente, renombra esas tres notas con el nuevo nombre.

## Extras opcionales

| Extra | Para qué | Cómo |
|---|---|---|
| Conectar tu asistente externo | Que otro asistente (por ejemplo uno de WhatsApp) le mande encargos a tu Claude por un túnel de Cloudflare | `conector/LEEME.md` |
| Desde el iPhone | "Oye Siri, Orión" desde el cel, los AirPods o el carro | `iphone/LEEME.md` |
| Huella de voz | Que solo tu voz pueda confirmar lo riesgoso | El instalador te lo ofrece |
| Caras y centinela | Reconocer caras registradas | El instalador te lo ofrece |
| Gmail, Calendar, Drive | Que lea tu correo y tu agenda | Conéctalos en claude.ai → Configuración → Conectores |

## Cuánto gasta

Orión se cuida: carga lo pesado solo mientras lo usas y lo suelta después.
- **En reposo:** unos 100 MB entre la app y el servidor.
- **Mientras hablas:** la sesión de Claude Code. Se apaga sola a los minutos sin uso.
- **Cámara y detectores** (manos, pelea, caras, centinela): solo mientras están abiertos.
- **Reconocimiento de voz en Windows:** unos 100 MB mientras escucha.

## Si algo falla

- Lo que escucha y lo que hace queda en `~/.orion/voz.log` y `~/.orion/servidor.log`. Busca ahí primero.
- "No contesta": revisa que el token siga vigente; si no, corre otra vez `claude setup-token` y `orion-login`.
- Windows: si no se despierta, revisa que el micrófono tenga permiso (Configuración → Privacidad → Micrófono) y que exista `~/.orion/modelos/`.

## Estado

- **Mac:** probado a diario.
- **Windows:** nuevo. Lo compila GitHub, pero todavía no se ha probado en una PC real. Si eres el primero, avisa qué falla.
- **Del lado de Windows, en la v1:** no baja el volumen de las otras apps cuando habla, y no tiene botón para hablar sin decir su nombre.

Hecho con Claude Code. Los textos de Orión están en español mexicano; cámbialos en tu vault.
