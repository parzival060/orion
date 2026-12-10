#!/usr/bin/env python3
"""Dónde viven las cosas y cómo se hacen en cada sistema (Mac, Windows y, a lo que alcance, Linux).
Solo biblioteca estándar: subprocess en Mac y Linux, ctypes y PowerShell en Windows. El servidor y los comandos de
servidor/bin llaman a estas funciones en vez de a comandos de un sistema en particular.

Configuración: ~/.orion/config.json (o $ORION_HOME/config.json, para pruebas). Ahí mismo van todos los datos."""
import json, os, queue, re, shutil, subprocess, sys, tempfile, threading, time
from pathlib import Path

SO = 'mac' if sys.platform == 'darwin' else 'windows' if os.name == 'nt' else 'linux'
ORION = Path(os.environ.get('ORION_HOME') or Path.home() / '.orion')
SERVIDOR = Path(__file__).resolve().parent
BIN = SERVIDOR / 'bin'

DEF = {
    'usuario': 'amigo', 'asistente': 'Orión', 'palabra': '', 'vault': '', 'puerto': 8791,
    'ciudad': {'nombre': 'Monterrey', 'lat': 25.67, 'lon': -100.31},
    'voz': {'mac': 'Juan (Enhanced)', 'windows': 'Microsoft Raul'},
    'sensibles': [], 'conector': {'puerto': 8787, 'activo': False},
    'funciones': {'proactivo': True, 'holograma': True, 'centinela': True, 'pelea': True,
                  'manos': True, 'caras': True, 'remota': False, 'clima': True},
}


def config():
    """La configuración con sus valores por defecto. Si falta el archivo, deja un config.ejemplo.json para llenarlo."""
    ORION.mkdir(parents=True, exist_ok=True)
    f = ORION / 'config.json'
    try:
        c = json.loads(f.read_text(encoding='utf-8'))
    except FileNotFoundError:
        c = {}
        ej = ORION / 'config.ejemplo.json'
        if not ej.exists():
            ej.write_text(json.dumps({**DEF, 'usuario': 'Ana', 'palabra': 'orión'}, ensure_ascii=False, indent=2), encoding='utf-8')
    except ValueError as e:
        print(f'config.json no es JSON válido ({e}); uso los valores por defecto', file=sys.stderr)
        c = {}
    out = {**DEF, **c}
    for k in ('ciudad', 'voz', 'conector', 'funciones'):
        out[k] = {**DEF[k], **(c.get(k) or {})}
    out['palabra'] = (c.get('palabra') or out['asistente']).strip().lower()
    out['sensibles'] = [str(s) for s in out.get('sensibles') or [] if str(s).strip()]
    return out


def sensibles_re(lista):
    """Las palabras o regex de config.sensibles en una sola regex (None si no hay). Una regex inválida va literal."""
    partes = []
    for s in lista or []:
        try:
            re.compile(s)
            partes.append(f'(?:{s})')
        except re.error:
            partes.append(re.escape(s))
    return re.compile('|'.join(partes), re.I) if partes else None


