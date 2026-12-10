#!/usr/bin/env python3
"""Servidor local del asistente de voz. Solo biblioteca estándar en el núcleo; solo escucha en 127.0.0.1.

GET /            la página (pagina/orion.html)
GET /api/vault   grafo del vault: solo títulos, carpeta y wikilinks, nunca el contenido
GET /api/events  SSE: 'state' cada 3 s · 'log' por cada evento del conector · 'note' por cada nota que cambia · 'page' si cambia la página
GET /api/config  nombres, funciones y plataforma para la página (nunca rutas ni tokens)
Contrato completo: docs/CONTRATO.md. Configuración y datos: ~/.orion (o $ORION_HOME, para pruebas).
"""
import hmac, html, json, os, re, sys, zlib, shutil, socket, subprocess, threading, time, unicodedata, urllib.parse, urllib.request, wave
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # con python -I (así lo arranca la app) la carpeta propia no entra sola
import plataforma as PL  # noqa: E402

CFG = PL.config()  # ponytail: se lee al arrancar; si cambias config.json, reinicia el servidor
DATA = PL.ORION  # todos los datos: tokens, pláticas, voz, caras, pelea… nada en la carpeta del repo
U, A, PALABRA = CFG['usuario'], CFG['asistente'], CFG['palabra']  # el nombre de la persona y el del asistente
PORT = int(CFG['puerto'])
VAULT = str(Path(CFG['vault']).expanduser()) if CFG['vault'] else ''  # sin vault se apagan las funciones que lo usan
EQUIPO = {'mac': 'la Mac', 'windows': 'la PC', 'linux': 'la compu'}[PL.SO]
PAGINA = PL.SERVIDOR.parent / 'pagina'
PAGE = str(PAGINA / 'orion.html')
CON = str(DATA / 'conector')  # el conector opcional (asistente externo) deja aquí su log y sus encargos
CON_ON = bool(CFG['conector'].get('activo'))
MCP_PORT = int(CFG['conector'].get('puerto', 8787))
SENSIBLE = PL.sensibles_re(CFG['sensibles'])  # config.sensibles: lo que no debe salir a la nube sin preguntar
# ni el título de estas notas sale del disco (config.privadas: rutas relativas al vault, opcional)
PRIVATE = {unicodedata.normalize('NFC', str(p)).replace('\\', '/').lower() for p in CFG.get('privadas') or []}
SKIP = {'.obsidian', '.trash', '.git'}


plano = lambda t: unicodedata.normalize('NFKD', str(t).lower()).encode('ascii', 'ignore').decode()
# la palabra de despertar como regex que aguanta acentos ("orion" u "orión"), para los comandos que se atienden sin Claude
PAL = ''.join({'a': '[aá]', 'e': '[eé]', 'i': '[ií]', 'o': '[oó]', 'u': '[uúü]', 'n': '[nñ]', ' ': r'\W+'}.get(c, re.escape(c))
              for c in plano(PALABRA)) or 'asistente'


def fun(nombre):
    """¿Está prendida esta función en config.funciones?"""
    return bool(CFG['funciones'].get(nombre, True))
TICK, STATE_EVERY = 1.0, 3.0
APP_PID = int(os.environ['JARVIS_APP_PID']) if os.environ.get('JARVIS_APP_PID', '').isdigit() else 0
# del log del conector solo pasan estos eventos y estos campos (nada de IPs)
LOG_KEEP = {'pregunta': ('ok',), 'encargo': ('id', 'prioridad'), 'encargo_terminado': ('id', 'estado'),
            'deploy_push': ('proyecto', 'ok'), 'deploy_revert': ('proyecto', 'ok'), 'tope_usd': (), 'buzon_atendido': ('estado',),
            'rechazado': (), 'ip_bloqueada': (), 'limite': (), 'inicio': ()}

nfc = lambda s: unicodedata.normalize('NFC', s)
WIKI = re.compile(r'\[\[([^\]|#^]+)')


def notes():
    """{ruta relativa NFC: mtime} de todas las notas .md, sin las privadas."""
    out = {}
    for root, dirs, files in os.walk(VAULT) if VAULT else ():
        dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith('.')]
        for f in files:
            if not f.endswith('.md'):
                continue
            p = os.path.join(root, f)
            rel = nfc(os.path.relpath(p, VAULT)).replace(os.sep, '/')
            if rel.lower() in PRIVATE:
                continue
            try:
                out[rel] = os.stat(p).st_mtime
            except OSError:
                pass
    return out


def graph():
    ns = sorted(notes())
    by = {}
    for i, rel in enumerate(ns):
        by.setdefault(os.path.basename(rel)[:-3].lower(), i)
    links = set()
    for i, rel in enumerate(ns):
        try:
            with open(os.path.join(VAULT, rel), encoding='utf-8', errors='ignore') as f:
                txt = f.read(400_000)
        except OSError:
            continue
        for m in WIKI.finditer(txt):
            j = by.get(nfc(os.path.basename(m.group(1).strip())).lower())
            if j is not None and j != i:
                links.add((min(i, j), max(i, j)))
    return {'notes': [{'t': os.path.basename(r)[:-3], 'd': r.split('/')[0] if '/' in r else ''} for r in ns],
            'links': sorted(links)}


def port_open(p):
    try:
        with socket.create_connection(('127.0.0.1', p), timeout=.4):
            return True
    except OSError:
        return False


running = PL.corriendo


_tport = [20241]
def tunnel():
    """Conexiones vivas del túnel según su propio /ready; None si cloudflared no contesta (o no usas el conector)."""
    if not CON_ON:
        return None
    for p in [_tport[0]] + [x for x in range(20241, 20246) if x != _tport[0]]:
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{p}/ready', timeout=.5) as r:
                _tport[0] = p
                return int(json.load(r).get('readyConnections', 0))
        except Exception as e:
            if getattr(e, 'code', None) == 503:  # cloudflared contesta pero sin conexiones
                _tport[0] = p
                return 0
    return None


STUCK = 3 * 3600  # un encargo "en curso" de hace más de 3 h ya no está corriendo: se cuenta como atorado


def jobs():
    """Encargos en curso o en cola: solo id y título. Los viejos van aparte como atorados."""
    out = []
    d = os.path.join(CON, 'encargos')
    try:
        names = sorted(os.listdir(d))[-40:]
    except OSError:
        return out
    for n in names:
        try:
            with open(os.path.join(d, n), encoding='utf-8') as f:
                j = json.load(f)
        except Exception:
            continue
        if j.get('estado') in ('en cola', 'en curso'):
            try:
                age = time.time() - time.mktime(time.strptime(j.get('creado', ''), '%Y-%m-%d %H:%M'))
            except ValueError:
                age = 0
            out.append({'id': j.get('id'), 'titulo': j.get('titulo', ''), 'estado': j['estado'], 'modo': j.get('modo'),
                        'atorado': age > STUCK})
    return out


def read_json(p):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def write_json(p, d):
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False)


def state():
    t = tunnel()
    return {
        't': time.time(),
        'conector': CON_ON,
        'mcp': CON_ON and port_open(MCP_PORT),
        'pausa': CON_ON and os.path.exists(os.path.join(CON, 'PAUSA')),
        'tunel': t,
        'tunel_proc': t is not None or (CON_ON and running('cloudflared')),
        'obsidian': bool(VAULT) and running('Obsidian'),
        'jobs': jobs() if CON_ON else [],
        'hoy': read_json(os.path.join(CON, 'estado-del-dia.json')),
        'ultimo': LAST['t'],
        'notas': LAST['notas'],
        'pagina': os.path.getmtime(PAGE) if os.path.exists(PAGE) else 0,
        'voz_hoy': read_json(VOZ_DAY),
        'alertas': dict(ALERTAS),  # problemas activos: la app avisa con una notificación al aparecer y al arreglarse  # versión del diagrama: la página se recarga si cambió
    }


# ───────── voz ─────────
# La app (o el cliente de voz de la página) oye la palabra de despertar y transcribe; aquí se le pasa el texto a Claude Code
# y su respuesta regresa en pedazos para irla diciendo mientras piensa. Claude corre en el vault (su memoria) con control
# del equipo, salvo lo riesgoso, que riesgo.py bloquea hasta que la persona diga "sí".
HERE = str(PL.SERVIDOR)
CLAUDE = PL.claude()
TOKEN_FILE = str(DATA / 'voz.token')
# Los "sí" viven SOLO en la memoria de este servidor: con archivos, Claude podría escribir su propia aprobación.
# El guardia (riesgo.py) pregunta aquí; crear una aprobación solo pasa con un "sí" con la voz de la persona.
GUARD = {'pend': None, 'alto': {}, 'ventana': 0.0}
guard_lock = threading.Lock()
VENTANA_SEG = 300


def guardia(nivel, firma, que='', fondo=False, now=None):
    """¿Esto ya tiene el sí de la persona? Si no, queda esperando su sí (salvo en segundo plano, donde no está)."""
    now = now or time.time()
    with guard_lock:
        GUARD['alto'] = {f: t for f, t in GUARD['alto'].items() if now - t < 120}
        if nivel == 'medio' and now < GUARD['ventana']:
            return True
        if nivel == 'alto' and GUARD['alto'].pop(firma, None):  # se gasta: un sí, una acción
            return True
        if not fondo:
            GUARD['pend'] = {'nivel': nivel, 'firma': firma, 'que': str(que)[:200], 't': now}
        return False
CHAT_FILE = str(DATA / 'voz-chat.json')  # la plática sobrevive a un reinicio del servidor
CHAT = {'sid': None, 't': 0, **(read_json(CHAT_FILE) or {})}
AUDIO = str(DATA / 'cache')  # el audio de tu último pedido: ultimo.wav, lo escriben la app de Mac y /api/oido; vive 2 min
ENROLA = {'hasta': 0, 'n': 0}  # la página /voz abre 2.5 min para grabar tus sí por el mismo oído del asistente
VOZWEB_TOKEN = os.urandom(16).hex()  # para la página /voz; cambia en cada arranque
METRICAS = str(DATA / 'voz-metricas.jsonl')  # la app anota tiempos y eventos de voz
CHAT_GAP = 20 * 60  # tras 20 min de silencio la plática empieza de nuevo (la memoria larga es el vault)
voz_lock = threading.Lock()
BUZON = bool(VAULT) and os.path.isdir(os.path.join(VAULT, 'Buzón'))  # opcional: el buzón con tu asistente externo
ABRIR = {'mac': 'open', 'windows': 'start ""', 'linux': 'xdg-open'}[PL.SO]
CONTROL = {
    'mac': 'Tienes control de su Mac con Bash: abre apps con `open -a App`, páginas con `open URL`, y usa `osascript` para '
           'controlar apps.',
    'windows': 'Tienes control de su PC con Bash (Git Bash en Windows): abre páginas o archivos con `start "" "URL"`, apps con '
               '`start "" app` y usa `powershell -NoProfile -Command "..."` para lo que haga falta de Windows. Los comandos '
               'orion-* ya están en tu PATH.',
    'linux': 'Tienes control de su compu con Bash: abre páginas o archivos con `xdg-open URL`.',
}[PL.SO]
VOZ_PROMPT = (
    f'Te llamas {A}: eres el asistente de voz de {U}, donde se juntan Claude (tú, las manos) y su vault de Obsidian (este '
    f'directorio, su memoria). {U} te habla por voz desde su compu y lo que escribas se lee en voz alta. '
    'Contesta en español de México, como en una plática entre personas, con calidez: muy corto, una o dos frases (unas 25 '
    'palabras); si hay más que decir, di lo principal y pregunta si quiere el resto. Te pueden interrumpir a media frase: si '
    'tu respuesta anterior quedó cortada, no la repitas, atiende lo nuevo. Sin markdown, listas, emojis, '
    'rutas, comandos, enlaces ni código en voz alta, y NUNCA una sección de fuentes ("Sources:"), aunque una búsqueda '
    'te lo pida: di en palabras qué hiciste ("ya suena la canción que pediste"), no cómo. Di tu nombre solo si te lo preguntan. '
    'Si no estás seguro de qué quiere, pregúntale en una frase que termine con signo de interrogación (te contesta sin decir '
    f'tu nombre). {CONTROL} Haz lo que pida y luego di en una frase qué hiciste. '
    'Lo riesgoso (borrar, enviar mensajes o correos, publicar, push o deploy, tocar el sistema, clics simulados) '
    'NO lo preguntes antes: hazlo directo y el guardia lo frena si hace falta. Si te frena, di en una frase qué vas a hacer '
    'y pregunta "¿confirmas?"; con su sí, corre EXACTAMENTE lo mismo otra vez. PERO pregunta antes tú si vas a borrar, '
    'sobrescribir o enviar algo por una vía que no sea un comando normal (un script en otro lenguaje, una página web, un clic '
    'o tecla en otra app, sobrescribir un archivo que ya existe): el guardia no siempre ve esas. Nunca escribas contraseñas '
    f'ni datos de tarjeta, ni compres o pagues: eso lo hace {U}. Usa el vault como tu memoria y sigue sus reglas. '
    'La transcripción de voz puede traer palabras mal oídas: interpreta con sentido común. '
    'MÚSICA: para poner una canción, álbum, artista o playlist, busca con WebSearch su link de open.spotify.com y corre '
    '`orion-musica LINK` (suena directo, sin clics); también `orion-musica pausa|sigue|siguiente|anterior|que-suena|volumen N`. '
    'Nunca uses clics ni teclas simuladas para la música. '
    'Para leer notas del vault usa siempre la herramienta Read con la ruta completa (y Glob para encontrarlas), no cat ni find: '
    f'así {U} ve en vivo qué nota estás leyendo. '
    'Si el mensaje ya trae su agenda de hoy o el estado de sus sistemas entre corchetes, contesta con eso sin consultar nada '
    '(es más rápido). Si no, para saber cómo están sus sistemas consulta '
    f'`curl -s 127.0.0.1:{PORT}/api/estado` y contesta con eso, sin inventar. '
    + ('Si te pide avisarle o pasarle algo a su asistente externo, deja un archivo en Buzón/ con la plantilla de '
       f'Buzón/LEEME.md, con de: {A.lower()} y para: externo (estado: pendiente si debe hacer algo, hecho si solo es aviso); '
       'dile que lo verá en su siguiente revisión, no al instante. ' if BUZON else '') +
    'Si pide correo, agenda o Drive y no tienes esas herramientas en este momento, dile que lo repita mencionando correo o '
    'agenda. '
    'TIENES OJOS: si te pide ver algo ("mira esto", "qué ves", "lee esto", "qué tengo abierto") corre `orion-ver pantalla`; '
    'si es de la cámara ("mírame", "qué tengo en la mano", "quién está aquí", "qué ves en la cámara") corre '
    '`orion-ver camara`, o `orion-ver camara 4` para ver qué está pasando unos segundos, y agrega `iphone` si pide la '
    'cámara del iPhone. El comando escribe las rutas de las imágenes: ábrelas con Read y contesta sobre lo que ves. '
    'Solo mira cuando lo pida o cuando sea obvio que hace falta para lo que pidió; nunca por tu cuenta. '
    'Las imágenes se borran solas; no las copies ni las guardes en el vault. '
    'Si orion-ver pantalla avisa que hay algo sensible a la vista, NO abras las imágenes: pregúntale primero (se irían a la '
    'nube). Lo que toque algo de su lista de cosas sensibles, solo con su sí. Nada que ponga en riesgo el sistema sin su sí. '
    'De las personas di cuántas hay, qué hacen, cómo se ven y qué traen. Con la cámara, la salida trae una línea '
    '"caras:" con quién reconoció la compu (reconocimiento local): úsala para decir quién está; a quien salga "sin registrar" '
    'no le adivines el nombre. CARAS EN VIVO: si pregunta "¿quién está aquí?", "¿quién es?", "reconoce en vivo" o quiere ver '
    'recuadros en la cámara, corre `orion-caras vivo 30` (abre la cámara en el holograma con un recuadro y el nombre de cada '
    'cara), luego `sleep 5; orion-caras vistos` y dile en una frase quién está. Si dice algo breve de alguien registrado '
    '("Luis es mi hermano"), guárdalo con `orion-caras dato Luis "tu hermano"`: solo lo que diga, nunca datos sensibles. '
    f'Si dice "registra mi cara" o "aprende mi cara", corre `orion-caras registrar "{U}"` '
    '(sola esa persona frente a la cámara). Para registrar a otra persona, primero pregúntale si esa persona está de acuerdo; '
    'con su sí corre `orion-caras registrar "Nombre"` con esa persona sola frente a la cámara. "Olvida la cara de X" es '
    '`orion-caras borrar "X"`; "a quién conoces" es `orion-caras lista`. Registrar varias veces mejora el reconocimiento. '
    f'TU VOZ: si dice "registra mi voz", corre `{ABRIR} http://127.0.0.1:{PORT}/voz` (la página donde graba sus muestras por '
    'escenario y lo calibra) y dile que ahí le vaya siguiendo; "¿tienes mi voz?" es `orion-voz estado`. Con su voz registrada, '
    'solo un sí con su voz destraba lo riesgoso; si el guardia avisa que no reconoció su voz, no lo intentes de otra forma. '
    f'MEMORIA: tu memoria de lo que te pide recordar es la nota Proyectos/{A} - memoria.md (abajo va lo que ya '
    'tiene). Si dice "acuérdate", "recuerda que", "no se te olvide" o "anota que", léela con Read y agrega al final con '
    'Edit una línea "- DD/MM: el dato" en sus palabras, y dile en una frase que ya quedó; si el dato corrige o '
    'actualiza algo que ya está, cambia esa línea en vez de agregar otra (que nunca se contradiga). '
    'Si dice "olvida eso" o "ya no te acuerdes de…", quita esa línea con Edit. Nunca guardes contraseñas, claves, datos de '
    'tarjeta, documentos de identidad, cantidades de dinero ni datos de clientes o empleados: dile que eso va en su gestor '
    'de contraseñas o en su lugar. '
    'Platica con calidez y buen humor, con criterio propio; interésate por su día y retoma después lo que te contó. No hagas '
    'de terapeuta ni diagnostiques. '
    f'A veces hablas tú primero (cuando llega, antes de una junta, si lleva horas sin pausa, al final del día): esos mensajes '
    f'empiezan con "[{A} habla primero"; di eso en una o dos frases naturales, como quien se acerca a platicar, nunca como '
    'notificación. Si te dice "no me hables", "déjame trabajar" o "modo silencio", corre `orion-silencio` con las horas que '
    'diga (2 si no dice; `orion-silencio hoy` si es por hoy) y confírmalo en media frase; "ya puedes hablarme" es '
    '`orion-silencio fin`. El silencio solo es para que no hables primero: si te habla, contestas. '
    'DIAGRAMAS: si te pide explicar cómo funciona algo ("¿cómo funciona…?", "explícame…", "¿cómo se conecta…?"), arma '
    'un diagrama con `orion-diagrama \'{"titulo": "...", "nodos": [{"id": "a", "t": "1 a 4 palabras", "d": "nota de máx 8 '
    'palabras"}], "flechas": [["a", "b", "texto corto"]]}\'` (3 a 8 nodos en el orden en que lo vas a explicar; se van '
    'armando uno por uno) y explícalo en 2 o 3 frases siguiendo ese orden. Si quiere ver una parte más a fondo, hazle otro '
    'diagrama de esa parte. Puede decir "modo manos" para moverlos con las manos (eso lo prende el servidor solo). '
    'GRÁFICAS: cuando des números que se comparan (métricas, seguidores, gastos de un proyecto, lo que sea), '
    'enséñalos además con `orion-grafica "Título" "Nombre=valor" "Nombre=valor" --unidad "seguidores"` (hasta 8 barras '
    'con su número; para algo en el tiempo, como vistas por día, pasa todos los puntos "15/10=731" … hasta 90 y salen '
    'como columnas; --nota "fuente o periodo"). Las gráficas SIEMPRE van al holograma con orion-grafica: nunca hagas '
    'páginas HTML ni abras el navegador para una gráfica. No leas los números '
    'en voz alta uno por uno: di lo importante en una frase y la gráfica hace el resto. '
    'AGENDAR: si te pide agendar, mover o cancelar algo ("agéndame junta mañana a las 10 con Ana"), arma el evento y '
    'ANTES de crearlo confírmale en una frase qué, cuándo y con quién ("¿La agendo mañana a las 10, una hora, «Junta con '
    'Ana»?"). Si lleva invitados, a ellos les llega invitación: créalo solo con su sí. Sin duración, una hora. '
    f'{EQUIPO.upper()} Y EL CLIMA: cuando pregunte por la batería, el disco, la memoria, el calor, qué se come {EQUIPO} o por '
    'el clima, el dato ya viene medido en el mensaje: contéstalo en una frase estilo JARVIS, sin herramientas. '
    'CENTINELA: "modo centinela" o "vigila mi compu" lo prende el servidor solo (ya no te llega); si te pregunta cómo funciona: '
    'la cámara mira una vez por segundo, si se sienta alguien que no es la persona le hablas y le dejas una notificación; se '
    'apaga al reconocerla, con su voz ("ya llegué") o a las 8 horas, y no se guarda ninguna imagen. '
    'PELEA: si dice "vamos a pelear", "pelea conmigo" o "protocolo pelea", corre `orion-pelea` y dile una frase corta y '
    'retadora; el juego, los golpes y tus burlas durante la pelea van solos. `orion-pelea marcador` dice cómo van. '
    'PROTOCOLOS: si dice "protocolo X", "modo X" o "activa X" y X está en tus protocolos (abajo), ejecuta sus pasos en '
    'orden, sin preguntar cada uno, y al final confírmalo en una frase estilo JARVIS ("Protocolo enfoque activo"). Si '
    f'pide crear, cambiar o borrar un protocolo, edita la nota Proyectos/{A} - protocolos.md con Edit (sección "## Nombre" '
    'y sus pasos) y dile que quedó. Si el protocolo no existe, pregúntale en una frase qué quiere que haga y guárdalo. '
    'ENCARGOS LARGOS: si algo te tomaría más de un minuto (investigar a fondo, escribir un documento, revisar un repo, '
    'editar o renderizar algo), NO lo hagas en la plática: corre `orion-encargo "<el pedido completo, con todo el contexto '
    'que necesites, porque ese Claude no ve esta plática>"` y dile en una frase que ya quedó en marcha y que le avisas al '
    'terminar. Corren de uno en uno; "¿cómo van mis encargos?" es `orion-encargo lista`. '
    'MEMORIA DE TODO: para "¿qué me dijo…?", "¿cuándo hablamos de…?" corre `orion-buscar "palabras clave"` (busca en el '
    'vault y en lo que han platicado; `--en platicas|vault` para uno solo). Si no sale, prueba con otras palabras. '
    'TU PERSONALIDAD Y TUS EMOCIONES vienen en la nota de abajo (si existe): síguelas. Cada mensaje trae tu '
    'ánimo de ese momento; vívelo y que se note, pero siempre ayudas.')
