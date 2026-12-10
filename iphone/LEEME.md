# Tu asistente desde el iPhone ("Oye Siri, Orión")

Con un Atajo de iPhone le hablas a tu asistente desde el celular, los AirPods o el carro: Siri escucha lo que dices, se lo manda a tu computadora por internet y te lee la respuesta.

```
"Oye Siri, Orión" → dictas → POST https://<tu-tunel>/orion/voz → tu computadora (Claude) → Siri te lee la respuesta
```

## Antes de empezar

- **Tu computadora tiene que estar prendida**, con el asistente corriendo. Si está dormida o apagada, el atajo no contesta.
- **Necesitas un túnel de Cloudflare** que llegue a tu computadora. Es el mismo que se explica en `conector/LEEME.md`, paso 4. Agrega la regla opcional de `/orion/voz` que viene en `conector/cloudflared.ejemplo.yml`. Por ese túnel solo se llega a `/orion/voz`: el servidor rechaza cualquier otra ruta que venga de fuera.
- Si usas la regla del WAF de Cloudflare (paso 5 del conector), deja pasar también `/orion/voz`, y deja apagado el Browser Integrity Check en ese subdominio. Si no, el atajo recibe 403.

## 1. Copia el token

En tu computadora, abre la terminal y corre:

```bash
orion-iphone
```

Copia al portapapeles el encabezado completo (`Bearer <token>`) sin mostrarlo en pantalla, y te recuerda los pasos. El portapapeles se limpia solo a los 3 minutos.

- **Mac:** con el mismo Apple ID en los dos y Handoff prendido, el iPhone lo pega directo (portapapeles universal).
- **Windows:** no hay portapapeles universal con el iPhone. Escríbelo a mano en el campo del atajo. **Nunca** te lo mandes por chat, correo ni notas.

Si el token se ve en algún lado (una captura, un chat), bórralo y reinicia el asistente: se crea uno nuevo, y tienes que volver a pegarlo en el atajo.

## 2. Arma el atajo

En el iPhone, abre la app **Atajos**, toca **+** y ponle de nombre **Orión** (o el nombre de tu asistente; ese nombre es lo que le dices a Siri). Agrega estas acciones en orden:

1. **Dictar texto**
   - Idioma: Español (México)
   - Dejar de escuchar: Después de una pausa
2. **Obtener contenido de URL**
   - URL: `https://<tu-tunel>/orion/voz`
   - Método: **POST**
   - Encabezados: agrega `Authorization` y, en el valor, mantén presionado y elige **Pegar** (es el `Bearer <token>` que copiaste).
   - Cuerpo de la solicitud: **JSON**. Agrega un campo de tipo Texto con la clave `texto` y, en el valor, la variable **Texto dictado**.
3. **Obtener valor del diccionario**
   - Clave: `texto`
4. **Leer texto**
   - Texto: el **Valor del diccionario** del paso anterior.

Prueba: di "Oye Siri, Orión" y pregúntale algo simple, como "¿qué hora es?". La respuesta tarda unos segundos, porque Claude piensa en tu computadora.

## Límites

- **Desde el iPhone no se confirma nada riesgoso.** Si el pedido necesita tu "sí" (borrar algo, mandar un mensaje, gastar dinero), te dice que lo confirmes en la computadora.
- **Tu computadora tiene que estar prendida y conectada a internet.** No hay respaldo en la nube.
- **Una plática a la vez.** Si la computadora está ocupada con otra respuesta, te pide que lo repitas en un momento.
- **Cuenta en tu tope diario** de pláticas por voz, igual que si le hablaras a la computadora.
- **Android no está cubierto.** No hay atajo equivalente probado. Se podría armar algo parecido con apps de automatización que hagan un POST con encabezado, pero no viene en este kit.