# ───────── utilidades ─────────
def _sale(*cmd, timeout=10, entrada=None, env=None):
    """La salida de un comando como texto ('' si no existe, falla o se tarda)."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
                              input=entrada, env=env, stdin=None if entrada is not None else subprocess.DEVNULL).stdout or ''
    except (OSError, subprocess.SubprocessError):
        return ''


def _ps(script, timeout=20, **vars):
    """PowerShell en Windows. Los textos van por variables de entorno ($env:ORION_X), así nada se rompe con comillas."""
    env = dict(os.environ, **{f'ORION_{k.upper()}': str(v) for k, v in vars.items()})
    return _sale('powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script,
                 timeout=timeout, env=env)


def _jxa(script, *args, timeout=10):
    return _sale('osascript', '-l', 'JavaScript', '-e', script, *args, timeout=timeout).strip()


def linea_con_tope(f, seg):
    """Una línea de un pipe con tope de tiempo (select no sirve con pipes en Windows). None si no llegó a tiempo:
    quien llama debe matar el proceso, porque el hilo sigue esperando esa línea."""
    q = queue.Queue(1)
    threading.Thread(target=lambda: q.put(f.readline()), daemon=True).start()
    try:
        return q.get(timeout=seg)
    except queue.Empty:
        return None


def ejecutable(nombre, *extra):
    """La ruta de un programa: el PATH primero y luego las carpetas típicas (la app de escritorio arranca con un PATH corto)."""
    if p := shutil.which(nombre):
        return p
    for d in ('/opt/homebrew/bin', '/usr/local/bin', str(Path.home() / '.local' / 'bin'), *extra):
        for n in (nombre, nombre + '.exe'):
            if os.path.isfile(os.path.join(d, n)):
                return os.path.join(d, n)
    return None


def claude():
    return ejecutable('claude', str(Path.home() / '.claude' / 'local')) or 'claude'


def ffmpeg():
    return ejecutable('ffmpeg', r'C:\ffmpeg\bin')


def python_extras():
    """El Python con los paquetes opcionales (vosk, resemblyzer, insightface): ~/.orion/venv si existe, si no este."""
    v = ORION / 'venv' / ('Scripts/python.exe' if SO == 'windows' else 'bin/python')
    return str(v) if v.exists() else sys.executable


def comando(nombre, *args):
    """Cómo correr un comando de servidor/bin desde Python en cualquier sistema (Windows no lee el #!)."""
    py = python_extras() if nombre in ('orion-voz', 'orion-caras') else sys.executable
    return [py, str(BIN / nombre), *map(str, args)]


_corre = {}


def corriendo(nombre):
    """¿Hay un proceso con ese nombre? Guarda la respuesta 15 s (en Windows cada consulta abre un tasklist)."""
    c = _corre.get(nombre)
    if c and time.time() - c[0] < 15:
        return c[1]
    if SO == 'windows':
        ok = f'{nombre.lower()}.exe' in _sale('tasklist', '/FI', f'IMAGENAME eq {nombre}.exe', '/NH').lower()
    else:
        try:
            ok = subprocess.run(['pgrep', '-x', nombre], capture_output=True, timeout=5).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
    _corre[nombre] = (time.time(), ok)
    return ok


# ───────── Windows: ctypes ─────────
if SO == 'windows':
    import ctypes
    from ctypes import wintypes

    class _LII(ctypes.Structure):
        _fields_ = [('cbSize', ctypes.c_uint), ('dwTime', ctypes.c_uint)]

    class _SPS(ctypes.Structure):
        _fields_ = [('ACLineStatus', ctypes.c_ubyte), ('BatteryFlag', ctypes.c_ubyte), ('BatteryLifePercent', ctypes.c_ubyte),
                    ('SystemStatusFlag', ctypes.c_ubyte), ('BatteryLifeTime', ctypes.c_ulong), ('BatteryFullLifeTime', ctypes.c_ulong)]

    class _MSX(ctypes.Structure):
        _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong)] + \
                   [(n, ctypes.c_ulonglong) for n in ('ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile', 'ullAvailPageFile',
                                                      'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual')]

    def _titulo(hwnd):
        u = ctypes.windll.user32
        n = u.GetWindowTextLengthW(hwnd)
        b = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, b, n + 1)
        return b.value

    def _tecla(vk):
        u = ctypes.windll.user32
        u.keybd_event(vk, 0, 0, 0)
        u.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP


# ───────── la compu por dentro ─────────
def vive(pid):
    """¿Sigue vivo el proceso `pid`? (la app que abrió al servidor; si se cierra, el servidor también)."""
    if SO == 'windows':
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        c = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(c))
        k.CloseHandle(h)
        return bool(ok) and c.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def inactivo_seg():
    """Segundos desde el último teclazo o movimiento del mouse (sin permisos ni cámara)."""
    if SO == 'mac':
        m = re.search(r'"HIDIdleTime" = (\d+)', _sale('ioreg', '-c', 'IOHIDSystem', '-d', '4'))
        return int(m.group(1)) / 1e9 if m else 1e9
    if SO == 'windows':
        lii = _LII(ctypes.sizeof(_LII), 0)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return 1e9
        return ((ctypes.windll.kernel32.GetTickCount() - lii.dwTime) & 0xFFFFFFFF) / 1000
    # ponytail: Linux solo con xprintidle; sin él se asume que estás ahí (los avisos salen, el descanso no se mide)
    s = _sale('xprintidle').strip() if shutil.which('xprintidle') else ''
    return int(s) / 1000 if s.isdigit() else 0.0