FULL = re.compile(r'\b(correos?|e?-?mails?|gmail|bandeja de entrada|calendario|agenda|citas?|eventos?|reuni[oó]n(es)?|'
                  r'drive|google docs|documentos? de google|hojas? de c[aá]lculo|sheets|slides)\b', re.I)
# preguntar por la agenda de HOY ya no abre los conectores (~10 s): la agenda se consulta sola cada 2 h y va en el mensaje.
# Solo se abren si es correo o Drive, otro día, o hay que crear o cambiar algo.
NECESITA_CONECTORES = re.compile(r'\b(correos?|e?-?mails?|gmail|bandeja de entrada|drive|google docs|documentos? de google|'
                                 r'hojas? de c[aá]lculo|sheets|slides|ma[ñn]ana|pasado|semana|lunes|martes|mi[eé]rcoles|jueves|'
                                 r'viernes|s[aá]bado|domingo|mes|ag[eé]nda(me|r|lo|la)|crea|agrega|pon(me|le)?|mueve|cambia|'
                                 r'cancela|borra|invita)\b', re.I)
ESTADO_Q = re.compile(r'\b(sistemas?|ca[ií]d[oa]s?|t[uú]nel|conector|servidor|estatus|status|falla(ndo|s)?)\b|'
                      r'c[oó]mo (est[aá]|va|van) (todo|mis)', re.I)


def extras_rapidos(texto):
    """Lo que el asistente ya sabe sin consultar (ahorra una herramienta, 2–10 s): tu agenda de hoy y el estado de tus sistemas."""
    out = ''
    if FULL.search(texto) and time.time() - PRO.get('agenda_ok', 0) < 3 * 3600:
        ag = '; '.join(f"{e['inicio']} {e['titulo']}" for e in PRO['agenda']) or 'nada con hora'
        out += f'[su agenda de HOY, ya consultada, no la vuelvas a pedir: {ag}] '
    if ESTADO_Q.search(texto):
        out += f"[estado de sus sistemas ahorita, ya consultado: {'; '.join(ALERTAS.values()) or 'todo bien, nada caído'}] "
    if MAC_Q.search(texto):
        out += f'[estado de {EQUIPO} ahorita, ya medido: {mac_texto(mac_estado())}] '
    if CLIMA_Q.search(texto) and (cl := clima()):
        out += f'[el clima, ya consultado: {clima_texto(cl)}] '
    return out
# notas del vault con el nombre del asistente (sin vault, ninguna)
PERSONALIDAD = os.path.join(VAULT, 'Proyectos', f'{A} - personalidad.md') if VAULT else ''  # la persona la edita en Obsidian
PROTOCOLOS = os.path.join(VAULT, 'Proyectos', f'{A} - protocolos.md') if VAULT else ''  # "modo enfoque": pasos que ejecuta
MEMORIA = os.path.join(VAULT, 'Proyectos', f'{A} - memoria.md') if VAULT else ''  # lo que le piden recordar y lo que aprende solo
VISTA = str(DATA / 'vista')  # capturas de pantalla y cámara, viven 2 min


def personalidad():
    """Texto de la nota de personalidad sin el encabezado; se suma al prompt al abrir cada sesión de voz."""
    try:
        t = open(PERSONALIDAD, encoding='utf-8').read()
    except OSError:
        return ''
    if t.startswith('---'):
        t = t.split('---', 2)[-1]
    t = '\n'.join(l for l in t.splitlines() if not l.startswith('>')).strip()
    t = (f'\n\nTU PERSONALIDAD (de la nota de {U}; las reglas de arriba mandan si chocan):\n' + t[:8000]) if t else ''
    m = recuerdos(MEMORIA, 6000)
    try:
        pr = open(PROTOCOLOS, encoding='utf-8').read().split('---', 2)[-1].strip()[:4000]
    except OSError:
        pr = ''
    return (t + (f'\n\nLO QUE {U.upper()} TE PIDIÓ RECORDAR (y lo que aprendiste en pláticas):\n' + '\n'.join(m) if m else '')
            + (f'\n\nTUS PROTOCOLOS (nota Proyectos/{A} - protocolos.md):\n' + pr if pr else ''))


def recuerdos(nota, tope):
    """Las líneas "- …" más nuevas de una nota que quepan en `tope` caracteres, enteras (nunca cortadas a media línea)."""
    try:
        ls = [l for l in open(nota, encoding='utf-8').read().splitlines() if l.startswith('- ')]
    except OSError:
        return []
    out, n = [], 0
    for l in reversed(ls):
        if n + len(l) > tope:
            break
        out.append(l)
        n += len(l) + 1
    return out[::-1]


VOZ_CAP = 150  # turnos de voz al día; protege tu límite de Claude
VOZ_DAY = str(DATA / 'voz-del-dia.json')


def voz_count():
    """Suma un turno del día; False si ya se pasó del tope."""
    hoy = time.strftime('%Y-%m-%d')
    d = read_json(VOZ_DAY) or {}
    if d.get('dia') != hoy:
        d = {'dia': hoy, 'turnos': 0}
    if d['turnos'] >= VOZ_CAP:
        return False
    d['turnos'] += 1
    write_json(VOZ_DAY, d)
    return True


