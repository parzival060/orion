# Conector: que otro asistente le pase trabajo a Claude

## Qué es

Un servidor chiquito (Python, sin instalar nada) que deja que **otro asistente tuyo**, uno que vive en el chat (WhatsApp, Telegram o una app en la nube), le pida cosas a **Claude Code en tu computadora**:

- **preguntar_a_claude:** una duda rápida sobre tus notas o proyectos. Solo lee.
- **encargar_a_claude:** un trabajo más largo, como investigar en tu vault, escribir una nota o dejar una propuesta de cambio. Devuelve un id.
- **estado_del_encargo:** cómo va ese trabajo y qué respondió Claude.
- **desplegar_con_claude** (opcional, solo Mac y Linux): un cambio de código con pruebas, commit y deploy en los repos que tú autorices.

Todo queda anotado en `Buzón/` de tu vault. El asistente externo también puede dejar ahí un archivo con `para: claude` y el conector lo atiende solo (ver `Buzón/LEEME.md` de la plantilla del vault).

```
tu asistente externo (en la nube)
   └─> https://<tu-subdominio>/mcp        (túnel de Cloudflare)
         └─> conector en tu compu (127.0.0.1:8787)
               └─> Claude Code, encerrado en tu vault
```

## ¿Lo necesitas?

**No, para usar el asistente de voz.** El asistente de voz funciona sin esto.

Te sirve si ya tienes un asistente en el chat (un bot de WhatsApp, un agente en la nube que acepte conectores MCP personalizados) y quieres que, desde el celular, le pida cosas a Claude con tu vault. Si no tienes uno, sáltate esta carpeta.

Lo que necesitas:
- Tu computadora **prendida y con sesión abierta**. Si se duerme, el asistente externo se queda sin Claude.
- Una cuenta gratis de Cloudflare y **un dominio tuyo** con el DNS en Cloudflare.
- Python 3 (Mac: ya viene con las Command Line Tools; Windows: python.org, marca "Add python.exe to PATH").
- Claude Code instalado y con sesión iniciada (`claude` en la terminal). En Windows usa el instalador nativo (`claude.exe`), no el de npm.

## Qué protege

No lo aflojes sin querer:
- Solo escucha en tu propia computadora (127.0.0.1). Por fuera solo se llega por el túnel.
- Solo acepta `POST /mcp` con `Authorization: Bearer <token>` y desde los nombres de `conector.hosts`. Todo lo demás recibe 404.
- Claude corre sin terminal y sin abrir páginas: solo lee, busca y escribe archivos.
- Lee el vault y las carpetas de `conector.consulta` (solo lectura). Escribe solo en `Proyectos/`, `Áreas/` y `Buzón/`.
- No puede leer `.env`, llaves, tokens ni las notas que marques como privadas en `~/.orion/conector/claude-settings.json`.
- No puede editar las notas de personalidad, protocolos y memoria de tu asistente de voz, porque esas notas le dan órdenes a él.
- Las reglas de autoridad (`Yo/Mi segundo al mando.md`) las lee el servidor y se las pasa a Claude. Claude no las puede editar.
- Límites: 30 peticiones por minuto; 200 preguntas, 60 encargos y 10 deploys al día; 2 a la vez; y un tope diario de gasto estimado.
- **Freno de mano:** si creas un archivo vacío llamado `PAUSA` en `~/.orion/conector/`, todo contesta "en pausa".

## Instalación

### 1. La configuración

En `~/.orion/config.json` (la misma del asistente de voz) agrega o ajusta esto:

```json
"vault": "/Users/ana/Documents/Mi Vault",
"conector": {
  "puerto": 8787,
  "activo": true,
  "hosts": ["<tu-subdominio>.<tu-dominio>"],
  "consulta": ["~/proyectos/mi-app"],
  "deploy": {},
  "dominios": []
}
```

| Clave | Qué es |
|---|---|
| `hosts` | El nombre de tu túnel (paso 4). Sin esto, todo lo que llegue de fuera recibe 404. |
| `consulta` | Carpetas de proyectos que Claude puede **leer**. Nada fiscal ni personal. Puede ir vacía. |
| `deploy` | Opcional, solo Mac y Linux. `{"miapp": "~/proyectos/mi-app"}`: repos donde Claude puede cambiar código, hacer commit y subir a GitHub para que tu CI despliegue. Vacío = la herramienta ni aparece. |
| `dominios` | Opcional, con `deploy`: los dominios a los que Claude puede hacer `curl` para revisar que el deploy quedó bien. |

En Windows la ruta del vault va con diagonales normales: `"C:/Users/ana/Documents/Mi Vault"`.

### 2. El token

No lo tienes que inventar. La primera vez que arranca, el conector crea uno en `~/.orion/conector/token` (en Windows: `C:\Users\<tú>\.orion\conector\token`).