def _tops_ps(txt):
    """Por app, no por proceso: los "Helper" de un navegador se suman a su app (lo que de verdad pesa)."""
    apps = {}
    for l in txt.splitlines():
        p, r, c = (l.split(None, 2) + ['', '', ''])[:3]
        m = re.search(r'/([^/]+)\.app/', c)
        n = (m.group(1) if m else os.path.basename(c.strip()))[:28]
        try:
            a = apps.setdefault(n, [0.0, 0])
            a[0] += float(p.replace(',', '.'))
            a[1] += int(r) * 1024
        except ValueError:
            continue
    return apps


def estado_equipo():
    """Batería, disco, memoria y quién se come la CPU y la RAM. Mismas llaves en todos los sistemas; las que un sistema
    no sabe, no van (cpu_limite es solo de Mac: el freno por calor)."""
    d = {}
    u = shutil.disk_usage(str(Path.home()))
    d['disco_libre'], d['disco_pct'] = round(u.free / 1e9, 1), round(100 * (u.total - u.free) / u.total)
    apps = {}
    if SO == 'mac':
        if m := re.search(r'(\d+)%;\s*([^;]+);', _sale('pmset', '-g', 'batt')):
            d['bateria'], d['carga'] = int(m.group(1)), 'discharging' not in m.group(2)
        if m := re.search(r'free percentage:\s*(\d+)%', _sale('memory_pressure', '-Q')):
            d['ram_libre'] = int(m.group(1))
        if m := re.search(r'used = ([\d.]+)M', _sale('sysctl', 'vm.swapusage')):
            d['swap_gb'] = round(float(m.group(1)) / 1024, 1)
        if m := re.search(r'CPU_Speed_Limit\s*=\s*(\d+)', _sale('pmset', '-g', 'therm')):
            d['cpu_limite'] = int(m.group(1))  # menos de 100: macOS frena el procesador por calor
        apps = _tops_ps(_sale('ps', '-Ao', 'pcpu=,rss=,comm='))
    elif SO == 'linux':
        for b in sorted(Path('/sys/class/power_supply').glob('BAT*')):
            try:
                d['bateria'] = int((b / 'capacity').read_text())
                d['carga'] = (b / 'status').read_text().strip() != 'Discharging'
            except (OSError, ValueError):
                pass
            break
        try:
            mi = dict(l.split(':', 1) for l in Path('/proc/meminfo').read_text().splitlines() if ':' in l)
            tot, disp = int(mi['MemTotal'].split()[0]), int(mi['MemAvailable'].split()[0])
            d['ram_libre'] = round(100 * disp / tot)
            d['swap_gb'] = round((int(mi['SwapTotal'].split()[0]) - int(mi['SwapFree'].split()[0])) / 1048576, 1)
        except (OSError, KeyError, ValueError):
            pass
        apps = _tops_ps(_sale('ps', '-Ao', 'pcpu=,rss=,comm='))
    else:
        s = _SPS()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)) and s.BatteryFlag != 128 and s.BatteryLifePercent <= 100:
            d['bateria'], d['carga'] = s.BatteryLifePercent, s.ACLineStatus == 1
        m = _MSX()
        m.dwLength = ctypes.sizeof(_MSX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            d['ram_libre'] = 100 - m.dwMemoryLoad
        # dos fotos de los procesos a 0.8 s: la CPU es lo que cada app gastó en medio (Get-Counter cambia de nombre con el idioma)
        snap = ('$f = { Get-Process | Group-Object ProcessName | ForEach-Object { $_.Name + "|" + '
                '[int64](($_.Group | Measure-Object CPU -Sum).Sum * 1000) + "|" + [int64](($_.Group | Measure-Object WorkingSet64 -Sum).Sum) } }; '
                '& $f; "---"; Start-Sleep -Milliseconds 800; & $f')
        a, _, b = _ps(snap).partition('---')
        leer = lambda t: {x[0]: (int(x[1] or 0), int(x[2] or 0)) for x in (l.strip().split('|') for l in t.splitlines()) if len(x) == 3 and x[1].lstrip('-').isdigit()}
        a, b = leer(a), leer(b)
        apps = {n[:28]: [max(0, (c - a.get(n, (c, 0))[0]) / 8), r] for n, (c, r) in b.items()}
    d['cpu_top'] = [[n, round(v[0])] for n, v in sorted(apps.items(), key=lambda x: -x[1][0])[:3]]
    d['ram_top'] = [[n, round(v[1] / 1048576)] for n, v in sorted(apps.items(), key=lambda x: -x[1][1])[:3]]
    return d


_CGW = ('ObjC.import("CoreGraphics"); ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(1|16, 0)))'
        '.filter(x => x.kCGWindowLayer === 0 && x.kCGWindowOwnerName).map(x => x.kCGWindowOwnerName + "\\t" + (x.kCGWindowName || "")).join("\\n")')


def ventanas():
    """Las ventanas a la vista como "app<TAB>título" (en Mac sin permiso de Grabación de pantalla no trae títulos)."""
    if SO == 'mac':
        return [l for l in _jxa(_CGW).splitlines() if l.strip()]
    if SO == 'windows':
        u, out = ctypes.windll.user32, []

        def una(h, _):
            if u.IsWindowVisible(h) and (t := _titulo(h)):
                out.append('\t' + t)
            return True
        u.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(una), 0)
        return out
    return ['\t' + l.split(None, 3)[-1] for l in _sale('wmctrl', '-l').splitlines() if len(l.split(None, 3)) == 4]