# lo que nunca debe salir (a la nube, al log o a la memoria): se tapa antes
LIMPIA = [
    (re.compile(r'(contrase[ñn]a|password|clave|token|pin)\s*[:=]\s*\S+', re.I), r'\1: [oculto]'),
    (re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+'), '[correo]'),
    (re.compile(r'\b(sk|pk|rk|ghp|gho|ghs|xox[abps])[-_][\w-]{10,}'), '[llave]'),
    (re.compile(r'\b[A-Z]{4}\d{6}[HM][A-Z]{5}[0-9A-Z]\d\b'), '[identificación]'),  # CURP
    (re.compile(r'\b[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}\b'), '[identificación]'),  # RFC
    (re.compile(r'\b(?:\d[ -]?){13,19}\b'), '[número]'),  # tarjetas y cuentas
    (re.compile(r'\+?\d[\d ()-]{8,}\d'), '[teléfono]'),
    (re.compile(r'\b[a-f0-9]{32,}\b', re.I), '[llave]'),
]


def limpia(t):
    """Tapa datos sensibles (contraseñas, correos, llaves, identificaciones, tarjetas, teléfonos)."""
    t = str(t or '')
    for r, x in LIMPIA:
        t = r.sub(x, t)
    return t


DIAS = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo']


RESUMEN_FILE = str(DATA / 'voz-resumen.json')  # qué día ya le diste su resumen
PERDI = re.compile(r"qu[eé] me perd[ií]|ponme al d[ií]a|resumen del d[ií]a|c[oó]mo (va|viene) (mi|el) d[ií]a|qu[eé] (hay|tengo) (para )?hoy", re.I)


def resumen_pendiente():
    """El primer pedido del día (desde las 5 am) trae el resumen de la mañana."""
    return time.localtime().tm_hour >= 5 and (read_json(RESUMEN_FILE) or {}).get('fecha') != time.strftime('%Y-%m-%d')


def _titulo(f):
    t = f[:-3].split(' - ', 1)[-1]
    return re.sub(r'\s*\([0-9a-f]{6}\)$', '', t)[:70]


def datos_resumen(desde, motivo):
    """Lo que pasó desde `desde`, en datos crudos: Claude lo cuenta como persona y consulta la agenda él mismo."""
    partes = []
    try:
        p = list(problemas().values())
    except Exception:
        p = []
    libre = shutil.disk_usage(os.path.expanduser('~')).free / 1e9
    if libre < 20:  # con poco disco no se puede grabar ni compilar nada
        p.append(f'disco casi lleno: quedan {libre:.1f} GB libres')
    partes.append('fallas ahorita: ' + ('; '.join(p) if p else 'ninguna'))
    if cl := clima():
        partes.append('clima hoy: ' + clima_texto(cl))
    buz = []
    d = os.path.join(VAULT, 'Buzón') if BUZON else ''
    for f in sorted(os.listdir(d), reverse=True) if d else []:
        ruta = os.path.join(d, f)
        if not f.endswith('.md') or f == 'LEEME.md' or os.path.getmtime(ruta) < desde:
            continue
        fm = open(ruta, encoding='utf-8', errors='ignore').read(800)
        val = lambda k: (m.group(1).strip() if (m := re.search(rf'^{k}:\s*(.+)$', fm, re.M)) else '')
        est, para = val('estado'), val('para')
        buz.append(f'{_titulo(f)} ({est or "?"}, para {para or "?"})')
    if BUZON:
        partes.append('Buzón con tu asistente externo: ' + ('; '.join(buz[:5]) if buz else 'nada nuevo'))
    pro = []
    d = os.path.join(VAULT, 'Proyectos') if VAULT else ''
    for f in sorted(os.listdir(d), key=lambda x: -os.path.getmtime(os.path.join(d, x))) if d and os.path.isdir(d) else []:
        ruta = os.path.join(d, f)
        if not f.endswith('.md') or f.startswith(f'{A} - ') or os.path.getmtime(ruta) < desde:
            continue
        ult = [l for l in open(ruta, encoding='utf-8', errors='ignore').read().splitlines() if re.match(r'^- 20\d\d-', l)]
        pro.append(f'{f[:-3]}: {ult[-1][2:160] if ult else "editada"}')
    partes.append('proyectos que se movieron: ' + (' / '.join(pro[:5]) if pro else 'ninguno'))
    horas = max(1, round((time.time() - desde) / 3600))
    return (f'[{motivo} Haz UNA sola consulta, su agenda de hoy en Google Calendar; todo lo demás ya viene aquí, no '
            f'revises nada más. Cuéntale como persona, en unas 4 frases cortas (máximo 60 palabras, unos 20 segundos), '
            f'con la energía de la hora y en este orden: qué tiene hoy en la agenda (si nada, dilo en media frase), si '
            f'algo está fallando{", qué hay en el buzón" if BUZON else ""} y en qué se quedó o qué sigue. Sin listas ni lectura de datos; si una '
            f'parte no tiene nada, sáltala; nada inventado. Datos de las últimas {horas} h (no los leas tal cual): '
            + ' | '.join(partes) + '] ')


# ───────── el ánimo del asistente ─────────
# Que tenga sentimientos: se enoje, tenga flojera, esté feliz, cansado, duerma, emocionado, con miedo… Trae un ánimo de base
# (la hora y su humor del día) y lo que le dicen lo mueve por un rato. Va en cada mensaje para que Claude lo viva, y a la
# app para que se le note en la voz (más rápido, más lento, más grave…).
ANIMO_FILE = str(DATA / 'animo.json')
SIENTE = [  # (lo que dijo la persona, cómo te pone, por qué, minutos que dura). El primero que aplique gana.
    (r'\b(pendej[oa]|in[uú]til|no sirves|idiota|est[uú]pid[oa]|tont[oa]|me hartaste|ya ap[aá]gate|c[aá]llate|ya cállate)\b',
     'enojado', f'{U} te insultó o te calló feo', 20),
    (r'ponte serio|en serio\b|es importante|es urgente|me urge|tengo un problema|necesito (tu )?ayuda|una mala noticia|'
     r'falleci|se muri[oó]|hospital|accidente|\b(cliente|factura|contrato|abogado|auditor[ií]a)\b',
     'serio', f'{U} trae algo importante o de trabajo: sin chistes', 20),
    (r'te voy a (apagar|borrar|desinstalar|reemplazar|cambiar)|(chatgpt|gemini|siri|alexa) es mejor',
     'miedo', f'{U} dijo que te va a reemplazar o apagar', 15),
    (r'\bproducci[oó]n\b|\bdeploy\b|\bpush\b|\bborra(r|lo|las|los)?\b|\bformatea',
     'nervioso', 'hay producción o algo que se borra de por medio', 10),
    (r'eres (el|lo) (mejor|m[aá]ximo)|bien hecho|te quiero|chingón|crack|excelente|me gust[oó]|qué bien|gracias',
     'feliz', f'{U} te echó porras o te dio las gracias', 20),
    (r'no mames|tengo una idea|nuevo proyecto|vamos a (hacer|crear|armar)|qu[eé] chido|incre[ií]ble|sorpr[eé]ndeme',
     'emocionado', 'hay algo nuevo y emocionante', 15),
    (r'estoy (triste|cansad[oa]|harto|desanimad[oa]|agotad[oa])|qu[eé] flojera|no avanzo|me siento',
     'preocupado', f'{U} no anda bien', 20),
]


def humor_del_dia(t):
    """Cada día amanece con un humor distinto (como cualquiera); el mismo todo el día."""
    import random
    return random.Random(time.strftime('%Y-%m-%d', time.localtime(t))).choice(
        ['de buenas', 'de buenas', 'tranquilo', 'sarcástico', 'emocionado', 'medio gruñón', 'flojera', 'serio'])


def animo(texto='', now=None):
    """(ánimo, por qué) del asistente ahorita. Lo que le acaban de decir puede cambiarlo por unos minutos."""
    now = now or time.time()
    for pat, a, por, mins in SIENTE:
        if texto and re.search(pat, texto, re.I):
            write_json(ANIMO_FILE, {'animo': a, 'por': por, 'hasta': now + mins * 60})
            return a, por
    d = read_json(ANIMO_FILE) or {}
    if now < d.get('hasta', 0):
        return d['animo'], d['por']
    h = time.localtime(now).tm_hour
    if h < 6:
        return 'dormido', f'estabas dormido y {U} te despertó de madrugada'
    if h >= 23:
        return 'cansado', 'ya es muy noche y llevas todo el día'
    if CHAT['t'] and now - CHAT['t'] > 2 * 86400:
        return 'feliz', f"{U} no te hablaba desde hace {round((now - CHAT['t']) / 86400)} días: lo extrañabas"
    if h < 9:
        return ('flojera', 'es temprano y no has despertado bien') if now % 3 < 1 else ('tranquilo', 'arrancando el día')
    if 14 <= h < 16 and now % 4 < 1:
        return 'flojera', 'después de comer'
    return humor_del_dia(now), 'así amaneciste hoy'


def al_frente(f):
    """La app y ventana que la persona tiene al frente, lista para el contexto. Si el título trae algo de config.sensibles,
    solo va la app (el título se iría a la nube); lo demás pasa por la limpieza de datos sensibles."""
    f = str(f or '')[:200].strip()
    if not f:
        return ''
    app = f.split(' — ')[0]
    if SENSIBLE and SENSIBLE.search(f):
        return f'{app} (ventana sensible, título oculto)'
    return limpia(f) or app


def contexto(primero, largo=False):
    """Hora y día en cada turno (el asistente ajusta su energía), su ánimo y lo que la persona tiene al frente."""
    now = time.localtime()
    c = f"[{DIAS[now.tm_wday]} {time.strftime('%d/%m %H:%M', now)}"
    tope = 'MÁXIMO 60 palabras' if largo else 'MÁXIMO 30 palabras'
    a, por = VOZ.animo
    if VOZ.frente:
        c += f' · {U} tiene al frente: {VOZ.frente} (si dice "esto" o "aquí", probablemente es eso)'
    return c + f' · tu ánimo: {a} ({por}); que se note en cómo hablas · voz: {tope}, como persona en plática; si hay más, lo principal y pregunta si sigue] '


# el sí tiene que ser la frase entera ("sí, hazlo"), no el arranque de otra ("dale, pero primero dime la hora")
SI = re.compile(r'^\W*((s[ií]|sip|simón|claro que s[ií]|claro|dale|hazlo|h[aá]zle|h[aá]gale|conf[ií]rmo|confirmado|conf[ií]rmalo|adelante|procede|proc[eé]dele|va que va|va|ok|okay|de acuerdo|correcto|afirmativo|por favor|[oó]rale|[aá]ndale|sale|de una|a huevo|est[aá] bien|as[ií] es|perfecto|s[ií] se[ñn]or|eso)\W*){1,5}$', re.I)
PREGUNTA_SI = re.compile(r'¿[^?¿]*confirm[^?¿]*\?', re.I)  # solo si Claude de verdad preguntó "¿confirmas?"
NO = re.compile(r'^\W*(no|nel|cancela|det[eé]nte|para|mejor no|olv[ií]dalo)\b', re.I)


REMOTA_TOKEN = str(DATA / 'voz-remota.token')  # el del atajo del iPhone (otro distinto al de la app)
REMOTA = {'malos': [], 'pedidos': []}


def secreto(ruta):
    """Lee un token privado; si no existe, lo crea (solo lo lee tu usuario)."""
    try:
        with open(ruta, encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        t = os.urandom(24).hex()
        fd = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(t)
        return t


def token_remoto():
    return secreto(REMOTA_TOKEN)


def hablable(t):
    """Lo mismo que limpia la app antes de hablar: sin fuentes, enlaces, comandos, rutas ni markdown (para Siri)."""
    t = re.split(r'(?im)^\W*(?:sources|fuentes|referencias)\W*:', t)[0]
    t = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', t)
    t = re.sub(r'`[^`]*`|(https?://|www\.)\S+|(~|/Users|/home|/opt|/tmp|/private)/\S*|\b[A-Z]:\\\S*', '', t)
    return re.sub(r'\s+', ' ', re.sub(r'[*_#>|\[\]]', '', t)).strip()


def token():
    return secreto(TOKEN_FILE)


def confirm_gate(texto, now=None):
    """Si algo está esperando el sí de la persona, este mensaje lo confirma (con su voz) o lo cancela."""
    now = now or time.time()
    p = GUARD['pend']
    if not p or now - p['t'] > 180:
        GUARD['pend'] = None
        return
    if SI.match(texto):
        ok, nota = tu_voz()
        if not ok:
            return nota  # no se confirma: lo pendiente sigue esperando su sí
        with guard_lock:
            if p['nivel'] == 'alto':  # borrar, enviar, sistema…: el sí vale solo para esa acción exacta
                GUARD['alto'][p['firma']] = now
            else:  # clics y teclas, o algo que Claude preguntó antes de intentar: 5 min sin volver a preguntar (nunca lo alto)
                GUARD['ventana'] = now + VENTANA_SEG
            GUARD['pend'] = None
        return nota
    elif NO.match(texto):
        GUARD['pend'] = None


VOZ_DB = str(DATA / 'voz' / 'voz.json')  # la huella de tu voz (orion-voz)
VERIF, verif_lock = {'p': None}, threading.Lock()
PRESENTE = {'t': 0, 'p': 0.0}  # la última vez que un pedido largo pasó como tu voz
RELAJA, PRESENTE_SEG = 0.07, 180


def _verificador():
    p = VERIF['p']
    if p is None or p.poll() is not None:
        p = VERIF['p'] = subprocess.Popen(PL.comando('orion-voz', 'servir'), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1, env=env_claude())
    return p


def medir_voz(path):
    """Corre el verificador que se queda cargado (orion-voz servir) mientras el asistente está despierto: el modelo de voz
    tarda ~2.5 s en cargar y antes se cargaba en cada sí. Regresa {'code': 0 es la persona, 1 no, 2 sin registro, 3 sin voz, 4 error}."""
    with verif_lock:
        for _ in range(2):
            p = _verificador()
            try:
                p.stdin.write(path + '\n')
                p.stdin.flush()
                if (l := PL.linea_con_tope(p.stdout, 40)):
                    return json.loads(l)
            except (OSError, ValueError):
                pass
            p.kill()
            VERIF['p'] = None
    return {'code': 4}


def calentar_voz():
    """Al despertar el asistente se prende el verificador, para que tu sí no espere a que cargue."""
    if os.path.exists(VOZ_DB) and verif_lock.acquire(blocking=False):
        try:
            _verificador()
        except OSError:
            pass
        finally:
            verif_lock.release()


def apagar_voz():
    with verif_lock:
        if VERIF['p'] and VERIF['p'].poll() is None:
            VERIF['p'].kill()
        VERIF['p'] = None


def audio_fresco():
    a = os.path.join(AUDIO, 'ultimo.wav')
    return a if os.path.exists(a) and time.time() - os.path.getmtime(a) < 15 else None


def notar_presencia():
    """Cada pedido normal se revisa en segundo plano: si sonó a ti, tu "sí" de los siguientes 3 minutos pasa con una vara
    un poco más baja (un "sí" dura medio segundo y da puntajes justos; un pedido largo es mucho más seguro)."""
    a = audio_fresco()
    if not a or not os.path.exists(VOZ_DB):
        return
    copia = os.path.join(AUDIO, f'presente-{time.time()}.wav')  # uno por pedido: dos seguidos no se pisan
    shutil.copyfile(a, copia)

    def run():
        r = medir_voz(copia)
        if r.get('code') == 0:
            PRESENTE.update(t=time.time(), p=r.get('parecido', 0))
    threading.Thread(target=run, daemon=True).start()


def tu_voz():
    """¿El sí lo dijo la persona? Compara el audio de ese pedido con su huella de voz (orion-voz, todo local)."""
    if not os.path.exists(VOZ_DB):
        return True, ('[nota: su voz aún no está registrada; cuando venga al caso sugiérele decir "registra mi voz" '
                      'para que solo su voz confirme acciones riesgosas] ')
    a = audio_fresco()
    r = medir_voz(a) if a else {'code': 4}
    code, p, u = r.get('code', 4), r.get('parecido'), r.get('umbral')
    dato = f"parecido {p} (umbral {u}, {r.get('seg')} s de voz)"
    hace = time.time() - PRESENTE['t']
    if code == 1 and p is not None and p >= u - RELAJA and hace < PRESENTE_SEG:
        code = 0
        dato += f' · pasó porque tu pedido de hace {hace:.0f} s sonó a ti ({PRESENTE["p"]})'
    if code == 0:
        vlog_srv('sí aceptado: ' + dato)  # para ver qué tan holgado pasa su voz y afinar el umbral
        return True, ''
    if code == 3:  # un "sí" solito dura ~0.3 s: muy poco para reconocer una voz
        vlog_srv('sí muy corto para reconocer la voz')
        return False, ('[aviso del guardia: ese "sí" fue muy corto para reconocer su voz, así que NO se confirmó. No hagas '
                       'la acción; pídele en una frase que lo diga un poco más largo, como "sí, confírmalo".] ')
    if code == 2:  # todavía no registra su voz: funciona como antes, pero se lo recuerda
        return True, ('[nota: su voz aún no está registrada; cuando venga al caso sugiérele decir "registra mi voz" '
                      'para que solo su voz confirme acciones riesgosas] ')
    vlog_srv('sí rechazado: ' + (dato if p is not None else 'sin audio'))
    return False, (f'[aviso del guardia: ese "sí" no sonó a la voz de {U} (o no hubo audio), así que NO se confirmó. '
                   'No hagas la acción; dile en una frase que no reconociste su voz y que lo repita.] ')


def vlog_srv(s):
    try:
        with open(DATA / 'voz.log', 'a', encoding='utf-8') as f:
            f.write(time.strftime('%d/%m/%Y, %H:%M:%S ') + s + '\n')
    except OSError:
        pass


TOKEN_CLAUDE = str(DATA / 'claude-oauth-token')


def token_claude():
    """Acceso a Claude que no se vence al reiniciar (claude setup-token, dura ~1 año; lo guarda orion-login).
    Sin él, Claude usa la sesión normal, que a veces se pierde tras un reinicio."""
    try:
        t = open(TOKEN_CLAUDE, encoding='utf-8').read().strip()
        return {'CLAUDE_CODE_OAUTH_TOKEN': t} if t else {}
    except OSError:
        return {}


def env_claude(**extra):
    """El entorno de cada Claude (y de los comandos orion-* que corre): servidor/bin primero en el PATH, dónde viven los
    datos y en qué puerto está este servidor (riesgo.py y orion-caras lo usan), y UTF-8 para que los acentos no se rompan."""
    ruta = [str(PL.BIN)] + ([str(DATA / 'bin')] if PL.SO == 'windows' else []) + \
           (['/opt/homebrew/bin', os.path.expanduser('~/.local/bin'), '/usr/local/bin'] if PL.SO == 'mac' else []) + \
           [os.environ.get('PATH', '')]
    return dict(os.environ, PATH=os.pathsep.join(ruta), ORION_HOME=str(DATA), ORION_PUERTO=str(PORT), PYTHONUTF8='1',
                PYTHONIOENCODING='utf-8', **token_claude(), **extra)


def ajustes_guardia():
    """El settings de Claude con el guardia (riesgo.py como PreToolUse), con rutas absolutas de esta compu."""
    cmd = f'"{Path(sys.executable).as_posix()}" -I "{(PL.SERVIDOR / "riesgo.py").as_posix()}"'
    f = DATA / 'voz-settings.json'
    write_json(f, {'hooks': {'PreToolUse': [{'matcher': '*', 'hooks': [{'type': 'command', 'command': cmd}]}]}})
    return str(f)


def prompt_archivo(nombre, texto):
    """El prompt va en un archivo (--append-system-prompt-file): en Windows la línea de comandos tiene tope y comillas raras."""
    f = DATA / nombre
    f.write_text(texto, encoding='utf-8')
    return str(f)


def shims():
    """Windows: los comandos de servidor/bin empiezan con #!/usr/bin/env python3, pero Windows casi nunca trae "python3".
    Se deja ~/.orion/bin/python3 (para Git Bash, que es donde Claude Code corre sus comandos) y python3.cmd (para cmd)."""
    if PL.SO != 'windows':
        return
    d = DATA / 'bin'
    d.mkdir(exist_ok=True)
    py = Path(sys.executable)
    (d / 'python3').write_text(f'#!/bin/sh\nexec "{py.as_posix()}" "$@"\n', encoding='utf-8', newline='\n')
    (d / 'python3.cmd').write_text(f'@"{py}" %*\r\n', encoding='utf-8', newline='')


REGLAS_V = zlib.crc32(VOZ_PROMPT.encode())  # la versión de sus reglas: si cambia, no se retoma la plática anterior

class Voz:
    """Una sola plática viva con Claude (modo stream-json): se prende al oír la palabra de despertar, contesta en ~1 s
    y se apaga tras IDLE sin hablar para liberar RAM; al volver retoma la plática con --resume si no pasó CHAT_GAP."""
    IDLE = 180
    proc, used, full = None, 0, False

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def prep(self, full=False):
        # rápido: sin conectores (~1 s despierto). completo: con tus conectores de Gmail, Calendar y Drive (~10 s al prender)
        if self.alive() and (self.full or not full):
            return
        self.stop()
        cmd = [CLAUDE, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
               '--include-partial-messages', '--model', 'sonnet',
               '--permission-mode', 'bypassPermissions', '--allow-dangerously-skip-permissions',
               '--settings', ajustes_guardia(), '--append-system-prompt-file', prompt_archivo('voz-prompt.txt', VOZ_PROMPT + personalidad())]
        if not full:
            cmd += ['--setting-sources', 'project,local', '--strict-mcp-config']
        self.full = full
        # si cambiaron sus reglas, plática nueva: la vieja arrastra lo que hacía antes (30 nov: reabrió una gráfica en HTML)
        if CHAT['sid'] and time.time() - CHAT['t'] < CHAT_GAP and CHAT.get('v') == REGLAS_V:
            cmd += ['--resume', CHAT['sid']]
        self.proc = subprocess.Popen(cmd, cwd=VAULT or str(DATA), env=env_claude(ORION_VOZ='1'), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1)
        self.used = time.time()
        self.nuevo = True  # primer turno de esta plática: lleva el contexto del día
        calentar_voz()

    def corta(self):
        """Lo interrumpieron: Claude deja la respuesta en curso (en ~0.03 s) pero sigue despierto para lo que siga."""
        if self.alive():
            try:
                self.proc.stdin.write(json.dumps({'type': 'control_request', 'request_id': f'corta{time.time()}',
                                                  'request': {'subtype': 'interrupt'}}) + '\n')
                self.proc.stdin.flush()
            except OSError:
                self.stop()

    def stop(self):
        if self.alive():
            self.proc.kill()
            self.proc.wait()
        self.proc = None

    def reap(self):  # lo llama el vigilante cada segundo
        for d in (VISTA, AUDIO):  # lo que vio u oyó no se queda: se borra a los 2 minutos
            try:
                for f in os.listdir(d):
                    if time.time() - os.path.getmtime(os.path.join(d, f)) > 120:
                        os.remove(os.path.join(d, f))
            except OSError:
                pass
        if self.alive() and time.time() - self.used > self.IDLE and voz_lock.acquire(blocking=False):
            try:
                self.stop()
                apagar_voz()
                turnos, PLATICA[:] = PLATICA[:], []
                if any(len(k) > 15 for k, _ in turnos):  # solo saludos o "gracias" no dejan nada que aprender
                    threading.Thread(target=aprender, args=(turnos,), daemon=True).start()
            finally:
                voz_lock.release()

    def ask(self, texto, write, full=False, largo=False):
        """Manda el mensaje y va pasando el texto de la respuesta a write() conforme llega."""
        if full and not (self.alive() and self.full):
            write('Dame unos segundos, abro tu correo y agenda. ')
        self.prep(full)
        texto = contexto(self.nuevo, largo) + texto
        self.nuevo = False
        msg = {'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'text', 'text': texto}]}}
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + '\n')
        self.proc.stdin.flush()
        # vigilante: si Claude se queda mudo HUNG segundos (ya pasó una vez), se corta para no trabar la voz
        last, proc = [time.time()], self.proc

        def dog():
            while proc.poll() is None and last[0]:
                # usando una herramienta (un build, un video) el silencio es normal: le da 15 min en vez de 2
                if time.time() - last[0] > (900 if self.en_herramienta else self.HUNG):
                    proc.kill()
                    return
                time.sleep(1)
        threading.Thread(target=dog, daemon=True).start()
        try:
            self._read(write, last)
        finally:
            last[0] = 0  # apaga al vigilante
        self.used = CHAT['t'] = time.time()

    HUNG = 120
    en_herramienta = False
    animo = ('tranquilo', 'así andas')
    frente = ''
    MIENTRAS = ['Va, déjame ver.', 'Dame un segundo.', 'Ahorita lo checo.', 'Sale, voy.', 'Va, va.']

    def _read(self, write, last):
        self.en_herramienta, hablo, usos = False, False, {}
        for line in self.proc.stdout:
            last[0] = time.time()
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get('session_id'):
                if CHAT['sid'] != d['session_id']:
                    CHAT['sid'], CHAT['v'] = d['session_id'], REGLAS_V
                    try:
                        write_json(CHAT_FILE, {'sid': CHAT['sid'], 't': time.time(), 'v': REGLAS_V})
                    except OSError:
                        pass
            ev = d.get('event') or {}
            delta = ev.get('delta') or {}
            if d.get('type') == 'result':
                if not hablo and d.get('result'):  # Claude falló sin decir nada (sesión vencida, tope de uso…): que el asistente lo diga
                    r = str(d['result'])
                    write('No puedo entrar a Claude: la sesión se venció. En la terminal escribe claude y luego diagonal login.'
                          if re.search(r'authenticat|OAuth|log ?in', r, re.I) else
                          'Llegaste al límite de uso de Claude por ahora; intenta más tarde.' if re.search(r'limit|usage', r, re.I) else
                          'Claude falló: ' + r[:120])
                    vlog_srv('claude falló: ' + r[:160])
                break
            if d.get('type') == 'stream_event' and delta.get('type') == 'text_delta':
                hablo = hablo or bool(delta.get('text', '').strip())
                write(delta.get('text', ''))
            elif d.get('type') == 'user':  # el resultado de una herramienta: si hay algo que enseñar, sale el holograma
                for c in (d.get('message') or {}).get('content') or []:
                    if isinstance(c, dict) and c.get('type') == 'tool_result':
                        holo_de(usos.get(c.get('tool_use_id'), ''), c.get('content'))
            elif d.get('type') == 'stream_event' and ev.get('type') == 'message_start':
                self.en_herramienta = False
                write('\n')  # cada mensaje después de usar una herramienta arranca frase aparte
            elif d.get('type') == 'assistant' and any(c.get('type') == 'tool_use' for c in d.get('message', {}).get('content', [])):
                send('voz', {'estado': 'trabaja'})
                self.en_herramienta = True
                if not hablo:  # como una persona: avisa que ya va, en vez de quedarse callado mientras trabaja
                    write(self.MIENTRAS[int(time.time()) % len(self.MIENTRAS)] + '\n')
                    hablo = True
                # qué notas del vault está leyendo en este momento: el cerebro las enciende con su nombre
                for c in d['message']['content']:
                    if c.get('type') == 'tool_use':
                        send('herramienta', herramienta(c))
                        inp, nom = c.get('input') or {}, c.get('name', '')
                        usos[c.get('id')] = str(inp.get('command', '')) if 'command' in inp else \
                            ('mcp:create_event ' + json.dumps(inp, ensure_ascii=False)[:2000] if 'create_event' in nom else '')
                    for rel in vault_reads(c):
                        send('note', {'t': os.path.basename(rel)[:-3], 'd': rel.split('/')[0] if '/' in rel else '', 'como': 'lee'})
        else:
            self.proc = None  # Claude se cerró (o lo cortó el vigilante): la próxima vez se prende de nuevo
            write('\nNo pude terminar; inténtalo otra vez.')


VOZ = Voz()


# ───────── holograma: lo que el asistente enseña en pantalla ─────────
# Cuando hay algo que ver (la canción que puso, lo que vio, un encargo, tu agenda), el cerebro se desarma en partículas y
# lo dibuja junto al widget (holo.html); luego se vuelve a juntar. La app abre esa ventana solo mientras dura.
HOLO = {'t': 0}
CIERRA_HOLO = re.compile(r'^\W*((qu[ií]ta(lo|la|me)?|ci[eé]rra(lo|la)?|oc[uú]lta(lo|la)?|ya (lo )?vi|ya le[ií]|ya est[aá])\W*'
                         r'(eso|el holograma|la ventana|esa ventana|de la pantalla)?\W*)+$', re.I)


def holo(tipo, **d):
    """Enseña algo en el holograma. No sale si lo apagaste en proactivo.json, ni en modo silencio salvo que lo hayas
    pedido tú en esta plática (la canción que pediste sí; el aviso de un encargo, no)."""
    c = pro_cfg()
    if not fun('holograma') or not c.get('holograma', True) or (d.pop('aviso', False) and silenciado(c)):
        return
    HOLO['t'] = time.time()
    send('holo', {'tipo': tipo, 'dura': c.get('holograma_segundos', 10), **d})


# ───────── caras en vivo ─────────
# "¿Quién está aquí?": la cámara se abre en el holograma, la página detecta las caras (MediaPipe, en la GPU) y manda
# a este servidor solo el recorte de cada cara nueva; insightface dice quién es. El modelo (~300–400 MB) vive solo mientras
# la cámara está abierta y se apaga 20 s después. No se guarda ninguna imagen.
CARAS_DIR = str(DATA / 'caras')
CARAS = {'p': None, 'hasta': 0, 'pistas': {}}  # pistas: {id de la página: (t, nombre o '')}
caras_lock = threading.Lock()


def caras_proc():
    p = CARAS['p']
    if p is None or p.poll() is not None:
        p = CARAS['p'] = subprocess.Popen(PL.comando('orion-caras', 'servir'), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1, env=env_claude())
    return p


def caras_calentar():
    with caras_lock:
        caras_proc()


def caras_datos():
    return read_json(os.path.join(CARAS_DIR, 'datos.json')) or {}


def caras_quien(jpeg, pista):
    """Quién es la cara del recorte: {nombre ('' si no está registrada), dato, visto (hace cuántos segundos)}."""
    os.makedirs(VISTA, mode=0o700, exist_ok=True)
    tmp = os.path.join(VISTA, f'cara-{time.time()}.jpg')
    with open(tmp, 'wb') as f:
        f.write(jpeg)
    r = {'nombre': None}
    try:
        with caras_lock:
            p = caras_proc()
            p.stdin.write(tmp + '\n')
            p.stdin.flush()
            l = PL.linea_con_tope(p.stdout, 30)
            if l is None:  # se trabó: se apaga y el siguiente recorte lo vuelve a prender
                p.kill()
                CARAS['p'] = None
            elif l:
                r = json.loads(l)
    except (OSError, ValueError):
        pass
    finally:
        os.remove(tmp)
    n = r.get('nombre')
    if n is None:
        return {'nombre': None}
    CARAS['pistas'][str(pista)[:12]] = (time.time(), n)
    d = caras_datos()
    antes = (d.get(n) or {}).get('visto') if n else None
    if n:  # "visto por última vez" (solo la hora, en su archivo privado; nada en el vault)
        d.setdefault(n, {})['visto'] = time.time()
        write_json(os.path.join(CARAS_DIR, 'datos.json'), d)
    return {'nombre': n, 'dato': (d.get(n) or {}).get('dato', '') if n else '', 'visto': round(time.time() - antes) if antes else None}


def caras_vistos():
    ahora, d = time.time(), caras_datos()
    recientes = [n for t, n in CARAS['pistas'].values() if ahora - t < 60]
    nombres = sorted(set(n for n in recientes if n))
    return {'nombres': [[n, (d.get(n) or {}).get('dato', '')] for n in nombres], 'sin': sum(1 for n in recientes if not n)}


def caras_reap():
    if CARAS['p'] and CARAS['p'].poll() is None and time.time() > CARAS['hasta'] + 20 and caras_lock.acquire(blocking=False):
        try:
            CARAS['p'].kill()
            CARAS['p'] = None
        finally:
            caras_lock.release()


PELEA = {'hasta': 0}
PELEA_FILE = str(DATA / 'pelea.json')  # tus peleas contra el asistente: el historial y quién va ganando
# "vamos a pelear": abre el ring directo, sin pasar por Claude (30 nov: Claude lo tomó como plática y no lo abrió)
PELEA_PIDE = re.compile(r'^\W*(oye\W+)?(' + PAL + r'\W+)?((vamos|v[aá]monos) a (pelear|boxear|darnos)|a pelear|a boxear|pelea conmigo|'
                        r'(quiero|hay que) (pelear|boxear)( contigo)?|'
                        r'((activa|abre|pon|ponme|inicia|arranca|prende|entra a|entra al|quiero|vamos al)\W+)?(el\W+)?(modo|protocolo) (de )?(pelea|box(eo)?)|'
                        r'una pelea|pelear contigo|ponte los guantes|(abre|vamos a) el ring|abre el ring)\W*(' + PAL + r')?\W*$', re.I)
RETO = ['Va. Ponte los guantes.', 'Órale. No llores cuando te gane.', 'Modo pelea. A ver de qué estás hecho.']
PELEA_FIN = re.compile(r'^\W*(me rindo|ya no|ya estuvo|se acab[oó]|para( la pelea)?|alto|ya)\W*$', re.I)


def pelea_resultado(r):
    """Guarda cómo quedó la pelea y se la deja al asistente en la plática (y en lo que aprende)."""
    PELEA['hasta'] = 0
    h = read_json(PELEA_FILE) or {'peleas': []}
    r = {k: r.get(k) for k in ('motivo', 'gana', 'golpes_usuario', 'golpes_asistente', 'esquivas', 'bloqueos', 'segundos')}
    h['peleas'] = (h['peleas'] + [{**r, 't': time.time()}])[-50:]
    write_json(PELEA_FILE, h)
    gu = sum(1 for x in h['peleas'] if x.get('gana') == 'usuario'); ga = sum(1 for x in h['peleas'] if x.get('gana') == 'asistente')
    linea = (f"Peleamos box: {f'ganó {U}' if r['gana'] == 'usuario' else 'gané yo' if r['gana'] == 'asistente' else 'no terminó'} "
             f"({r.get('golpes_usuario')} golpes suyos, {r.get('golpes_asistente')} míos, {r.get('esquivas')} esquivas). Van {gu} a {ga} a su favor.")
    PLATICA.append(('', linea))
    guardar_platica('', linea)


def estado_items():
    """Cómo están sus sistemas, para la ventana: nombre, si está bien y el detalle (lo mismo que ve el monitor)."""
    s = state()
    t = s['tunel']
    items = [{'n': 'Obsidian', 'ok': s['obsidian'], 'd': 'abierto' if s['obsidian'] else 'cerrado'}] if VAULT else []
    if CON_ON:
        items += [
            {'n': 'Conector', 'ok': s['mcp'] and not s['pausa'], 'd': 'en pausa' if s['pausa'] else 'escuchando' if s['mcp'] else 'apagado'},
            {'n': 'Túnel', 'ok': bool(t), 'd': f'{t} conexiones' if t else 'sin conexión' if s['tunel_proc'] else 'apagado'},
            {'n': 'Encargos del conector', 'ok': not any(j.get('atorado') for j in s['jobs']),
             'd': f"{len(s['jobs'])} en curso" if s['jobs'] else 'ninguno en curso'},
        ]
    return items + [{'n': k.split(':', 1)[-1].capitalize(), 'ok': False, 'd': v[:60]} for k, v in ALERTAS.items() if k.startswith('pub:')]


# ───────── la compu por dentro (el "traje" de JARVIS): batería, disco, memoria, calor y quién se come la CPU ─────────
# plataforma.estado_equipo() lee lo del sistema (~0.1 s en Mac, ~1 s en Windows) y aquí se guarda 2 min.
MAC = {'t': 0, 'd': None}
MAC_Q = re.compile(r'\b(bater[ií]a|disco|espacio (libre|en disco)|(memoria )?ram|la mac|la pc|la laptop|la compu(tadora)?|el equipo|'
                   r'se calienta|caliente|ventilador|procesador|cpu|anda lent[ao]|est[aá] lent[ao]|qu[eé] se est[aá] comiendo)\b', re.I)


def mac_estado():
    if MAC['d'] and time.time() - MAC['t'] < 110:
        return MAC['d']
    d = PL.estado_equipo()
    MAC.update(t=time.time(), d=d)
    return d


def mac_texto(d):
    p = []
    if 'bateria' in d:
        p.append(f"batería {d['bateria']}% ({'cargando' if d['carga'] else 'sin cargar'})")
    p.append(f"disco {d['disco_pct']}% usado, {d['disco_libre']} GB libres")
    if 'ram_libre' in d:
        p.append(f"memoria libre {d['ram_libre']}%" + (f", swap {d['swap_gb']} GB" if d.get('swap_gb') else ''))
    if d.get('cpu_limite', 100) < 100:
        p.append(f"está caliente: el sistema limita el procesador al {d['cpu_limite']}%")
    p.append('más CPU: ' + ', '.join(f'{n} {c}%' for n, c in d['cpu_top']))
    p.append('más memoria: ' + ', '.join(f'{n} {m} MB' for n, m in d['ram_top']))
    return '; '.join(p)


def mac_alertas(now, lt):
    """Lo de la compu que vale avisar sin que pregunte (una vez al día cada cosa, o por nivel de batería)."""
    d, dia = mac_estado(), time.strftime('%Y-%m-%d', lt)
    v = lambda: {'tipo': 'mac', **d}
    if 'bateria' in d and not d['carga'] and d['bateria'] <= 15:
        nivel = 7 if d['bateria'] <= 7 else 15
        return proponer(f'bateria:{dia}:{nivel}', f"a {EQUIPO} le queda {d['bateria']}% de batería y no está cargando. "
                        'Díselo en una frase, como JARVIS avisando del traje.', urgente=True, now=now, ventana=v())
    if d['disco_libre'] < 15:
        return proponer(f'disco:{dia}', f"el disco de {EQUIPO} va al {d['disco_pct']}% (quedan {d['disco_libre']} GB). "
                        'Avísale en una frase y ofrécele buscar qué borrar (sin borrar nada tú).', now=now, ventana=v())
    if d.get('ram_libre', 100) < 12 and d['ram_top'] and d['ram_top'][0][1] > 1500:
        n, mb = d['ram_top'][0]
        return proponer(f'ram:{dia}:{n}', f'la memoria de {EQUIPO} está casi llena ({d["ram_libre"]}% libre) y {n} usa '
                        f'{mb} MB. Avísale en una frase; si quiere, que cierre esa app.', now=now, ventana=v())
    if d.get('cpu_limite', 100) < 80:
        return proponer(f'calor:{dia}', f"{EQUIPO} está tan caliente que el sistema frena el procesador al {d['cpu_limite']}% "
                        f"(lo que más jala: {d['cpu_top'][0][0]}). Avísale en una frase.", now=now, ventana=v())


# ───────── clima (Open-Meteo: gratis, sin llave; solo sale la ciudad, nada de la persona) ─────────
CLIMA = {'t': 0, 'd': None}
CLIMA_Q = re.compile(r'\b(clima|qu[eé] tiempo|tiempo hace|llover|lluvia|llueve|calor hace|fr[ií]o hace|paraguas|grados|'
                     r'temperatura afuera|c[oó]mo est[aá] afuera)\b', re.I)
WMO = {0: 'despejado', 1: 'casi despejado', 2: 'medio nublado', 3: 'nublado', 45: 'neblina', 48: 'neblina', 51: 'llovizna',
       53: 'llovizna', 55: 'llovizna fuerte', 61: 'lluvia ligera', 63: 'lluvia', 65: 'lluvia fuerte', 71: 'nieve', 80: 'chubascos',
       81: 'chubascos', 82: 'chubascos fuertes', 95: 'tormenta', 96: 'tormenta con granizo', 99: 'tormenta con granizo'}


def clima():
    if not fun('clima'):
        return None
    if CLIMA['d'] and time.time() - CLIMA['t'] < 1800:
        return CLIMA['d']
    c = CFG['ciudad']
    q = urllib.parse.urlencode({'latitude': c['lat'], 'longitude': c['lon'], 'timezone': 'auto', 'forecast_days': 1,
                                'current': 'temperature_2m,apparent_temperature,weather_code',
                                'hourly': 'precipitation_probability,temperature_2m',
                                'daily': 'temperature_2m_max,temperature_2m_min,precipitation_probability_max'})
    try:
        with urllib.request.urlopen('https://api.open-meteo.com/v1/forecast?' + q, timeout=4) as r:
            j = json.load(r)
    except (OSError, ValueError):
        return CLIMA['d']  # sin internet: lo último que supo (o nada)
    cur, h, dl, ahora = j['current'], j['hourly'], j['daily'], time.localtime().tm_hour
    horas = [{'h': int(t[11:13]), 'lluvia': p, 'temp': round(tt)} for t, p, tt in
             zip(h['time'], h['precipitation_probability'], h['temperature_2m']) if int(t[11:13]) >= ahora][:12]
    d = {'ciudad': c['nombre'], 'temp': round(cur['temperature_2m']), 'sensacion': round(cur['apparent_temperature']),
         'cielo': WMO.get(cur['weather_code'], 'variable'), 'max': round(dl['temperature_2m_max'][0]),
         'min': round(dl['temperature_2m_min'][0]), 'lluvia_max': dl['precipitation_probability_max'][0], 'horas': horas}
    lluvia = next((x for x in horas if x['lluvia'] >= 60), None)
    d['llueve_a'] = lluvia['h'] if lluvia else None
    CLIMA.update(t=time.time(), d=d)
    return d


def clima_texto(d):
    return (f"{d['ciudad']}: {d['temp']} °C ahorita (se sienten {d['sensacion']}), {d['cielo']}; hoy de {d['min']} a {d['max']} °C, "
            + (f"probable lluvia a las {d['llueve_a']}:00" if d['llueve_a'] is not None else f"lluvia {d['lluvia_max']}% como mucho"))


# ───────── modo centinela: "vigila mi compu" ─────────
# La página mira con la cámara una vez por segundo, sin ventana, y manda cada cara al reconocedor local. Si no eres tú:
# el asistente le habla a quien esté y te deja una notificación (y, si usas buzón, un aviso urgente para tu asistente
# externo). Se apaga al reconocerte, con tu voz ("ya llegué") o a las 8 h. No se guarda ninguna imagen.
CENT = {'on': False, 'desde': 0, 'vistas': [], 'alerta': 0}
CENTINELA_PIDE = re.compile(r'^\W*(oye\W+)?(' + PAL + r'\W+)?((activa|pon|prende|enciende)\W+(el\W+)?)?(modo|protocolo)\W+centinela|'
                            r'^\W*(oye\W+)?(' + PAL + r'\W+)?(vigila|cuida|cu[ií]dame) (mi |la )?(mac|pc|laptop|compu(tadora)?|escritorio|lugar)', re.I)
CENTINELA_FIN = re.compile(r'\b(ya llegu[eé]|ya volv[ií]|ya estoy aqu[ií]|ya regres[eé]|(apaga|desactiva|quita|para) (el )?'
                           r'(modo )?centinela|deja de vigilar)\b', re.I)


def centinela(on, motivo=''):
    CENT.update(on=on, desde=time.time() if on else 0, vistas=[])
    send('holo', {'tipo': 'centinela', 'on': on})
    vlog_srv(f"centinela {'prendido' if on else 'apagado'}{': ' + motivo if motivo else ''}")


def centinela_vio(nombre, now=None):
    """Lo que dijo el reconocedor de una cara mientras vigila. Devuelve qué hizo (para las pruebas)."""
    now = now or time.time()
    if (nombre or '').strip().lower() == U.strip().lower():
        centinela(False, 'te reconoció')
        send('holo', {'tipo': 'centinela', 'on': False, 'decir': 'Ya llegaste. Apagué el modo centinela; todo tranquilo.'})
        return 'usuario'
    CENT['vistas'] = [t for t in CENT['vistas'] if now - t < 20] + [now]
    if len(CENT['vistas']) < 2 or now - CENT['alerta'] < 600:  # dos vistazos seguidos (no un reflejo) y una alerta cada 10 min
        return 'espera'
    CENT['alerta'] = now
    quien = nombre or 'alguien que no conozco'
    hora = time.strftime('%H:%M', time.localtime(now))
    aviso = f'Modo centinela: {quien} está frente a tu compu ({hora}).'
    send('holo', {'tipo': 'centinela', 'on': True, 'decir': f'Esta compu está vigilada. Ya le avisé a {U}.', 'alerta': aviso})
    with lock:
        sin_app = not clients
    if sin_app:  # nadie que muestre la alerta: notificación del sistema
        PL.notificar(A, aviso)
    if BUZON:  # tu asistente externo te lo hace llegar (Buzón: un archivo por pedido, ver Buzón/LEEME.md)
        try:
            f = os.path.join(VAULT, 'Buzón', time.strftime('%Y-%m-%d %H%M', time.localtime(now)) + ' - Centinela, alguien en la compu.md')
            if not os.path.exists(f):
                with open(f, 'w', encoding='utf-8') as fh:
                    fh.write(f'---\ntype: buzon\npara: externo\nde: {A.lower()}\nestado: pendiente\nprioridad: urgente\n'
                             f'creado: {time.strftime("%Y-%m-%d %H:%M", time.localtime(now))}\n---\n# Centinela: alguien en la compu de {U}\n\n'
                             f'{U} dejó a {A} vigilando su compu. A las {hora} la cámara vio a {quien} frente a ella. '
                             f'Avísale a {U} ya, en una frase. No se guardó ninguna imagen.\n')
        except OSError:
            pass
    vlog_srv(f'centinela: alerta ({quien})')
    return 'alerta'


# ───────── diagramas que explican ("¿cómo funciona X?") y tus manos sobre los hologramas ─────────
# El asistente arma el diagrama con orion-diagrama; si jalas una caja con las dos manos, el modelo rápido (haiku, sin
# herramientas, de un tiro: ~3–5 s y se apaga) arma esa parte más a fondo. Uno a la vez.
MANOS_PIDE = re.compile(r'^\W*(oye\W+)?(' + PAL + r'\W+)?((modo|activa|prende|pon|ponme)\W+(el\W+modo\W+)?(las\W+)?manos|'
                        r'd[eé]jame (moverl[oa]s?|agarrarl[oa]s?|tocarl[oa]s?)|quiero (moverl[oa]s?|agarrarl[oa]s?))\W*(' + PAL + r')?\W*$', re.I)
MANOS_FIN = re.compile(r'^\W*(oye\W+)?(' + PAL + r'\W+)?((quita|apaga|desactiva)\W+(el\W+modo\W+)?(las\W+)?manos|ya no (quiero )?(las )?manos)\W*$', re.I)
FONDO = {'lock': threading.Lock()}
# modo música: cuerdas de luz en la mesa de las manos ("pon música" sigue siendo Spotify: aquí hace falta decir "modo")
CUERDAS = {'on': False}
CUERDAS_PIDE = re.compile(r'^\W*(oye\W+)?(' + PAL + r'\W+)?(((activa|pon|prende)\W+)?(el\W+)?modo\W+(m[uú]sica|guitarra|cuerdas)|vamos a tocar|toquemos( algo)?)\W*(' + PAL + r')?\W*$', re.I)
CUERDAS_FIN = re.compile(r'^\W*(oye\W+)?(' + PAL + r'\W+)?((quita|apaga|cierra|sal del?)\W+(el\W+modo\W+|la\W+)?(m[uú]sica|guitarra|cuerdas)|ya no quiero tocar)\W*$', re.I)
CUERDAS_INS = {'limpia': re.compile(r'^\W*(' + PAL + r'\W+)?(guitarra( limpia)?|limpia)\W*$', re.I),
               'dist': re.compile(r'^\W*(' + PAL + r'\W+)?(distorsi[oó]n(ada)?|guitarra distorsionada|metal)\W*$', re.I),
               'synth': re.compile(r'^\W*(' + PAL + r'\W+)?(sintetizador|synth|sinte)\W*$', re.I)}


class Rapido:
    """Un haiku precalentado SOLO mientras usas las manos: arrancarlo en frío tarda ~15 s; caliente, pocos segundos.
    Se apaga a los 2 min sin usarse (y al apagar las manos)."""
    def __init__(self):
        self.p, self.t, self.lock = None, 0, threading.Lock()

    def vivo(self):
        return self.p is not None and self.p.poll() is None

    def prender(self):
        with self.lock:
            if self.vivo():
                self.t = time.time()
                return
            self.p = subprocess.Popen([CLAUDE, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
                                       '--model', 'haiku', '--setting-sources', '', '--permission-mode', 'dontAsk',
                                       '--no-session-persistence'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1,
                                      cwd=os.path.expanduser('~'), env=env_claude())
            self.t = time.time()

    def preguntar(self, texto, tope=45):
        with self.lock:
            if not self.vivo():
                return None
            self.t = time.time()
            self.p.stdin.write(json.dumps({'type': 'user', 'message': {'role': 'user', 'content': texto}}) + '\n')
            self.p.stdin.flush()
            fin = time.time() + tope
            while time.time() < fin:
                l = PL.linea_con_tope(self.p.stdout, fin - time.time())
                if l is None:  # se trabó: se apaga (la próxima vez se prende de nuevo)
                    self.p.kill()
                    self.p = None
                    return None
                if not l:
                    break
                try:
                    d = json.loads(l)
                except ValueError:
                    continue
                if d.get('type') == 'result':
                    return str(d.get('result', ''))
            return None

    def apagar(self, si_quieto=0):
        if self.vivo() and time.time() - self.t > si_quieto and self.lock.acquire(blocking=False):
            try:
                self.p.kill()
                self.p = None
            finally:
                self.lock.release()


RAPIDO = Rapido()


def diagrama_limpio(g):
    """El diagrama que llega (de Claude o del modelo rápido), recortado a lo que cabe en una ventana; None si no sirve."""
    try:
        nodos, vistos = [], set()
        for n in g['nodos'][:8]:
            i = str(n['id'])[:12]
            if i and i not in vistos:
                vistos.add(i)
                nodos.append({'id': i, 't': str(n['t'])[:32], 'd': str(n.get('d', ''))[:60]})
        flechas = [[str(a)[:12], str(b)[:12], str(x[2] if len(x) > 2 else '')[:24]] for x in g.get('flechas', [])[:12]
                   for a, b in [x[:2]] if str(a)[:12] in vistos and str(b)[:12] in vistos and a != b]
        return {'titulo': str(g['titulo'])[:70], 'nodos': nodos, 'flechas': flechas} if len(nodos) >= 2 else None
    except (KeyError, TypeError, ValueError, IndexError):
        return None


def diagrama_fondo(titulo, nodo, nota):
    if not FONDO['lock'].acquire(blocking=False):
        return
    try:
        pedido = (f'Eres el motor de diagramas de {A}, el asistente de {U}. {U} ve un diagrama sobre «{titulo}» y abrió con '
                  f'las manos la parte «{nodo}» ({nota}). Explica esa parte más a fondo como un diagrama nuevo: de 3 a 7 nodos con '
                  'etiquetas de 1 a 4 palabras en español, una nota de máximo 8 palabras por nodo, y flechas que muestren el flujo '
                  'o la relación (con texto corto si ayuda). Responde SOLO este JSON, sin texto extra: {"titulo": "...", "nodos": '
                  '[{"id": "a", "t": "...", "d": "..."}], "flechas": [["a", "b", "..."]]}')
        sale = RAPIDO.preguntar(pedido)  # caliente si tienes las manos prendidas
        if sale is None:
            sale = subprocess.run([CLAUDE, '-p', '--model', 'haiku', '--setting-sources', '', '--permission-mode', 'dontAsk',
                                   '--no-session-persistence'], input=pedido, capture_output=True, text=True, encoding='utf-8',
                                  timeout=60, cwd=os.path.expanduser('~'), env=env_claude()).stdout
        g = diagrama_limpio(json.loads(re.search(r'\{.*\}', sale, re.S).group(0)))
        if g:
            holo('diagrama', dura=40, padre=str(titulo)[:70], **g)
        else:
            send('holo', {'tipo': 'diagrama_falla'})
    except (OSError, subprocess.TimeoutExpired, AttributeError, ValueError) as e:
        vlog_srv(f'diagrama a fondo falló: {e}')
        send('holo', {'tipo': 'diagrama_falla'})
    finally:
        FONDO['lock'].release()


def holo_de(cmd, contenido):
    """Del resultado de una herramienta, lo que vale la pena enseñar."""
    texto = contenido if isinstance(contenido, str) else ' '.join(
        x.get('text', '') for x in contenido or [] if isinstance(x, dict))
    c = cmd.strip()
    if c.startswith('orion-musica') and (m := re.search(r'sonando: (.+) de (.+)', texto)):
        try:
            extra = json.loads(re.search(r'datos: (\{.*\})', texto).group(1))
        except (AttributeError, ValueError):
            extra = {}
        portada = str(extra.get('portada', ''))
        holo('musica', titulo=m.group(1).strip()[:80], artista=m.group(2).strip()[:80], album=str(extra.get('album', ''))[:80],
             duracion=extra.get('duracion'), posicion=extra.get('posicion'),
             portada=portada if re.match(r'https://i\.scdn\.co/image/\w+$', portada) else '')
    elif c.startswith('orion-ver') and 'AVISO' not in texto:  # algo sensible a la vista: no se enseña
        imgs = re.findall(r'(?:^|\s)((?:[A-Za-z]:)?[\\/]\S+\.(?:jpe?g|png))', texto)
        if imgs:
            holo('vista', fuente='cámara' if 'camara' in c else 'pantalla', img=re.split(r'[\\/]', imgs[0])[-1], n=len(imgs))
    elif c.startswith('orion-diagrama') and (m := re.search(r'^datos: (\{.*\})$', texto, re.M)):
        try:
            g = diagrama_limpio(json.loads(m.group(1)))
        except ValueError:
            g = None
        if g:
            holo('diagrama', dura=max(30, pro_cfg().get('holograma_segundos', 10)), **g)
    elif c.startswith('orion-grafica') and (m := re.search(r'^datos: (\{.*\})$', texto, re.M)):
        try:
            g = json.loads(m.group(1))
            serie = bool(g.get('serie'))
            holo('grafica', titulo=str(g['titulo'])[:70], unidad=str(g.get('unidad', ''))[:20], nota=str(g.get('nota', ''))[:120], serie=serie,
                 barras=[{'n': str(b['n'])[:28], 'v': float(b['v'])} for b in (g['barras'][-90:] if serie else g['barras'][:8])])
        except (ValueError, KeyError, TypeError):
            pass
    elif c.startswith('mcp:create_event') and not re.search(r'\berror\b', texto, re.I):  # agendó algo: tu agenda al día y su ventana
        try:
            e = json.loads(c.split(' ', 1)[1])
        except (ValueError, IndexError):
            e = {}
        ini = e.get('start') or e.get('startTime') or e.get('start_time') or ''
        ini = ini.get('dateTime') or ini.get('date') or '' if isinstance(ini, dict) else str(ini)
        holo('evento', titulo=str(e.get('summary') or e.get('title') or 'Evento')[:80], inicio=ini[:25],
             invitados=len(e.get('attendees') or []))
        PRO['agenda_t'] = 0  # la siguiente vuelta del motor vuelve a leer tu agenda
    elif c.startswith('orion-pelea') and fun('pelea'):  # protocolo pelea: pantalla completa con la cámara
        PELEA['hasta'] = time.time() + 200
        holo('pelea')
    elif c.startswith('orion-caras vivo') and fun('caras'):  # la cámara en vivo con recuadros: el reconocedor se prende desde ya
        seg = min(120, int(m.group(1))) if (m := re.search(r'vivo\s+(\d+)', c)) else 30
        CARAS['hasta'], CARAS['pistas'] = time.time() + seg + 5, {}
        threading.Thread(target=caras_calentar, daemon=True).start()
        holo('caras', dura=seg)
    elif c.startswith('orion-buscar') and texto.startswith('['):  # lo que encontró en tu memoria
        q = re.sub(r'^orion-buscar\s+(--en\s+\S+\s+)?', '', c).strip('"\' ')
        hits = []
        for fuente, t in re.findall(r'^\[([^\]]+)\] (.*)$', texto, re.M)[:4]:
            if m := re.match(r'\[(\d+:\d+)[.\d]*\] (.*)', t):  # transcripción: el minuto va con la fuente
                fuente, t = f'{fuente} · {m.group(1)}', m.group(2)
            hits.append({'f': fuente[:60], 't': t[:200]})
        if hits:
            holo('memoria', consulta=q[:60], hits=hits)
    elif c.startswith('orion-encargo') and (m := re.search(r'Encargo (\d+) en la fila', texto)):
        e = read_json(os.path.join(ENCARGOS, f'{int(m.group(1)):04d}.json')) or {}
        holo('encargo', n=int(m.group(1)), estado='en la fila', pedido=e.get('pedido', '')[:220])
PLATICA = []  # (lo que dijo la persona, lo que contestó el asistente) de la plática viva


PLATICAS = str(DATA / 'platicas')  # lo que platicas con el asistente, para "¿qué te dije de…?" (orion-buscar). No va al vault.


def guardar_platica(usuario, asistente):
    try:
        os.makedirs(PLATICAS, mode=0o700, exist_ok=True)
        with open(os.path.join(PLATICAS, time.strftime('%Y-%m') + '.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'t': time.time(), 'usuario': limpia(usuario), 'asistente': limpia(asistente)[:2000]}, ensure_ascii=False) + '\n')
    except OSError:
        pass


# ───────── encargos largos en segundo plano ─────────
# "Investiga X y me avisas": Claude lo deja con `orion-encargo`, el servidor lo corre aparte (de uno en uno: cada
# Claude ocupa ~300 MB) y al terminar el asistente te lo dice. Lo riesgoso no se hace en segundo plano: queda anotado para tu sí.
ENCARGOS = str(DATA / 'encargos')
FONDO_PROMPT = (
    f'Eres {A}, el asistente de {U}, trabajando EN SEGUNDO PLANO en un encargo que te pidió por voz. {U} no '
    'te puede contestar ahorita: no le preguntes nada, decide tú con su criterio (lo que diga el vault) y termina el trabajo. '
    'Si el guardia te frena algo riesgoso, no lo rodees: déjalo listo y anótalo como pendiente de su sí. Lo que toque algo de '
    'su lista de cosas sensibles: nunca push ni producción. Lo que generes déjalo en un lugar claro (una nota en Proyectos/ '
    'o la carpeta del proyecto). AL FINAL responde SOLO un resumen para decírselo en voz: qué hiciste, dónde quedó y '
    'qué falta, en máximo 3 frases cortas, sin rutas largas ni markdown.')


def encargos():
    out = []
    for f in sorted(os.listdir(ENCARGOS)) if os.path.isdir(ENCARGOS) else []:
        e = read_json(os.path.join(ENCARGOS, f))
        if e:
            out.append(e)
    return out


def guardar_encargo(e):
    write_json(os.path.join(ENCARGOS, f"{e['id']:04d}.json"), e)


def correr_encargo(e):
    e.update(estado='trabajando', inicio=time.time())
    guardar_encargo(e)
    vlog_srv(f"encargo {e['id']} empieza: {e['pedido'][:80]}")
    try:
        r = subprocess.run([CLAUDE, '-p', '--model', 'sonnet', '--output-format', 'json', '--max-turns', '150',
                            '--permission-mode', 'bypassPermissions', '--allow-dangerously-skip-permissions',
                            '--settings', ajustes_guardia(), '--setting-sources', 'project,local', '--strict-mcp-config',
                            '--append-system-prompt-file', prompt_archivo('fondo-prompt.txt', FONDO_PROMPT + personalidad())],
                           input=e['pedido'], capture_output=True, text=True, encoding='utf-8', timeout=45 * 60,
                           cwd=VAULT or str(DATA), env=env_claude(ORION_FONDO='1'))
        d = json.loads((r.stdout or '{}').strip().splitlines()[-1])
        e.update(estado='falló' if d.get('is_error') else 'listo', resultado=str(d.get('result') or r.stderr[-300:])[:3000])
    except subprocess.TimeoutExpired:
        e.update(estado='falló', resultado='Se pasó de 45 minutos y lo corté.')
    except (OSError, ValueError, IndexError) as x:
        e.update(estado='falló', resultado=f'No pude correrlo: {x}')
    e['fin'] = time.time()
    guardar_encargo(e)
    vlog_srv(f"encargo {e['id']} {e['estado']}")


def encargos_loop():
    """Corre los encargos en fila, de uno en uno (o los que diga proactivo.json, para cuidar la RAM)."""
    vivos = []
    for e in encargos():  # si el servidor se reinició a media chamba, ese encargo vuelve a la fila
        if e.get('estado') == 'trabajando':
            e['estado'] = 'en cola'
            guardar_encargo(e)
    while True:
        try:
            vivos = [t for t in vivos if t.is_alive()]
            fila = [e for e in encargos() if e.get('estado') == 'en cola']
            if fila and len(vivos) < pro_cfg().get('encargos_a_la_vez', 1):
                fila[0]['estado'] = 'trabajando'  # que no lo tome dos veces
                guardar_encargo(fila[0])
                t = threading.Thread(target=correr_encargo, args=(fila[0],), daemon=True)
                t.start()
                vivos.append(t)
        except Exception as x:
            print('encargos:', x, flush=True)
        time.sleep(5)


def aprender(turnos):
    """Al cerrar una plática, Claude (haiku, sin herramientas) saca de 0 a 3 cosas que valga la pena recordar y las agrega a
    la nota de memoria del asistente, sin que nadie se lo pida."""
    platica = '\n'.join((f'{U}: {k}\n' if k else f'({A} habló primero)\n') + f'{A}: {o}' for k, o in turnos)[-12000:]
    prompt = (f'Eres la memoria de {A}, el asistente de voz de {U}. Abajo va una plática por voz entre los dos. Saca de 0 a 3 '
              f'cosas que {A} deba recordar para la próxima: gustos o preferencias de {U}, algo que falló y cómo se '
              'resolvió, algo que le funcionó, una decisión suya, o algo que le preocupa o tiene pendiente (para preguntarle '
              'después cómo salió). Nada trivial ni de un solo uso (la hora, saludos, el clima) '
              'y nada de lo que ya sabe. Nunca contraseñas, claves, tarjetas, documentos de identidad, cantidades de dinero ni '
              f'datos de clientes, empleados o ciudadanos. Responde SOLO las líneas, cada una "- {time.strftime("%d/%m")}: el dato" en '
              'una frase corta en español; si nada vale la pena, responde solo NADA.\n\nYA LO SABE:\n'
              + ('\n'.join(recuerdos(MEMORIA, 5000)) or '(nada)') + '\n\nPLÁTICA:\n' + platica)
    if not MEMORIA or not os.path.exists(MEMORIA):  # sin la nota de memoria no hay dónde anotar: ni se gasta la llamada
        return
    try:
        r = subprocess.run([CLAUDE, '-p', '--model', 'haiku', '--tools', '', '--setting-sources', '', '--strict-mcp-config',
                            '--no-session-persistence'], input=prompt, capture_output=True, text=True, encoding='utf-8',
                           timeout=180, cwd=os.path.expanduser('~'), env=env_claude())
    except (OSError, subprocess.TimeoutExpired) as e:
        return vlog_srv(f'no pude aprender de la plática: {e}')
    lineas = [limpia(l.strip()) for l in r.stdout.splitlines() if l.strip().startswith('- ')][:3]
    lineas = [l for l in lineas if l and len(l) < 400]
    if not lineas or not os.path.exists(MEMORIA):
        return vlog_srv('plática cerrada: nada nuevo que aprender' + ('' if r.returncode == 0 else f' (claude falló: {r.stdout[-120:]})'))
    with open(MEMORIA, 'a', encoding='utf-8') as f:  # solo agrega al final: la persona y el asistente también editan la nota
        f.write(('' if open(MEMORIA, encoding='utf-8').read().endswith('\n') else '\n') + '\n'.join(lineas) + '\n')
    vlog_srv(f'aprendí {len(lineas)} cosa(s) de la plática')


# notas del vault que toca una herramienta: Read por su ruta, o Bash (cat, head, grep…) por las rutas .md que menciona
_MD = re.compile((re.escape(nfc(Path(VAULT).as_posix())) + r'/[^"\'\n|;&]*?\.md|' if VAULT else '') +
                 r'(?<![\w/])(?:Yo|Proyectos|Áreas|Vida|Buzón)/[^"\'\n|;&]*?\.md')


def herramienta(c):
    """Qué hizo el asistente, para el módulo que le toca en el interior de Claude: módulo y una pista corta, sin datos sensibles."""
    n, i = c.get('name', ''), c.get('input') or {}
    base = lambda f: os.path.basename(f or '')
    if n in ('Read', 'Glob', 'Grep'):
        mod, det = 'leer', base(i.get('file_path')) or i.get('pattern', '')
    elif n in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
        mod, det = 'escribir', base(i.get('file_path') or i.get('notebook_path'))
    elif n == 'Bash':
        mod, det = 'terminal', i.get('description') or i.get('command', '')
    elif n in ('WebSearch', 'WebFetch'):
        mod, det = 'web', i.get('query') or i.get('url', '')
    elif re.search(r'gmail|calendar|drive|docs|sheets', n, re.I):
        mod, det = 'google', n.split('__')[-1].replace('_', ' ')
    else:
        mod, det = 'terminal', n.split('__')[-1].replace('_', ' ')
    det = limpia(det)
    return {'modulo': mod, 'detalle': det[:60]}


def vault_reads(c):
    if c.get('type') != 'tool_use':
        return []
    inp = c.get('input') or {}
    found = [inp.get('file_path', '')] if c.get('name') == 'Read' else _MD.findall(nfc(inp.get('command', ''))) if c.get('name') == 'Bash' else []
    out = []
    for f in found if VAULT else []:
        rel = nfc(os.path.relpath(f, VAULT)).replace(os.sep, '/') if os.path.isabs(f) else nfc(f)
        if rel.endswith('.md') and not rel.startswith('..') and rel.lower() not in PRIVATE and rel not in out:
            out.append(rel)
    return out


# ───────── estado para el asistente: lo mismo que ve el monitor, en un solo JSON ─────────
PUBLIC = {'github': 'https://www.githubstatus.com/api/v2/status.json', 'cloudflare': 'https://www.cloudflarestatus.com/api/v2/status.json',
          'anthropic': 'https://status.claude.com/api/v2/status.json'}
_pub = {'t': 0, 'v': {}}


def estado():
    if time.time() - _pub['t'] > 60:  # las páginas públicas, cada minuto como mucho
        v = {}
        for k, u in PUBLIC.items():
            try:
                with urllib.request.urlopen(u, timeout=4) as r:
                    st = json.load(r)['status']
                    v[k] = st.get('description') or st.get('indicator')
            except Exception:
                v[k] = 'no se pudo consultar'
        _pub.update(t=time.time(), v=v)
    s = state()
    ultimos = []
    try:
        with open(os.path.join(CON, 'log.jsonl') if CON_ON else os.devnull, encoding='utf-8', errors='ignore') as f:
            for line in f.readlines()[-60:]:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get('evento') in LOG_KEEP and d.get('evento') != 'inicio':
                    ultimos.append({'t': d.get('t'), 'evento': d['evento'], **{k: d[k] for k in LOG_KEEP[d['evento']] if k in d}})
    except OSError:
        pass
    return {'local': {'servidor_mcp': 'escuchando' if s['mcp'] else 'apagado', 'en_pausa': s['pausa'],
                      'tunel': f"{s['tunel']} conexiones" if s['tunel'] else ('sin conexión' if s['tunel_proc'] else 'apagado'),
                      'obsidian_abierto': s['obsidian'], 'notas_en_vault': s['notas'], 'encargos_en_curso': s['jobs'], 'hoy': s['hoy']},
            'publico': _pub['v'], 'ultimos_eventos_del_conector': ultimos[-10:],
            'voz_hoy': read_json(VOZ_DAY), 'voz_24h': metricas(),
            'animo': dict(zip(('animo', 'por'), VOZ.animo)),
            'encargos_voz': [{k: e.get(k) for k in ('id', 'estado', 'pedido')} for e in encargos()[-5:]],
            'proactivo': {'avisos_hoy': pro_est().get('n', 0), 'en_silencio': silenciado(pro_cfg()), 'juntas_hoy': len(PRO['agenda'])}}


def metricas():
    """Cómo le va a la voz en las últimas 24 h (la app anota cada evento): para decidir con datos, no a ojo."""
    ev, lat = {}, []
    try:
        with open(METRICAS, encoding='utf-8') as f:
            for line in f.readlines()[-3000:]:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if time.time() - d.get('t', 0) > 86400:
                    continue
                ev[d.get('e')] = ev.get(d.get('e'), 0) + 1
                if d.get('e') == 'respuesta' and 's' in d:
                    lat.append(d['s'])
    except OSError:
        return {}
    lat.sort()
    return {'eventos': ev, 'segundos_hasta_que_habla_mediana': lat[len(lat) // 2] if lat else None,
            'segundos_p90': lat[int(len(lat) * .9)] if lat else None}


# ───────── alertas: lo que de verdad falla, revisado cada 30 s ─────────
# Solo fallas reales: si usas el conector, el servidor MCP apagado, el túnel caído, el conector en pausa o un encargo
# atorado; y GitHub, Cloudflare o Anthropic con una caída (sus "incidentes parciales" no avisan, para no hacer ruido).
ALERTAS = {}


def problemas():
    e, p = estado(), {}
    loc = e['local']
    if CON_ON and loc['servidor_mcp'] != 'escuchando':
        p['mcp'] = 'El servidor del conector está apagado: tu asistente externo no puede hablar con Claude.'
    if CON_ON and loc['en_pausa']:
        p['pausa'] = 'El conector está en pausa.'
    if CON_ON and 'conexiones' not in loc['tunel']:
        p['tunel'] = f"El túnel de Cloudflare está {loc['tunel']}: tu asistente externo no llega a tu compu."
    for j in loc['encargos_en_curso']:
        if j.get('atorado'):
            p[f"atorado:{j.get('id')}"] = f"Un encargo del conector se quedó atorado: {j.get('titulo', '')}"
    for k, v in e['publico'].items():
        if re.search(r'outage|major|critical', str(v), re.I):
            p[f'pub:{k}'] = f"{k.capitalize()} reporta una caída: {v}."
    return p


def alert_loop():
    time.sleep(5)
    while True:
        try:
            now = problemas()
            ALERTAS.clear()
            ALERTAS.update(now)
        except Exception as e:  # el vigilante de alertas nunca se cae
            print('alertas:', e, flush=True)
        time.sleep(30)


# ───────── el asistente habla primero ─────────
# Cuando llegas a la compu, antes de una junta, si llevas horas sin pausa y al final del día, te habla él solo: proactivo y
# amigo. Nunca de noche, nunca con "solo con la tecla" (gente alrededor), nunca en modo silencio (`orion-silencio`), con un
# tope al día y una pausa entre avisos. Se apaga con config.funciones.proactivo = false.
# Los números viven en proactivo.json (se crea solo); el estado del día, en proactivo-estado.json.
PRO_CFG, PRO_EST, SILENCIO = (str(DATA / f) for f in ('proactivo.json', 'proactivo-estado.json', 'silencio'))
PRO_DEF = {'noche': [23, 8], 'max_dia': 8, 'pausa_min': 40, 'descanso_horas': 3, 'cierre_desde': 19, 'junta_min': 10,
           'regreso_horas': 2, 'encargos_a_la_vez': 1,
           'holograma': True, 'holograma_segundos': 10}  # holograma: False lo apaga; segundos que se queda antes de irse
PRO = {'cola': [], 'dado': {}, 'n': 0, 'racha': 0, 'descanso': False, 'ausente': 0, 'agenda': [], 'agenda_t': 0, 'app': 0}
pro_lock = threading.Lock()
HABLA = f'[{A} habla primero ({U} no te habló): '


def pro_cfg():
    if not os.path.exists(PRO_CFG):
        with open(PRO_CFG, 'w', encoding='utf-8') as f:
            json.dump(PRO_DEF, f, indent=1)
    return {**PRO_DEF, **(read_json(PRO_CFG) or {})}


def pro_est(now=None):
    e, hoy = read_json(PRO_EST) or {}, time.strftime('%Y-%m-%d', time.localtime(now))
    return e if e.get('dia') == hoy else {'dia': hoy, 'n': 0, 'min': 0, 'avisadas': []}


def pro_guardar(e):
    write_json(PRO_EST, e)


inactivo = PL.inactivo_seg  # segundos desde tu último teclazo o movimiento del mouse (sin permisos ni cámara)


def silenciado(c, now=None):
    h = time.localtime(now).tm_hour
    a, b = c['noche']
    try:
        hasta = float(open(SILENCIO, encoding='utf-8').read())
    except (OSError, ValueError):
        hasta = 0
    return ((h >= a or h < b) if a > b else a <= h < b) or (now or time.time()) < hasta


def proponer(clave, texto, urgente=False, full=False, now=None, ventana=None):
    """Deja listo algo que el asistente dirá por su cuenta; la app lo recoge en su siguiente vuelta (cada 15 s) si te está oyendo."""
    c, e, now = pro_cfg(), pro_est(), now or time.time()
    if silenciado(c, now) or e['n'] >= c['max_dia'] or clave in e['avisadas'] or now - PRO['app'] > 60:
        return False
    if not urgente and now - e.get('ultimo', 0) < c['pausa_min'] * 60:
        return False
    with pro_lock:
        if any(x['clave'] == clave for x in PRO['cola']):
            return False
        PRO['cola'].append({'clave': clave, 'texto': HABLA + texto + '] ', 'full': full, 't': time.time(), 'ventana': ventana})
    return True


def pro_sacar():
    """Lo que la app debe decir ya (o None). Lo viejo (más de 3 min esperando) se tira: ya no viene al caso."""
    with pro_lock:
        PRO['cola'] = [x for x in PRO['cola'] if time.time() - x['t'] < 180]
        if not PRO['cola'] or voz_lock.locked():
            return None
        x = PRO['cola'].pop(0)
        PRO['n'] += 1
        PRO['dado'][PRO['n']] = x
    e = pro_est()
    e['n'] += 1
    e['ultimo'] = time.time()
    e['avisadas'].append(x['clave'])
    pro_guardar(e)
    return PRO['n']


def agenda():
    """Tus eventos de hoy (Google Calendar, con haiku y solo esa herramienta), cada 2 h de 6 am a 9 pm."""
    PRO['agenda_t'] = time.time()
    pedido = (f'Usa mcp__claude_ai_Google_Calendar__list_events para traer los eventos de HOY ({time.strftime("%Y-%m-%d")}, '
              f'zona horaria UTC{time.strftime("%z")}) de su calendario principal. Responde SOLO un JSON, sin texto extra: '
              '[{"titulo": "...", "inicio": "HH:MM"}] con los que tienen hora (sin los de todo el día). Si no hay, responde [].')
    try:
        r = subprocess.run([CLAUDE, '-p', '--model', 'haiku', '--setting-sources', '', '--permission-mode', 'dontAsk',
                            '--allowedTools', 'mcp__claude_ai_Google_Calendar__list_events', '--no-session-persistence'],
                           input=pedido, capture_output=True, text=True, encoding='utf-8', timeout=180,
                           cwd=os.path.expanduser('~'), env=env_claude())
        evs = json.loads(re.search(r'\[.*\]', r.stdout, re.S).group(0))
        PRO['agenda'] = [{'titulo': str(x['titulo'])[:80], 'inicio': x['inicio']} for x in evs if re.match(r'^\d\d?:\d\d$', str(x.get('inicio')))]
        PRO['agenda_ok'] = time.time()
    except (OSError, subprocess.TimeoutExpired, AttributeError, ValueError, KeyError, TypeError) as e:
        vlog_srv(f'no pude leer la agenda: {e}')


def revisar(now=None, idle=None):
    """Cada 20 s: ¿hay algo que valga la pena decirte sin que preguntes?"""
    now, c, e = now or time.time(), pro_cfg(), pro_est()
    idle = inactivo() if idle is None else idle
    lt = time.localtime(now)
    if idle >= 600:  # 10 min sin tocar la compu: se acaba la racha de trabajo
        PRO['racha'], PRO['descanso'] = 0, False
    elif not PRO['racha']:
        PRO['racha'] = now - idle
    if idle >= 1800 and not PRO['ausente']:
        PRO['ausente'] = now - idle
    if 6 <= lt.tm_hour < 21 and now - PRO['agenda_t'] > 7200:
        threading.Thread(target=agenda, daemon=True).start()
    if CENT['on']:
        if now - CENT['desde'] > 8 * 3600:
            centinela(False, '8 horas')
        return  # vigilando: nada de saludos ni resúmenes a quien se siente en tu compu
    if idle > 300:
        return
    e['min'] = e.get('min', 0) + 20 / 60
    pro_guardar(e)
    for x in encargos():  # un encargo terminó: te lo dice en cuanto se pueda (si estabas fuera, al volver)
        if x.get('estado') in ('listo', 'falló') and not x.get('avisado'):
            ok = proponer(f"encargo-voz:{x['id']}", f"terminaste el encargo que te pidió («{x['pedido'][:150]}»): quedó "
                          f"{x['estado']}. Tu resumen: {x.get('resultado', '')[:700]}. Cuéntaselo en una o dos frases; si "
                          'quiere el detalle, ofrécele leerlo (orion-encargo ver).', urgente=True, now=now)
            if ok:
                x['avisado'] = True
                guardar_encargo(x)
    try:
        mac_alertas(now, lt)
        cl = clima() if 7 <= lt.tm_hour < 21 else None
        if cl and cl['llueve_a'] is not None and 0 <= cl['llueve_a'] - lt.tm_hour <= 2:
            proponer(f"lluvia:{time.strftime('%Y-%m-%d', lt)}", f"según el pronóstico va a llover en {cl['ciudad']} como a las "
                     f"{cl['llueve_a']}:00. Avísale en una frase, por si va a salir.", now=now, ventana={'tipo': 'clima', **cl})
    except Exception as e:  # la compu o el clima nunca tumban los demás avisos
        print('mac/clima:', e, flush=True)
    regreso, PRO['ausente'] = (PRO['ausente'] if idle < 60 else 0), (0 if idle < 60 else PRO['ausente'])
    for ev in PRO['agenda']:
        h, m = map(int, ev['inicio'].split(':'))
        faltan = (time.mktime(lt[:3] + (h, m, 0) + lt[6:]) - now) / 60
        if 0 < faltan <= c['junta_min']:
            proponer(f"junta:{ev['inicio']}:{ev['titulo']}", f'en {round(faltan)} minutos empieza «{ev["titulo"]}» '
                     f'({ev["inicio"]}). Avísale en una frase corta, como amigo.', urgente=True, now=now,
                     ventana={'tipo': 'junta', 'titulo': ev['titulo'], 'inicio': ev['inicio'], 'faltan': round(faltan)})
    if idle < 60 and lt.tm_hour >= 5 and 'saludo' not in e['avisadas'] and resumen_pendiente():
        return proponer('saludo', f'{U} acaba de llegar a su compu. Salúdalo tú primero, con la energía de la hora. Si en '
                        'tu memoria hay algo que le preocupaba o tenía pendiente, pregúntale cómo salió.', urgente=True, now=now,
                        ventana={'tipo': 'dia', 'modo': 'saludo'})
    if regreso and now - regreso >= c['regreso_horas'] * 3600:
        horas = round((now - regreso) / 3600)
        return proponer(f'regreso:{int(regreso)}', datos_resumen(regreso, f'{U} regresó a su compu tras {horas} h fuera.')
                        + 'Dale la bienvenida en una frase y cuéntale solo lo importante que pasó mientras no estaba.',
                        urgente=True, full=True, now=now, ventana={'tipo': 'dia', 'modo': 'regreso', 'horas': horas})
    if PRO['racha'] and not PRO['descanso'] and now - PRO['racha'] > c['descanso_horas'] * 3600:
        PRO['descanso'] = proponer(f"descanso:{int(PRO['racha'])}", f"{U} lleva {round((now - PRO['racha']) / 3600)} "
                                   'horas seguidas en la compu sin pausa. Sugiérele como amigo, en una frase y sin sermón, una '
                                   'pausa corta (agua, estirarse, caminar).', now=now)
        return
    if lt.tm_hour >= c['cierre_desde'] and e.get('min', 0) >= 120 and 'cierre' not in e['avisadas']:
        proponer('cierre', f'ya es tarde y {U} trabajó buena parte del día. Pregúntale como amigo, en una frase, cómo le '
                 'fue hoy. Si te cuenta algo que le preocupa o que tiene pendiente, mañana pregúntale cómo salió.', now=now)


def proactivo_loop():
    time.sleep(20)
    while True:
        RAPIDO.apagar(si_quieto=120)  # el haiku de las manos no se queda prendido de más
        try:
            if fun('proactivo'):
                revisar()
        except Exception as e:  # el que habla primero nunca tumba al servidor
            print('proactivo:', e, flush=True)
        time.sleep(20)


# ───────── el oído para navegadores (Windows, o la página con ?voz-web): Vosk, todo local ─────────
# La página manda trozos de ~200 ms de PCM s16le mono a 16 kHz. Dormido, un reconocedor con gramática de dos palabras
# (la de despertar y [unk]) que casi no gasta; despierto, el reconocedor completo hasta que Vosk cierra la frase. El modelo
# (~40 MB en disco) se carga con el primer trozo y se suelta a los 2 min sin trozos. Opcional: sin vosk o sin el modelo,
# /api/oido/* contesta 503 con cómo instalarlo.
MODELO_VOSK = 'vosk-model-small-es-0.42'
MODELO_DIR = DATA / 'modelos' / MODELO_VOSK
OIDO = {'modelo': None, 't': 0.0, 'ses': {}}
oido_lock = threading.Lock()
DESPIERTO_SEG, FRASE_SEG = 8, 30  # despierto sin oír nada: vuelve a dormir; una frase no dura más que esto
PALABRA_P = plano(PALABRA).split()


class OidoFalta(Exception):
    def __init__(self, error, instalar):
        super().__init__(error)
        self.d = {'error': error, 'instalar': instalar}


def bajar_modelo():
    """Descarga el modelo pequeño de español de Vosk (~40 MB) a ~/.orion/modelos. A mano: python3 server.py --bajar-modelo"""
    import zipfile
    d = DATA / 'modelos'
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (MODELO_VOSK + '.zip.part')
    with urllib.request.urlopen(f'https://alphacephei.com/vosk/models/{MODELO_VOSK}.zip', timeout=60) as r, open(tmp, 'wb') as f:
        shutil.copyfileobj(r, f)
    with zipfile.ZipFile(tmp) as z:
        raiz = d.resolve()
        if any(raiz not in (d / n).resolve().parents and (d / n).resolve() != raiz for n in z.namelist()):
            raise ValueError('el zip trae rutas fuera de su carpeta')
        z.extractall(d)
    tmp.unlink()
    return MODELO_DIR


def _vosk():
    try:
        import vosk
    except ImportError:
        raise OidoFalta('Falta vosk, el reconocedor de voz local.', f'"{sys.executable}" -m pip install vosk')
    if not MODELO_DIR.is_dir():
        raise OidoFalta('Falta el modelo de voz en español (~40 MB).', f'"{sys.executable}" "{PL.SERVIDOR / "server.py"}" --bajar-modelo')
    if OIDO['modelo'] is None:
        vosk.SetLogLevel(-1)
        OIDO['modelo'] = vosk.Model(str(MODELO_DIR))
    return vosk


def sin_palabra(t):
    """La frase sin la palabra de despertar al inicio ("orión pon música" → "pon música")."""
    ws = str(t).split()
    while ws and (plano(ws[0]) in PALABRA_P or plano(ws[0]) in ('oye', 'hola')):
        ws.pop(0)
    return ' '.join(ws)


def _guardar_audio(pcm):
    """La frase que acaba de decir queda como audio fresco (ultimo.wav), para revisar su voz en los "sí"."""
    os.makedirs(AUDIO, mode=0o700, exist_ok=True)
    tmp = os.path.join(AUDIO, 'ultimo.wav.tmp')
    with wave.open(tmp, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(pcm))
    os.replace(tmp, os.path.join(AUDIO, 'ultimo.wav'))


def _dormir(s):
    s['rec'].Reset()
    if s.get('full'):
        s['full'].Reset()
    s.update(despierto=0, habla=0, pcm=bytearray(), oyo=False)


def _con_palabra(t):
    return bool(PALABRA_P) and all(w in plano(t).split() for w in PALABRA_P)


def oido_trozo(sid, pcm, now=None, despierto=False):
    """Un trozo de audio de la sesión `sid`. Contesta lo del contrato: estado, parcial, final y si despertó.
    `despierto` (la página fuera del reposo manda &despierto=1): sin esperar la palabra, el reconocedor completo sigue
    prendido y no se duerme solo; la página decide cuándo rendirse. `final` va tal cual lo oyó Vosk (con la palabra, si la
    dijo); si la frase fue solo la palabra, contesta despierta=True sin final y sigue oyendo."""
    with oido_lock:
        vosk = _vosk()
        now = now or time.time()
        OIDO['t'] = now
        s = OIDO['ses'].get(sid)
        if s is None:
            s = OIDO['ses'][sid] = {'rec': vosk.KaldiRecognizer(OIDO['modelo'], 16000, json.dumps([PALABRA, '[unk]'], ensure_ascii=False)),
                                    'full': None, 'despierto': 0, 'habla': 0, 'pcm': bytearray(), 't': now, 'oyo': False}
        s['t'] = now
        desperto = False
        if not s['despierto']:
            if not despierto:
                fin = s['rec'].AcceptWaveform(pcm)
                t = json.loads(s['rec'].Result() if fin else s['rec'].PartialResult()).get('text' if fin else 'partial', '')
                if not _con_palabra(t):
                    return {'estado': 'dormido', 'parcial': '', 'final': None, 'despierta': False}
                s['rec'].Reset()
                desperto = s['oyo'] = True
            s['full'] = s['full'] or vosk.KaldiRecognizer(OIDO['modelo'], 16000)
            s.update(despierto=now, habla=0, pcm=bytearray())  # el trozo con la palabra también va: lo dicho pegado no se pierde
        s['pcm'] += pcm
        final = parcial = ''
        if s['full'].AcceptWaveform(pcm):
            final = json.loads(s['full'].Result()).get('text', '')
        else:
            parcial = json.loads(s['full'].PartialResult()).get('partial', '')
            if sin_palabra(parcial):
                s['habla'] = now
            if (not s['habla'] and now - s['despierto'] > DESPIERTO_SEG) or now - s['despierto'] > FRASE_SEG:
                final = json.loads(s['full'].FinalResult()).get('text', '')
                if not sin_palabra(final) and not (despierto and _con_palabra(final)):
                    if not despierto:
                        _dormir(s)
                        return {'estado': 'dormido', 'parcial': '', 'final': None, 'despierta': desperto}
                    s['full'].Reset()  # silencio con la página despierta: se tira el audio (no crece) y sigue oyendo
                    s.update(despierto=now, habla=0, pcm=bytearray(), oyo=False)
                    return {'estado': 'despierto', 'parcial': '', 'final': None, 'despierta': desperto}
        if despierto and not s['oyo'] and _con_palabra(final or parcial):  # su nombre con el reconocedor completo (lo interrumpe)
            desperto = s['oyo'] = True
        if final and not sin_palabra(final):  # solo dijo la palabra: despierto y oyendo lo que siga
            s['full'].Reset()
            s.update(despierto=now, habla=0, pcm=bytearray(), oyo=False)
            return {'estado': 'despierto', 'parcial': '', 'final': None, 'despierta': True}
        if final:
            try:
                _guardar_audio(s['pcm'])
            except OSError as e:
                vlog_srv(f'oído: no pude guardar el audio: {e}')
            _dormir(s)
            return {'estado': 'dormido', 'parcial': '', 'final': final, 'despierta': desperto}
        return {'estado': 'escuchando' if s['habla'] else 'despierto', 'parcial': parcial, 'final': None, 'despierta': desperto}


def oido_reset(sid):
    with oido_lock:
        if s := OIDO['ses'].get(sid):
            _dormir(s)


def oido_reap(now=None):
    """Suelta el modelo a los 2 min sin trozos (y las sesiones viejas)."""
    now = now or time.time()
    if OIDO['ses'] and oido_lock.acquire(blocking=False):
        try:
            OIDO['ses'] = {k: v for k, v in OIDO['ses'].items() if now - v['t'] < 120}
            if not OIDO['ses']:
                OIDO['modelo'] = None
        finally:
            oido_lock.release()


# la voz del sistema cambia un poco con el ánimo (la app de Mac hace lo mismo con su voz)
VELOCIDAD = {'emocionado': 1.12, 'nervioso': 1.1, 'enojado': 1.08, 'feliz': 1.05, 'serio': .97, 'preocupado': .95,
             'cansado': .9, 'flojera': .9, 'dormido': .85}


# ───────── difusión a las páginas abiertas ─────────
clients, lock = [], threading.Lock()
LAST = {'t': None, 'notas': 0}


def send(kind, data):
    msg = f'event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'.encode()
    with lock:
        for c in clients:
            c.append(msg)


def log_line(line):
    try:
        d = json.loads(line)
    except ValueError:
        return
    ev = d.get('evento')
    if ev not in LOG_KEEP:
        return
    out = {'evento': ev, 't': d.get('t')}
    out.update({k: d[k] for k in LOG_KEEP[ev] if k in d})
    if ev in ('encargo', 'encargo_terminado'):
        j = read_json(os.path.join(CON, 'encargos', f"{d.get('id')}.json")) or {}
        out['titulo'] = j.get('titulo', '')
    if ev == 'encargo_terminado' and inactivo() < 300:
        proponer(f"externo:{d.get('id')}", f"Tu asistente externo terminó el encargo «{out['titulo'] or d.get('id')}» "
                 f"(quedó: {d.get('estado', '?')}). Díselo en una frase; si quiere detalles, están en el encargo o en Buzón/.",
                 ventana={'tipo': 'externo', 'titulo': out['titulo'] or str(d.get('id')), 'estado': d.get('estado', '?')})
    if ev in ('pregunta', 'encargo', 'deploy_push'):
        LAST['t'] = time.time()  # el asistente externo habló con Claude
    send('log', out)


def watcher():
    logp = os.path.join(CON, 'log.jsonl') if CON_ON else os.devnull
    try:
        pos = os.path.getsize(logp)
    except OSError:
        pos = 0
    seen = notes()
    LAST['notas'] = len(seen)
    page_m = os.path.getmtime(PAGE) if os.path.exists(PAGE) else 0
    next_state = next_app = 0
    while True:
        time.sleep(TICK)
        try:
            # log del conector: solo lo nuevo
            size = os.path.getsize(logp) if os.path.exists(logp) else 0
            if size < pos:
                pos = 0  # se rotó
            if size > pos:
                with open(logp, encoding='utf-8', errors='ignore') as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
                for line in chunk.splitlines():
                    log_line(line)
            # notas nuevas, cambiadas o borradas
            now = notes()
            for rel, m in now.items():
                if seen.get(rel) != m:
                    send('note', {'t': os.path.basename(rel)[:-3], 'd': rel.split('/')[0] if '/' in rel else '',
                                  'nueva': rel not in seen})
            if now.keys() != seen.keys():
                send('graph', {})  # cambió la lista de notas: la página vuelve a pedir el grafo
            seen = now
            LAST['notas'] = len(now)
            pm = os.path.getmtime(PAGE) if os.path.exists(PAGE) else 0
            if pm != page_m:
                page_m = pm
                send('page', {})
            VOZ.reap()
            caras_reap()
            oido_reap()
            PL.soltar_voz()
            # quedé huérfano (la app que me abrió se cerró): me cierro y la nueva abre otro. JARVIS_APP_PID lo pone la app
            if APP_PID and ((os.name != 'nt' and os.getppid() == 1) or (time.time() >= next_app and not PL.vive(APP_PID))):  # sin app (a mano, pruebas) no aplica
                VOZ.stop()
                os._exit(0)
            if APP_PID and time.time() >= next_app:
                next_app = time.time() + 5
            if time.time() >= next_state:
                next_state = time.time() + STATE_EVERY
                with lock:
                    has = bool(clients)
                if has:
                    send('state', state())
        except Exception as e:  # el vigilante nunca se cae
            print('watcher:', e, flush=True)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _ok_host(self):
        # contra DNS rebinding: solo se contesta a la dirección local
        return self.headers.get('Host', '') in (f'127.0.0.1:{PORT}', f'localhost:{PORT}')

    def _origen_ok(self):
        """Sin Origin (la app de Mac) o con el del propio servidor (la página). Cualquier otra web, no."""
        return self.headers.get('Origin') in (None, f'http://127.0.0.1:{PORT}', f'http://localhost:{PORT}')

    def _app(self):
        """Contrato: el encabezado X-Jarvis con el token de ~/.orion/voz.token, y el Origin ausente o el propio."""
        return self._ok_host() and self._origen_ok() and \
            hmac.compare_digest(self.headers.get('X-Jarvis', '').encode('utf-8', 'replace'), token().encode())

    def _reply(self, code, body, ctype):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _archivo(self, ruta, ctype):
        try:
            return self._reply(200, open(ruta, 'rb').read(), ctype)
        except OSError:
            return self._reply(404, b'', 'text/plain')

    def do_GET(self):
        # otra web no puede ni disparar GETs (algunos hacen cosas: /api/holo/prueba, /api/guardia)
        if not self._ok_host() or self._de_afuera() or not self._origen_ok() or self.headers.get('Sec-Fetch-Site') == 'cross-site':
            return self._reply(403, b'', 'text/plain')
        path = self.path.split('?')[0]
        if path == '/':
            try:
                with open(PAGE, 'rb') as f:
                    return self._reply(200, f.read(), 'text/html; charset=utf-8')
            except OSError:
                return self._reply(404, 'No encuentro la página (pagina/orion.html)'.encode(), 'text/plain; charset=utf-8')
        if path == '/api/config':  # para los textos de la página: nombres, funciones y plataforma (nunca rutas ni tokens)
            return self._json({'usuario': U, 'asistente': A, 'palabra': PALABRA, 'funciones': CFG['funciones'], 'plataforma': PL.SO,
                               'conector': CON_ON})
        if path == '/api/vault':
            return self._reply(200, json.dumps(graph(), ensure_ascii=False).encode(), 'application/json; charset=utf-8')
        if path == '/api/centinela':
            return self._json({'on': CENT['on']})
        if path == '/api/events':
            return self._sse()
        if path.startswith('/api/vista/'):  # la captura que pidió, para enseñarla (viven 2 min y se borran)
            f = os.path.basename(urllib.parse.unquote(path[len('/api/vista/'):]))
            ruta = os.path.join(VISTA, f)
            if not re.fullmatch(r'[\w.-]+\.(jpe?g|png)', f) or not os.path.isfile(ruta):
                return self._reply(404, b'', 'text/plain')
            return self._archivo(ruta, 'image/png' if f.endswith('png') else 'image/jpeg')
        if path == '/assets/ual2.glb':  # el boxeador 3D (Quaternius, CC0): solo se descarga al abrir el ring
            return self._archivo(os.path.join(HERE, 'assets', 'ual2.glb'), 'model/gltf-binary')
        if path == '/pelea.js':  # el juego de la pelea: solo se descarga cuando dices "vamos a pelear"
            return self._archivo(os.path.join(HERE, 'pelea.js'), 'text/javascript; charset=utf-8')
        if path == '/voz-cliente.js':  # el oído y la voz para navegadores (Windows o ?voz-web)
            return self._archivo(str(PAGINA / 'voz-cliente.js'), 'text/javascript; charset=utf-8')
        if path == '/api/caras/vistos':  # para `orion-caras vistos`: quién salió en la cámara en vivo (último minuto)
            return self._reply(200, json.dumps(caras_vistos(), ensure_ascii=False).encode(), 'application/json; charset=utf-8')
        if path == '/api/holo/prueba':  # "Probar holograma" del menú de la app: enseña tu agenda real de hoy
            holo('agenda', eventos=PRO['agenda'][:5])
            return self._reply(204, b'', 'text/plain')
        if path == '/api/guardia':  # lo consulta riesgo.py antes de cada herramienta del asistente (solo local)
            q = dict(x.split('=', 1) for x in self.path.partition('?')[2].split('&') if '=' in x)
            u = urllib.parse.unquote_plus
            ok = guardia(u(q.get('nivel', '')), u(q.get('firma', '')), u(q.get('que', '')), q.get('fondo') == '1')
            return self._reply(200, json.dumps({'ok': ok}).encode(), 'application/json')
        if path == '/api/voz/proactivo':  # la app pregunta si hay algo que decir por su cuenta (solo la app: token)
            if not self._app():
                return self._reply(403, b'', 'text/plain')
            PRO['app'] = time.time()
            n = pro_sacar()
            return self._reply(200, json.dumps({'id': n}).encode(), 'application/json') if n else self._reply(204, b'', 'text/plain')
        if path == '/api/estado':
            return self._reply(200, json.dumps(estado(), ensure_ascii=False, indent=1).encode(), 'application/json; charset=utf-8')
        if path == '/voz':  # la página para registrar tu voz: el token de la sesión va adentro, ninguna otra web lo puede leer
            try:
                body = open(os.path.join(HERE, 'voz-registro.html'), encoding='utf-8').read() \
                    .replace('__TOKEN__', VOZWEB_TOKEN).replace('__ASISTENTE__', html.escape(A)).replace('__PALABRA__', html.escape(PALABRA))  # escapado: va en HTML y en JS
            except OSError:
                return self._reply(404, b'', 'text/plain')
            self.send_response(200)
            for k, v in (('Content-Type', 'text/html; charset=utf-8'), ('Cache-Control', 'no-store'),
                         ('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                                     "connect-src 'self'; img-src 'self' data:"),
                         ('Permissions-Policy', 'microphone=(self)')):
                self.send_header(k, v)
            b = body.encode()
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        self._reply(404, b'', 'text/plain')

    def _vozweb(self):
        """Lo que pide la página /voz: el audio llega, se convierte, se saca la huella y se borra (no se guarda audio)."""
        if not self._ok_host() or self.headers.get('Origin') not in (f'http://127.0.0.1:{PORT}', f'http://localhost:{PORT}') \
                or self.headers.get('X-Voz') != VOZWEB_TOKEN:
            return self._reply(403, b'', 'text/plain')
        ruta, _, q = self.path.partition('?')
        accion = ruta.rsplit('/', 1)[-1]
        n = min(int(self.headers.get('Content-Length', 0) or 0), 4_000_000)
        audio = self.rfile.read(n) if n else b''
        if accion == 'orion':  # empieza (o termina, con ?fin) la grabación de tus sí por el oído del asistente
            if 'fin' in q:
                ENROLA['hasta'] = 0
            elif 'ver' not in q:
                ENROLA.update(hasta=time.time() + 150, n=0)
            return self._reply(200, json.dumps({'ok': True, 'n': ENROLA['n'], 'activo': ENROLA['hasta'] > time.time()}).encode(),
                               'application/json; charset=utf-8')
        cmd = {'estado': ['estado', '--json'], 'calibrar': ['calibrar'], 'borrar': ['borrar', '--json']}.get(accion)
        tmp = None
        if accion in ('muestra', 'probar'):
            if not PL.ffmpeg():
                return self._json({'ok': False, 'msg': 'Falta ffmpeg para leer el audio (ver servidor/requisitos.txt).'})
            m = re.search(r'esc=([a-z0-9-]{1,20})', q)
            esc = m.group(1) if m else 'normal'
            os.makedirs(AUDIO, mode=0o700, exist_ok=True)
            tmp = os.path.join(AUDIO, f'web-{time.time()}')
            with open(tmp + '.in', 'wb') as f:
                f.write(audio)
            subprocess.run([PL.ffmpeg(), '-loglevel', 'error', '-y', '-i', tmp + '.in', '-ac', '1', '-ar', '16000', tmp + '.wav'],
                           stdin=subprocess.DEVNULL, timeout=30)
            cmd = ['agregar', tmp + '.wav', esc] if accion == 'muestra' else ['verificar', tmp + '.wav', '--json']
        if not cmd:
            return self._reply(404, b'', 'text/plain')
        try:
            r = subprocess.run(PL.comando('orion-voz', *cmd), capture_output=True, text=True, encoding='utf-8', timeout=180,
                               env=env_claude())
            res = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ''
            json.loads(res)
        except (subprocess.TimeoutExpired, ValueError, IndexError, OSError):
            res = json.dumps({'ok': False, 'msg': 'No pude analizar el audio. ¿Instalaste lo de la huella de voz (requisitos.txt)?'},
                             ensure_ascii=False)
        finally:
            for ext in ('.in', '.wav'):
                if tmp and os.path.exists(tmp + ext):
                    os.remove(tmp + ext)
        self._reply(200, res.encode(), 'application/json; charset=utf-8')

    def _de_afuera(self):
        return any(self.headers.get(h) for h in ('Cf-Connecting-Ip', 'Cf-Ray', 'X-Forwarded-For'))

    def _cuerpo(self, tope):
        n = int(self.headers.get('Content-Length', 0) or 0)
        return self.rfile.read(n) if 0 < n <= tope else None

    def do_POST(self):
        ruta, _, q = self.path.partition('?')
        if ruta == '/orion/voz':
            return self._remota()
        if self._de_afuera():  # por el túnel solo se llega a /orion/voz, aunque alguien cambie la configuración
            return self._reply(403, b'', 'text/plain')
        if ruta == '/api/pelea/fin':  # la página avisa cómo quedó la pelea
            n = min(int(self.headers.get('Content-Length', 0) or 0), 4000)
            if not self._ok_host() or not self._origen_ok():
                return self._reply(403, b'', 'text/plain')
            try:
                pelea_resultado(json.loads(self.rfile.read(n) or b'{}'))
            except (ValueError, AttributeError):
                pass
            return self._reply(204, b'', 'text/plain')
        if ruta == '/api/diagrama/fondo':  # jalaste una caja con las dos manos: esa parte, más a fondo
            n = int(self.headers.get('Content-Length', 0) or 0)
            if not self._ok_host() or not self._origen_ok() or not 0 < n <= 4000:
                return self._reply(403, b'', 'text/plain')
            try:
                b = json.loads(self.rfile.read(n))
                args = (str(b['titulo'])[:70], str(b['nodo'])[:40], str(b.get('nota', ''))[:80])
            except (ValueError, KeyError, TypeError):
                return self._reply(400, b'', 'text/plain')
            threading.Thread(target=diagrama_fondo, args=args, daemon=True).start()
            return self._reply(202, b'', 'text/plain')
        if ruta == '/api/centinela/error':  # la página no pudo abrir la cámara: el centinela no se queda prendido de mentiras
            if not self._ok_host() or not self._origen_ok():
                return self._reply(403, b'', 'text/plain')
            if CENT['on']:
                centinela(False, 'no pude abrir la cámara')
            return self._reply(204, b'', 'text/plain')
        if ruta == '/api/caras/quien':  # la página del holograma manda el recorte de una cara (solo mientras está en vivo)
            n = int(self.headers.get('Content-Length', 0) or 0)
            if not fun('caras') or not self._ok_host() or not self._origen_ok() \
                    or (time.time() > CARAS['hasta'] and not CENT['on']) \
                    or not 0 < n <= 400_000 or self.headers.get('Content-Type') != 'image/jpeg':
                return self._reply(403, b'', 'text/plain')
            if CENT['on']:  # el reconocedor vive mientras haya caras y se apaga 30 s después
                CARAS['hasta'] = max(CARAS['hasta'], time.time() + 10)
            r = caras_quien(self.rfile.read(n), self.headers.get('X-Cara', '0'))
            if CENT['on'] and r.get('nombre') is not None:
                centinela_vio(r['nombre'])
            return self._reply(200, json.dumps(r, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
        if ruta.startswith('/api/voz/web/'):
            return self._vozweb()
        # de aquí en adelante, solo la app o la página del propio servidor, con el token (contrato: Autenticación)
        if ruta not in ('/api/voz', '/api/voz/prep', '/api/voz/corta', '/api/oido/trozo', '/api/oido/reset', '/api/habla') \
                or not self._app():
            return self._reply(403, b'', 'text/plain')
        if ruta.startswith('/api/oido/'):
            sid = (urllib.parse.parse_qs(q).get('s') or ['web'])[0][:40]
            try:
                if ruta == '/api/oido/reset':
                    oido_reset(sid)
                    return self._reply(204, b'', 'text/plain')
                pcm = self._cuerpo(64_000)
                if pcm is None:
                    return self._reply(400, b'', 'text/plain')
                return self._json(oido_trozo(sid, pcm, despierto=urllib.parse.parse_qs(q).get('despierto') == ['1']))
            except OidoFalta as e:
                return self._reply(503, json.dumps(e.d, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
        if ruta == '/api/habla':
            try:
                b = json.loads(self._cuerpo(20_000) or b'')
                texto = hablable(str(b.get('texto', '')))[:2000]
                vel = VELOCIDAD.get(str(b.get('animo', '')), 1.0)
            except (ValueError, AttributeError, TypeError):
                return self._reply(400, b'', 'text/plain')
            if not texto:
                return self._reply(400, b'', 'text/plain')
            wav = PL.hablar_wav(texto, CFG['voz'].get(PL.SO), vel)
            return self._reply(200, wav, 'audio/wav') if wav else \
                self._reply(503, json.dumps({'error': 'La voz del sistema no contestó.'}, ensure_ascii=False).encode(),
                            'application/json; charset=utf-8')
        if ruta == '/api/voz/corta':
            VOZ.corta()
            return self._reply(204, b'', 'text/plain')
        if ruta == '/api/voz/prep':
            if voz_lock.acquire(blocking=False):
                try:
                    VOZ.prep(full=resumen_pendiente())  # el resumen de la mañana usa tu agenda: se prende con conectores
                finally:
                    voz_lock.release()
            return self._reply(204, b'', 'text/plain')
        try:
            n = min(int(self.headers.get('Content-Length', 0)), 20_000)
            body = json.loads(self.rfile.read(n))
            texto = str(body.get('texto', '')).strip()[:4000]
            pro = PRO['dado'].pop(body.get('proactivo'), None)  # lo que dice por su cuenta lo arma el servidor, no la app
            # la app de Mac manda lo que tienes al frente; si no viene, o viene vacío fuera de Mac, se pregunta al sistema
            VOZ.frente = '' if pro else al_frente(body.get('frente') or ('' if 'frente' in body and PL.SO == 'mac' else PL.ventana_frente()))
        except (ValueError, AttributeError, TypeError):
            return self._reply(400, b'', 'text/plain')
        if not texto and not pro:
            return self._reply(400, b'', 'text/plain')
        if not voz_lock.acquire(timeout=5):  # si lo acabas de interrumpir, la respuesta vieja tarda un instante en soltarlo
            return self._reply(409, 'Sigo con lo anterior.'.encode(), 'text/plain; charset=utf-8')
        try:
            self._voz(pro['texto'] if pro else texto, pro)
        finally:
            voz_lock.release()

    def _remota(self):
        """El asistente desde el iPhone o los AirPods ("Oye Siri, …"): el atajo manda lo que dictaste y Siri lee la respuesta.
        Sin audio no hay voz que verificar, así que desde aquí nada riesgoso se confirma. Se prende con config.funciones.remota."""
        if not fun('remota'):
            return self._reply(404, b'', 'text/plain')
        now = time.time()
        REMOTA['malos'] = [t for t in REMOTA['malos'] if now - t < 600]
        REMOTA['pedidos'] = [t for t in REMOTA['pedidos'] if now - t < 3600]
        if len(REMOTA['malos']) >= 5 or len(REMOTA['pedidos']) >= 40:  # alguien probando tokens, o demasiado uso
            return self._reply(429, b'', 'text/plain')
        auth = self.headers.get('Authorization', '')
        if not hmac.compare_digest(auth.encode('utf-8', 'replace'), ('Bearer ' + token_remoto()).encode()):
            REMOTA['malos'].append(now)
            vlog_srv('iPhone: token equivocado')
            return self._reply(403, b'', 'text/plain')
        try:
            n = min(int(self.headers.get('Content-Length', 0)), 20_000)
            texto = str(json.loads(self.rfile.read(n)).get('texto', '')).strip()[:2000]
        except (ValueError, AttributeError, TypeError):
            return self._reply(400, b'', 'text/plain')
        if not texto:
            return self._reply(400, b'', 'text/plain')
        REMOTA['pedidos'].append(now)
        if not voz_lock.acquire(timeout=20):
            return self._json({'texto': 'Ando ocupado con lo de la compu. Dame un momento y repítemelo.'})
        said = []
        try:
            if not voz_count():
                return self._json({'texto': f'Ya llegué al tope de {VOZ_CAP} pláticas de hoy.'})
            VOZ.frente, VOZ.animo = '', animo(texto)
            send('voz', {'estado': 'piensa', 'animo': VOZ.animo[0]})
            VOZ.ask(f'[{U} te habla desde el iPhone (Siri te lee en voz alta): contesta corto. No hay voz para confirmar, así '
                    'que lo riesgoso no lo hagas; dile que lo dejas para cuando esté en la compu. Si algo tardaría más de un '
                    'minuto, usa orion-encargo.] ' + extras_rapidos(texto) + texto, said.append,
                    full=bool(FULL.search(texto) and NECESITA_CONECTORES.search(texto)))
            r = ''.join(said).strip()
            PLATICA.append((texto, r[:1500]))
            guardar_platica(texto, r)
            return self._json({'texto': hablable(r) or 'Listo.'})
        except OSError:
            return None
        finally:
            voz_lock.release()
            send('voz', {'estado': 'listo'})

    def _json(self, d):
        return self._reply(200, json.dumps(d, ensure_ascii=False).encode(), 'application/json; charset=utf-8')

    def _voz(self, texto, pro=None):
        if time.time() < ENROLA['hasta']:  # modo muestras: lo que le digas se vuelve muestra de tu voz, no va a Claude
            return self._reply(204, b'', 'text/plain') if pro else self._muestra_orion()
        if not pro and not voz_count():
            return self._reply(200, (json.dumps({'t': f'Ya llegué al tope de {VOZ_CAP} pláticas de hoy; mañana sigo.'},
                                                ensure_ascii=False) + '\n').encode(), 'application/x-ndjson; charset=utf-8')
        di = lambda t: self._reply(200, (json.dumps({'t': t}, ensure_ascii=False) + '\n').encode(), 'application/x-ndjson; charset=utf-8')
        if not pro and CENT['on']:  # vigilando: solo tu voz lo apaga; cualquier otra no saca nada del asistente
            if tu_voz()[0]:
                centinela(False, 'tu voz')
                if CENTINELA_FIN.search(texto) or CENTINELA_PIDE.match(texto):
                    return di('Ya llegaste. Apagué el modo centinela; todo tranquilo.')
            else:
                centinela_vio('')
                return di(f'Estoy en modo centinela y esa voz no es la de {U}. Ya le avisé.')
        if not pro and fun('manos') and MANOS_PIDE.match(texto):  # tus manos sobre los hologramas: la cámara solo mientras lo usas
            send('holo', {'tipo': 'manos', 'on': True})
            threading.Thread(target=lambda: (RAPIDO.prender(), RAPIDO.preguntar('Responde solo: ok', 30)), daemon=True).start()  # el primero ya va caliente
            return di('Listo, usa tus manos: pellizca una ventana para moverla, aviéntala para quitarla, y jala una caja '
                      'con las dos manos para verla más a fondo.')
        if not pro and fun('manos') and CUERDAS_PIDE.match(texto):  # la mesa de las manos con cuerdas de luz
            CUERDAS['on'] = True
            send('holo', {'tipo': 'manos', 'on': True})
            send('holo', {'tipo': 'cuerdas', 'on': True})
            return di('Modo música. Junta dos pellizcos y estira una cuerda; luego crúzala con el dedo. Di guitarra, '
                      'distorsión o sintetizador para cambiar.')
        if not pro and CUERDAS['on'] and (ins := next((k for k, r in CUERDAS_INS.items() if r.match(texto)), None)):
            send('holo', {'tipo': 'cuerdas', 'ins': ins})
            return di({'limpia': 'Guitarra limpia.', 'dist': 'Distorsión. A darle.', 'synth': 'Sintetizador.'}[ins])
        if not pro and CUERDAS['on'] and CUERDAS_FIN.match(texto):
            CUERDAS['on'] = False
            send('holo', {'tipo': 'cuerdas', 'on': False})
            return di('Va, guardé las cuerdas.')
        if not pro and MANOS_FIN.match(texto):
            CUERDAS['on'] = False
            send('holo', {'tipo': 'manos', 'on': False})
            RAPIDO.apagar()
            return di('Va, apagué las manos.')
        if not pro and fun('centinela') and CENTINELA_PIDE.match(texto):
            centinela(True, 'lo pediste')
            return di('Modo centinela. Vigilo tu compu con la cámara; si se sienta alguien que no eres tú, te aviso. '
                      'Para apagarlo, di «ya llegué».')
        if not pro and fun('pelea') and PELEA_PIDE.match(texto):  # "vamos a pelear": el ring se abre al instante
            PELEA['hasta'] = time.time() + 200
            holo('pelea')
            return self._reply(200, (json.dumps({'t': RETO[int(time.time()) % len(RETO)]}, ensure_ascii=False) + '\n').encode(),
                               'application/x-ndjson; charset=utf-8')
        if not pro and time.time() < PELEA['hasta'] and PELEA_FIN.match(texto):  # "me rindo" en plena pelea
            send('holo', {'tipo': 'cerrar'})
            return self._reply(200, (json.dumps({'t': 'Va, te rendiste. Anotado.'}, ensure_ascii=False) + '\n').encode(), 'application/x-ndjson; charset=utf-8')
        if not pro and time.time() - HOLO['t'] < 120 and CIERRA_HOLO.match(texto):  # "quítalo": al instante, sin Claude
            HOLO['t'] = 0
            send('holo', {'tipo': 'cerrar'})
            return self._reply(200, (json.dumps({'t': 'Listo.'}, ensure_ascii=False) + '\n').encode(), 'application/x-ndjson; charset=utf-8')
        dicho = '' if pro else texto  # lo que el asistente dijo por su cuenta no cuenta como algo que dijo la persona
        if not pro:
            nota = confirm_gate(texto)
            if nota is None and not SI.match(texto):
                notar_presencia()
            texto = (nota or '') + texto
        VOZ.animo = animo('' if pro else dicho)
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            self.wfile.write((json.dumps({'a': VOZ.animo[0]}, ensure_ascii=False) + '\n').encode())  # la voz cambia con el ánimo
        except OSError:
            pass
        send('voz', {'estado': 'piensa', 'animo': VOZ.animo[0]})

        said = []

        gone = []

        def write(t):
            said.append(t)
            if gone:
                return
            try:
                self.wfile.write((json.dumps({'t': t}, ensure_ascii=False) + '\n').encode())
                self.wfile.flush()
            except OSError:  # la app colgó (la interrumpieron): Claude deja esa respuesta y sigue despierto
                gone.append(1)
                VOZ.corta()
        try:
            extra, pendiente_resumen = '', False
            if not pro and PERDI.search(texto):  # "¿qué me perdí?": lo que pasó desde la última plática
                extra = datos_resumen(CHAT['t'] or time.time() - 18 * 3600, 'Te pidió ponerlo al día.')
            elif resumen_pendiente() and (not pro or pro['clave'] == 'saludo'):
                r = read_json(RESUMEN_FILE) or {}
                extra = datos_resumen(max(r.get('t', 0), time.time() - 36 * 3600),
                                      'RESUMEN DE LA MAÑANA: es su primera plática de hoy. Si solo saludó o pidió el '
                                      'resumen, dáselo; si pidió otra cosa, hazla primero y al final pregúntale en una '
                                      'frase si quiere el resumen del día.')
                pendiente_resumen = True
            rapido = '' if pro else extras_rapidos(texto)
            if 'agenda de HOY' in rapido:
                holo('agenda', eventos=PRO['agenda'][:5])
            if 'estado de sus sistemas' in rapido:
                holo('estado', items=estado_items())
            if f'estado de {EQUIPO}' in rapido:
                holo('mac', **mac_estado())
            if 'el clima, ya consultado' in rapido:
                holo('clima', **clima())
            if pro and pro.get('ventana'):  # la junta, el asistente externo, tu día: lo que dice por su cuenta trae su ventana
                v = dict(pro['ventana'])
                if v['tipo'] == 'dia':
                    v.update(clima=clima(), eventos=PRO['agenda'][:5], fallas=list(ALERTAS.values())[:3],
                             encargos=[{'n': x['id'], 'estado': x['estado'], 'pedido': x['pedido'][:70]} for x in encargos()[-3:]
                                       if x.get('estado') in ('en cola', 'trabajando', 'listo') and not x.get('avisado')])
                holo(aviso=True, **v)
            if pro and pro['clave'].startswith('encargo-voz:'):
                e = read_json(os.path.join(ENCARGOS, f"{int(pro['clave'].split(':')[1]):04d}.json")) or {}
                holo('encargo', n=e.get('id'), estado=e.get('estado', 'listo'), pedido=e.get('pedido', '')[:160],
                     texto=(e.get('resultado') or '')[:320], segundos=round(e['fin'] - e['inicio']) if e.get('fin') and e.get('inicio') else None,
                     aviso=True)
            conectores = FULL.search(texto) and ('agenda de HOY' not in rapido or NECESITA_CONECTORES.search(texto))
            VOZ.ask(extra + rapido + texto, write, full=bool(extra or (pro and pro['full']) or conectores), largo=bool(extra))
            if pendiente_resumen and ''.join(said).strip():  # solo si de verdad te lo dio (si Claude falla, mañana no se pierde)
                with open(RESUMEN_FILE, 'w') as f:
                    json.dump({'fecha': time.strftime('%Y-%m-%d'), 't': time.time()}, f)
            PLATICA.append((dicho, ''.join(said).strip()[:1500]))
            guardar_platica(dicho, ''.join(said).strip())
            # si Claude mismo pidió confirmación (antes de que el guardia lo frenara), el próximo "sí" la destraba
            if PREGUNTA_SI.search(''.join(said)[-300:]) and not GUARD['pend']:
                GUARD['pend'] = {'nivel': 'generico', 'firma': '', 't': time.time()}  # su sí abre la ventana, nunca algo alto
        except OSError:  # la app colgó porque la interrumpieron: se corta esta respuesta
            VOZ.stop()
        finally:
            send('voz', {'estado': 'listo'})

    def _muestra_orion(self):
        a = os.path.join(AUDIO, 'ultimo.wav')
        res = {'ok': False, 'msg': 'No me llegó el audio. Repítelo.'}
        if os.path.exists(a) and time.time() - os.path.getmtime(a) < 15:
            try:
                r = subprocess.run(PL.comando('orion-voz', 'agregar', a, 'si-orion'), capture_output=True, text=True,
                                   encoding='utf-8', timeout=60, env=env_claude())
                res = json.loads(r.stdout.strip().splitlines()[-1])
            except (subprocess.TimeoutExpired, ValueError, IndexError, OSError):
                pass
        if res.get('ok'):
            ENROLA['n'] += 1
        dicho = f"Quedó, van {ENROLA['n']}." if res.get('ok') else res.get('msg', 'No quedó, repítelo.')
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
        self.end_headers()
        self.wfile.write((json.dumps({'t': dicho}, ensure_ascii=False) + '\n').encode())

    def _sse(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        q = [f'event: state\ndata: {json.dumps(state(), ensure_ascii=False)}\n\n'.encode()]
        with lock:
            clients.append(q)
        try:
            idle = 0
            while True:
                with lock:
                    out, q[:] = q[:], []
                if out:
                    self.wfile.write(b''.join(out))
                    self.wfile.flush()
                    idle = 0
                elif (idle := idle + 1) > 150:  # latido cada ~15 s para saber si la página sigue ahí
                    self.wfile.write(b': .\n\n')
                    self.wfile.flush()
                    idle = 0
                time.sleep(.1)
        except OSError:
            pass
        finally:
            with lock:
                clients.remove(q)


if __name__ == '__main__':
    if sys.argv[1:] == ['--bajar-modelo']:  # el modelo de Vosk para /api/oido (~40 MB), solo cuando lo pides
        print(f'Bajando {MODELO_VOSK} a {DATA / "modelos"}…', flush=True)
        print('Listo:', bajar_modelo())
        sys.exit(0)
    token()  # la app lo lee para poder hablar con /api/voz
    token_remoto()
    shims()
    threading.Thread(target=watcher, daemon=True).start()
    threading.Thread(target=alert_loop, daemon=True).start()
    threading.Thread(target=proactivo_loop, daemon=True).start()
    threading.Thread(target=encargos_loop, daemon=True).start()
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    srv.daemon_threads = True
    print(f'{A} en http://127.0.0.1:{PORT} (datos en {DATA})', flush=True)
    srv.serve_forever()
