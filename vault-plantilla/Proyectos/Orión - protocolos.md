---
type: note
tags: [asistente, voz, protocolos]
updated:
summary: "Protocolos: dices 'Orión, modo enfoque' (o 'protocolo…', 'activa…') y hace estos pasos en orden. Edítalos aquí o pídeselos por voz."
---
# Orión — protocolos

> Di "Orión, modo enfoque", "protocolo dormir" o "activa centinela" y el asistente hace los pasos de esa sección en orden, sin preguntarte cada uno, y te confirma en una frase.
> Para crear o cambiar uno, edítalo aquí (una sección `## Nombre` con sus pasos) o díselo por voz: "crea un protocolo llamado…".
> Lo riesgoso (borrar, enviar, publicar, tocar el sistema) igual te pide tu sí. Ver [[Orión - personalidad]].
> **¿Le cambiaste el nombre?** Renombra esta nota a `<nombre> - protocolos` desde Obsidian.
> Donde dice Mac o Windows, el asistente usa el paso de tu sistema y se salta el otro.

## Enfoque
- No hables por tu cuenta durante 2 horas: `orion-silencio 2`.
- Cierra las apps que me distraen (cambia la lista por las tuyas):
  - Mac: `osascript -e 'quit app "Slack"'`
  - Windows: `Stop-Process -Name Slack`
- Pregúntame si quiero música para concentrarme. Si digo que sí, sigue el protocolo Música con algo instrumental.

## Dormir
- Pausa la música: `orion-musica pausa`.
- No hables por tu cuenta hasta mañana: `orion-silencio hoy`.
- Despídete corto, como un compa.
- Al final, apaga la pantalla:
  - Mac: `pmset displaysleepnow`
  - Windows: bloquea la sesión con `rundll32.exe user32.dll,LockWorkStation`

## Música
- Si pido algo concreto (una canción, un artista, un álbum), búscalo y ponlo: `orion-musica <link o nombre>`.
- Si pido "algo", "lo que sea" o "sorpréndeme", elige tú algo nuevo que vaya con mis gustos ([[Gustos e intereses]]), no lo más obvio.
- Para controlarla: `orion-musica pausa`, `sigue`, `siguiente`, `anterior`, `que-suena`, `volumen N`.
- Al terminar, pregúntame en media frase si le sigo con ese estilo o cambio. Anota en [[Orión - memoria]] lo que me gustó y lo que no.

## Pelea
- Abre el ring en pantalla completa con la cámara: `orion-pelea`. El asistente entra como su cerebro y se transforma en boxeador.
- Dime una frase corta y retadora. El juego, los golpes y las burlas van solos.
- Para saber cómo van: `orion-pelea marcador`.

## Centinela
- Se prende con "modo centinela" o "vigila mi computadora": la cámara vigila sin ventana y se prende una luz roja en el widget.
- Si se sienta alguien que no soy yo: le habla, me deja una notificación y, si tengo asistente externo, le deja un aviso urgente en `Buzón/` para que me avise.
- Se apaga solo cuando me reconoce, cuando le digo "ya llegué" o a las 8 horas.
- Para que me reconozca necesita mi cara registrada (función Caras, opcional).

## (Tu protocolo)
- Copia esta sección, ponle nombre ("Junta", "Arranque del día"…) y escribe los pasos: qué apps abrir, qué páginas, qué decirte.