def ventana_frente():
    """La app y ventana que tienes al frente: "app — título" (o solo el título en Windows)."""
    if SO == 'mac':
        v = ventanas()[:1]  # CGWindowList viene de adelante hacia atrás
        return ' — '.join(x for x in v[0].split('\t') if x) if v else ''
    if SO == 'windows':
        return _titulo(ctypes.windll.user32.GetForegroundWindow())
    return _sale('xdotool', 'getactivewindow', 'getwindowname').strip() if shutil.which('xdotool') else ''


# ───────── ojos ─────────
def captura_pantalla(carpeta):
    """Una imagen JPG por monitor (en Windows, todo el escritorio en una), de máximo 1600 px. Rutas de lo que salió."""
    carpeta = Path(carpeta)
    ts = time.strftime('%H%M%S')
    if SO == 'mac':
        n = _jxa('ObjC.import("AppKit"); $.NSScreen.screens.count')
        fs = [str(carpeta / f'pantalla-{ts}-{i}.jpg') for i in range(1, max(1, int(n) if n.isdigit() else 1) + 1)]
        _sale('screencapture', '-x', '-C', '-t', 'jpg', *fs, timeout=20)
        for f in fs:
            if os.path.getsize(f) if os.path.exists(f) else 0:
                _sale('sips', '-Z', '1600', f)
    elif SO == 'windows':
        fs = [str(carpeta / f'pantalla-{ts}-1.jpg')]
        _ps('Add-Type -AssemblyName System.Windows.Forms,System.Drawing; '
            "Add-Type -Name D -Namespace W -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool SetProcessDPIAware();'; "
            '[W.D]::SetProcessDPIAware() | Out-Null; '
            '$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; '
            '$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; '
            '$g = [System.Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size); '
            '$s = [Math]::Min(1, 1600 / [Math]::Max($b.Width, $b.Height)); '
            '$o = New-Object System.Drawing.Bitmap $bmp, ([int]($b.Width * $s)), ([int]($b.Height * $s)); '
            '$o.Save($env:ORION_SALIDA, [System.Drawing.Imaging.ImageFormat]::Jpeg)', salida=fs[0])
    else:
        fs = [str(carpeta / f'pantalla-{ts}-1.png')]
        for cmd in (['grim', fs[0]], ['gnome-screenshot', '-f', fs[0]], ['import', '-window', 'root', fs[0]]):
            if shutil.which(cmd[0]):
                _sale(*cmd, timeout=20)
                break
    return [f for f in fs if os.path.exists(f) and os.path.getsize(f)]