Reglas del token:
- Nunca va en un chat, en una nota del vault ni en una captura.
- Viaja **una sola vez**: de ese archivo al campo de credenciales del conector en tu asistente externo.
- Si se ve en algún lado, bórralo y reinicia el conector: se crea uno nuevo.

### 3. Arrancarlo y probarlo

| | Comando |
|---|---|
| Mac | Doble clic en `Iniciar-Conector.command` |
| Windows | Clic derecho en `Iniciar-Conector.ps1` → Ejecutar con PowerShell |

Prueba:
```bash
curl -i -X POST http://127.0.0.1:8787/mcp
```
En Windows usa `curl.exe`. Debe contestar **404**: sin token no le contesta nada a nadie, y eso es lo correcto.

Si falla:
- **"Address already in use":** el puerto está ocupado. En Mac: `lsof -i :8787`. En Windows: `netstat -ano | findstr 8787`.
- **"Falta vault":** pon la ruta de tu vault en la config.
- **Mira el log:** `~/.orion/conector/server.out`, y en Windows también `server.err`.

### 4. El túnel (dirección fija)

Instala cloudflared:

| | Comando |
|---|---|
| Mac | `brew install cloudflared` |
| Windows | `winget install --id Cloudflare.cloudflared` (luego cierra y abre PowerShell) |

Los pasos son iguales en los dos:

1. `cloudflared tunnel login`: abre el navegador y ahí eliges tu dominio.
2. `cloudflared tunnel create conector`: te da el **ID del túnel** y guarda una credencial `<ID>.json` en la carpeta `.cloudflared` de tu usuario.
3. Copia `cloudflared.ejemplo.yml` a `~/.orion/conector/cloudflared.yml` y llena el ID, la ruta del `.json` y tu subdominio. Usa un subdominio **difícil de adivinar** (12 letras y números al azar), no `claude` ni `mcp`.
4. `cloudflared tunnel route dns conector <tu-subdominio>.<tu-dominio>`
5. Vuelve a correr `Iniciar-Conector`: ahora también levanta el túnel.
6. Borra `cert.pem` de la carpeta `.cloudflared`. Es el permiso de DNS que dejó el paso 1. El túnel sigue funcionando con su `.json`, y tu computadora ya no puede tocar el DNS de tu dominio.

Prueba desde otra red (el celular con datos): `curl -i -X POST https://<tu-subdominio>.<tu-dominio>/mcp` debe contestar **404**.
- **403:** lo bloqueó Cloudflare antes de llegar. Revisa el paso 5.
- **502 o 530:** el túnel está arriba pero el conector no. Revisa el paso 3.

### 5. Reglas en Cloudflare

En el panel de tu dominio:

1. **Apaga el Browser Integrity Check solo en ese subdominio.** Ve a Rules → Configuration Rules y crea una regla: si el hostname es tu subdominio, Browser Integrity Check apagado. Sin esto, tu asistente externo recibe 403 porque no se presenta como navegador.
2. **Deja pasar solo a tu asistente (recomendado).** Ve a Security → WAF → Custom rules y crea una regla que bloquee en ese hostname todo lo que no vaya a `/mcp` o que no venga de la red de tu asistente. Para saber de qué red viene, hazle una llamada desde tu asistente y mira su ASN en Security → Events. Si además usas el atajo del iPhone, deja pasar también `/orion/voz`.

### 6. Conectar tu asistente externo

1. En tu asistente, agrega un **conector MCP personalizado** (cada servicio le pone otro nombre en sus menús).
2. Dirección: `https://<tu-subdominio>.<tu-dominio>/mcp`
3. Autenticación: un encabezado `Authorization` con el valor `Bearer <token>`. Pégalo en el campo de credenciales, copiándolo directo del archivo.
4. Pídele algo simple: "pregúntale a Claude qué notas hay en mi vault".

Si salió bien, tu asistente ve las herramientas del conector y la respuesta llega en 15 a 30 segundos.

### 7. Que arranque solo

- **Mac:** agrega `Iniciar-Conector.command` en Ajustes del Sistema → General → Ítems de inicio.
- **Windows:** presiona Win+R y escribe `shell:startup`. En esa carpeta crea un acceso directo con este destino:
  `powershell -ExecutionPolicy Bypass -WindowStyle Hidden -File "C:\ruta\al\kit\conector\Iniciar-Conector.ps1"`

Para comprobarlo, reinicia sin abrir nada: el `curl` del paso 4 debe seguir contestando 404.

## Pendientes conocidos

- **Windows sin probar en una PC real.** Preguntar y encargar es Python puro y debería funcionar. Si algo falla, avisa.
- **Deploy solo en Mac y Linux.** Usa el sandbox de Claude Code, que en Windows no existe; ahí la herramienta contesta que no se puede.
- **Lo que gasta:** cada pregunta o encargo usa tu plan de Claude, igual que si lo hicieras tú. Los topes diarios están al inicio de `server.py` (`DAILY_CAP`, `USD_CAP`).