def _camara_dispositivo(ff, iphone=False):
    """El nombre o número de la cámara para ffmpeg: config.camara si existe; si no, la primera (o la del iPhone)."""
    pedida = config().get('camara')
    if pedida and not iphone:
        return pedida
    if SO == 'linux':
        return '/dev/video0'
    if SO == 'mac' and not iphone:
        return '0'  # la cámara de siempre
    try:  # la lista de cámaras sale por stderr
        r = subprocess.run([ff, '-hide_banner', '-list_devices', 'true', '-f', 'avfoundation' if SO == 'mac' else 'dshow', '-i',
                            '' if SO == 'mac' else 'dummy'], capture_output=True, text=True, encoding='utf-8', errors='replace',
                           timeout=10).stderr
    except (OSError, subprocess.SubprocessError):
        return None
    if SO == 'mac':
        m = re.search(r'\[(\d+)\] [^\n]*iPhone', r.split('audio devices')[0])
        return m.group(1) if m else None
    if SO == 'windows':
        nombres = re.findall(r'"([^"]+)"\s*\(video\)', r)
        if not nombres:  # ffmpeg viejo: los nombres van después de "DirectShow video devices"
            nombres = re.findall(r'"([^"@]+)"', r.split('DirectShow audio devices')[0].split('DirectShow video devices')[-1])
        if iphone:
            nombres = [n for n in nombres if 'iphone' in n.lower()]
        return nombres[0] if nombres else None


def foto_camara(carpeta, seg=1, iphone=False):
    """Fotos de la cámara: una, o una por segundo si seg > 1. Rutas de lo que salió; [] si no se pudo (permiso u otra app).
    Se brinca el primer segundo porque la cámara arranca oscura mientras ajusta la exposición."""
    ff = ffmpeg()
    if not ff:
        return []
    dev = _camara_dispositivo(ff, iphone)
    if dev is None:
        return []
    ts = time.strftime('%H%M%S')
    if SO == 'mac':
        entrada = ['-f', 'avfoundation', '-pixel_format', 'nv12', '-framerate', '30', '-video_size', '1280x720', '-i', dev]
    elif SO == 'windows':
        entrada = ['-f', 'dshow', '-i', f'video={dev}']
    else:
        entrada = ['-f', 'v4l2', '-i', dev]
    patron = str(Path(carpeta) / f'camara-{ts}-%02d.jpg')
    try:  # tope duro: si ffmpeg se traba, se mata y la cámara se apaga sí o sí
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error', *entrada, '-ss', '1', '-t', str(seg), '-vf', 'fps=1',
                        '-frames:v', str(seg), '-q:v', '3', patron], stdin=subprocess.DEVNULL, capture_output=True, timeout=seg + 8)
    except (OSError, subprocess.SubprocessError):
        pass
    return sorted(str(p) for p in Path(carpeta).glob(f'camara-{ts}-*.jpg'))


# ───────── avisos, abrir y portapapeles ─────────
def notificar(titulo, texto):
    if SO == 'mac':
        _sale('osascript', '-e', 'on run a', '-e', 'display notification (item 2 of a) with title (item 1 of a)', '-e', 'end run',
              titulo, texto)
    elif SO == 'windows':
        _ps('[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; '
            '$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); '
            '$x = $t.GetElementsByTagName("text"); $x.Item(0).AppendChild($t.CreateTextNode($env:ORION_T1)) > $null; '
            '$x.Item(1).AppendChild($t.CreateTextNode($env:ORION_T2)) > $null; '
            '[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('
            '"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe").Show([Windows.UI.Notifications.ToastNotification]::new($t))',
            t1=titulo, t2=texto)
    elif shutil.which('notify-send'):
        _sale('notify-send', titulo, texto)


def abrir(destino):
    """Abre una URL, un archivo o una app por su nombre."""
    es_ruta = '://' in destino or destino.startswith(('spotify:', 'mailto:')) or os.path.exists(destino)
    if SO == 'mac':
        return _sale('open', *([destino] if es_ruta else ['-a', destino]))
    if SO == 'windows':
        if es_ruta:
            try:
                os.startfile(destino)
            except OSError:
                pass
            return ''
        return _sale('cmd', '/c', 'start', '', destino)
    return _sale('xdg-open', destino)


def portapapeles(texto=None):
    """Sin texto, lo lee; con texto, lo escribe."""
    if texto is None:
        if SO == 'mac':
            return _sale('pbpaste')
        if SO == 'windows':
            return _ps('Get-Clipboard -Raw').rstrip('\r\n')
        return _sale('wl-paste') or _sale('xclip', '-o', '-selection', 'clipboard')
    if SO == 'mac':
        _sale('pbcopy', entrada=texto)
    elif SO == 'windows':
        _ps('Set-Clipboard -Value $env:ORION_T', t=texto) if texto else _ps('Set-Clipboard -Value $null')
    else:
        _sale('wl-copy', entrada=texto) if shutil.which('wl-copy') else _sale('xclip', '-selection', 'clipboard', entrada=texto)


# ───────── música (Spotify) ─────────
# Mac: el AppleScript propio de Spotify (sin clics). Windows: abrir el enlace spotify: y las teclas de medios; lo que suena
# sale del título de su ventana ("Artista - Canción"). Linux: playerctl si está.
def _spotify_titulo():
    return _ps('(Get-Process Spotify -ErrorAction SilentlyContinue | Where-Object MainWindowTitle | Select-Object -First 1).MainWindowTitle').strip()


def _osa_spotify(s):
    return _sale('osascript', '-e', f'tell application "Spotify" to {s}', timeout=20).strip()


def musica_suena():
    """"Canción de Artista" si algo suena; '' si no."""
    if SO == 'mac':
        return _osa_spotify('if player state is playing then return (name of current track) & " de " & (artist of current track)')
    if SO == 'windows':
        t = _spotify_titulo()
        if ' - ' not in t:  # "Spotify", "Spotify Premium": en pausa
            return ''
        artista, cancion = t.split(' - ', 1)
        return f'{cancion} de {artista}'
    if _sale('playerctl', '-p', 'spotify', 'status').strip() == 'Playing':
        return _sale('playerctl', '-p', 'spotify', 'metadata', '--format', '{{title}} de {{artist}}').strip()
    return ''


def musica_datos():
    """Álbum, duración, posición y portada (solo Mac: Windows no los da sin la API web de Spotify)."""
    if SO != 'mac':
        return {}
    r = _osa_spotify('return (album of current track) & "\\n" & (duration of current track) & "\\n" & (player position as string) '
                     '& "\\n" & (artwork url of current track)').split('\n')
    try:
        return {'album': r[0], 'duracion': int(r[1]) / 1000, 'posicion': float(r[2].replace(',', '.')), 'portada': r[3]}
    except (IndexError, ValueError):
        return {}


def musica_poner(tipo, id_):
    """Pone una canción, álbum, playlist o artista de Spotify. True si quedó sonando lo pedido."""
    uri = f'spotify:{tipo}:{id_}'
    if SO == 'mac':
        if not corriendo('Spotify'):
            _sale('open', '-g', '-a', 'Spotify')
            time.sleep(4)  # recién abierto, Spotify ignora el play unos segundos
        _osa_spotify(f'play track "{uri}"')
    elif SO == 'windows':
        abrir(uri)
        time.sleep(3)
        if not musica_suena():  # abrió la página pero no le dio play
            _tecla(0xB3)
    else:
        abrir(uri)
        time.sleep(3)
        _sale('playerctl', '-p', 'spotify', 'play')
    for _ in range(12):
        time.sleep(.5)
        # que sea la que pediste, no la que ya sonaba (en álbum o playlist, o fuera de Mac, basta con que suene algo)
        if musica_suena() and (SO != 'mac' or tipo != 'track' or _osa_spotify('id of current track').endswith(id_)):
            return True
    return False


def musica_control(accion):
    """accion: pausa | sigue | siguiente | anterior."""
    if SO == 'mac':
        _osa_spotify({'pausa': 'pause', 'sigue': 'play', 'siguiente': 'next track', 'anterior': 'previous track'}[accion])
    elif SO == 'windows':
        suena = bool(musica_suena())
        if accion in ('siguiente', 'anterior'):
            _tecla(0xB0 if accion == 'siguiente' else 0xB1)
        elif (accion == 'pausa') == suena:  # play/pausa es la misma tecla: solo si cambia algo
            _tecla(0xB3)
    else:
        _sale('playerctl', '-p', 'spotify', {'pausa': 'pause', 'sigue': 'play', 'siguiente': 'next', 'anterior': 'previous'}[accion])


def musica_volumen(n):
    """Volumen de Spotify (0–100). Solo Mac; en Windows regresa False."""
    if SO == 'mac':
        _osa_spotify(f'set sound volume to {max(0, min(100, int(n)))}')
        return True
    if SO == 'linux' and shutil.which('playerctl'):
        _sale('playerctl', '-p', 'spotify', 'volume', str(max(0, min(100, int(n))) / 100))
        return True
    return False


# ───────── la voz del sistema (para /api/habla) ─────────
def voces_es():
    """Las voces en español instaladas (para la calibración de la huella de voz: son los "impostores")."""
    if SO == 'mac':
        return [m.group(1) for l in _sale('say', '-v', '?').splitlines() if (m := re.match(r'^(.*?)\s+es_[A-Z]{2}\s', l))]
    if SO == 'windows':
        return [l.strip() for l in _ps('Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)'
                                       '.GetInstalledVoices() | % { $_.VoiceInfo } | ? { $_.Culture.Name -like "es*" } | % { $_.Name }').splitlines() if l.strip()]
    return ['es'] if shutil.which('espeak-ng') else []


_PS_HABLA = r'''
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$vs = $s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo }
while ($true) {
  $l = [Console]::In.ReadLine(); if ($l -eq $null) { break }
  try {
    $j = $l | ConvertFrom-Json
    $v = $vs | Where-Object { $j.voz -and $_.Name -like ('*' + $j.voz + '*') } | Select-Object -First 1
    if (-not $v) { $v = $vs | Where-Object { $_.Culture.Name -like 'es*' } | Select-Object -First 1 }
    if ($v) { $s.SelectVoice($v.Name) }
    $s.Rate = [int]$j.rate
    $s.SetOutputToWaveFile($j.out)
    $s.Speak([string]$j.texto)
    $s.SetOutputToNull()
    [Console]::Out.WriteLine('ok')
  } catch { $s.SetOutputToNull(); [Console]::Out.WriteLine('error') }
  [Console]::Out.Flush()
}
'''
_HABLA = {'p': None, 't': 0, 'lock': threading.Lock()}


def _habla_ps():
    p = _HABLA['p']
    if p is None or p.poll() is not None:
        import base64
        enc = base64.b64encode(_PS_HABLA.encode('utf-16-le')).decode()
        p = _HABLA['p'] = subprocess.Popen(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                            '-EncodedCommand', enc], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1,
                                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return p


def hablar_wav(texto, voz=None, velocidad=1.0):
    """El texto dicho por la voz del sistema, como bytes de un WAV (None si no se pudo).
    Mac: say directo a WAVE. Windows: System.Speech en UN PowerShell que se queda abierto (se cierra a los 2 min sin usarse)."""
    texto = str(texto).strip()[:2000]
    if not texto:
        return None
    fd, out = tempfile.mkstemp(suffix='.wav')
    os.close(fd)
    try:
        if SO == 'mac':
            base = ['say', '-r', str(round(185 * velocidad)), '--file-format=WAVE', '--data-format=LEI16@22050', '-o', out]
            for extra in ([['-v', voz]] if voz else []) + [[]]:  # si la voz no está instalada, con la de siempre
                try:
                    if subprocess.run(base + extra, input=texto, text=True, encoding='utf-8', capture_output=True, timeout=60).returncode == 0:
                        break
                except (OSError, subprocess.SubprocessError):
                    pass
        elif SO == 'windows':
            with _HABLA['lock']:
                _HABLA['t'] = time.time()
                for _ in range(2):
                    p = _habla_ps()
                    try:  # ensure_ascii: los acentos viajan como \u y PowerShell los lee sin pelear con la página de códigos
                        p.stdin.write(json.dumps({'texto': texto, 'voz': voz or '', 'rate': max(-10, min(10, round((velocidad - 1) * 10))),
                                                  'out': out}) + '\n')
                        p.stdin.flush()
                        if linea_con_tope(p.stdout, 60) is not None:
                            break
                    except OSError:
                        pass
                    p.kill()
                    _HABLA['p'] = None
        else:
            _sale('espeak-ng', '-v', 'es', '-s', str(round(160 * velocidad)), '-w', out, texto, timeout=60)
        with open(out, 'rb') as f:
            b = f.read()
        return b if b[:4] == b'RIFF' else None
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


def soltar_voz(quieto=120):
    """Cierra el PowerShell de la voz si lleva `quieto` segundos sin usarse (lo llama el vigilante del servidor)."""
    p = _HABLA['p']
    if p and time.time() - _HABLA['t'] > quieto and _HABLA['lock'].acquire(blocking=False):
        try:
            p.kill()
            _HABLA['p'] = None
        finally:
            _HABLA['lock'].release()


if __name__ == '__main__':  # diagnóstico rápido: python3 plataforma.py
    print(SO, ORION)
    print('inactivo', round(inactivo_seg(), 1), 's')
    print('al frente', ventana_frente())
    print(estado_equipo())
