#!/usr/bin/env python3
"""Guardia de la voz: antes de cada herramienta que use Claude, decide si es riesgosa (hook PreToolUse; el servidor
genera ~/.orion/voz-settings.json con la ruta de este archivo). Lo riesgoso se bloquea hasta que la persona diga "sí" por
voz (el servidor revisa que sea su voz). Dos niveles, para que no pregunte a cada rato:
  alto  (borrar, enviar, push/deploy, sistema, lo de config.sensibles): su sí vale para ESA acción exacta (huella del
        comando completo), una sola vez, en los siguientes 2 minutos.
  medio (clics y teclas simuladas, cerrar apps): un sí abre 5 minutos para esa familia.
Control total, pero confirmar antes de borrar, enviar, pagar, hacer push/deploy o tocar el sistema (Mac y Windows).
Límite conocido: es una lista de patrones; un comando muy disfrazado podría pasar. Por eso Claude también
tiene la regla en su prompt. """
import hashlib, json, os, re, sys, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # con -I no se agrega solo
import plataforma  # noqa: E402

# las aprobaciones viven en la memoria del servidor, no en archivos (el servidor pasa su puerto en ORION_PUERTO)
SERVIDOR = f"http://127.0.0.1:{os.environ.get('ORION_PUERTO', '8791')}/api/guardia"

BASH = re.compile(r'''
  \brm\b | \brmdir\b | \bsudo\b | \bsrm\b | \bshred\b | \bmkfs | \bdd\b | \bdiskutil\b
| git\s+(push|reset\s+--hard|clean|branch\s+-D|checkout\s+--\s|restore) | gh\s+(pr\s+merge|release|repo\s+delete)
| \b(npm|pnpm|yarn)\s+publish | \bvercel\b | netlify\s+deploy | fly(ctl)?\s+deploy | supabase\s+(db|functions\s+deploy)
| \bshutdown\b | \breboot\b | \bhalt\b | \blaunchctl\b(?!\s+(list|print)\b) | \bdefaults\s+(write|delete)
| \bpmset\b(?!\s+displaysleepnow\s*$) | \bnetworksetup\b | \bscutil\b | \btccutil\b | \bsecurity\s | \bcsrutil\b | \bspctl\b | \bcrontab\b
| chmod\s+-R | \bchown\b | >\s*/(etc|usr|System|Library)/
| curl[^|;&]*(-X\s*(POST|PUT|PATCH|DELETE)|--data|\s-d\s|-F\s|--form|-T\s|--upload)
| \b(scp|rsync|sftp)\b | \bssh\s
| \|\s*(sudo\s+)?(ba|z|da|k|fi)?sh\b | \b(iex|Invoke-Expression)\b   # bajar y correr: curl … | sh, irm … | iex
| osascript[\s\S]*(send|delete|empty\s+trash|Messages|Mail|WhatsApp|do\s+(shell\s+)?script)
| osascript[\s\S]*(keystroke|key\s+code|click)[\s\S]*(Terminal|iTerm|Warp|Slack|Discord|Telegram|Teams|Outlook|Signal|Messenger|Instagram|Enviar|Send|Publicar|Post\b|Submit)
| osascript[\s\S]*(Terminal|iTerm|Warp|Slack|Discord|Telegram|Teams|Outlook|Signal|Messenger|Instagram)[\s\S]*(keystroke|key\s+code|click)
| osascript[\s\S]*(keystroke\s+return|key\s+code\s+(36|76))
| \btrash\b | Trash
# Windows (PowerShell y cmd): borrar, registro, servicios, arranque, permisos, red y correo
| Remove-Item | Clear-RecycleBin | \b(rd|rmdir|del|erase)\s+/[sqf] | \bformat(\.com)?\s+[a-z]: | \breg(\.exe)?\s+(add|delete|import)
| (Stop|Restart)-Computer | \bschtasks\b | Set-ExecutionPolicy | (Set|New|Remove)-ItemProperty | \bicacls\b | \btakeown\b
| \bnetsh\b | \bbcdedit\b | \bdiskpart\b | \bvssadmin\b | \bwmic\b | (Stop|Remove|Set)-Service | \bsc(\.exe)?\s+(stop|delete|config)
| Invoke-(WebRequest|RestMethod)[^|;&]*-Method\s+(Post|Put|Patch|Delete) | Send-MailMessage | Uninstall-Package | \bwinget\s+uninstall
# lo que pone en riesgo el sistema operativo
| \bfind\b[^|;&]*\s-delete | \bpython[0-9.]*\b[\s\S]*(rmtree|os\.remove|os\.unlink|\.unlink\(|os\.rmdir|send2trash)
| \bmv\b[^|;&]*\s/(System|Library|usr|etc|bin|sbin|Applications|private)\b | \btruncate\b | \bnvram\b | \bbless\b
| \bsoftwareupdate\b | \bsystemsetup\b | \bfdesetup\b | \bkext(load|unload)\b | \bmdutil\b | \btmutil\s+(delete|disable)
| brew\s+(uninstall|remove|rm|untap|cleanup|services\s+stop) | pip[0-9.]*\s+uninstall | npm\s+(uninstall|rm)\s+-g
| chmod\s+(-R\s+)?0?77 | \bxattr\s+-[cdr] | /dev/r?disk
''', re.X | re.I)
# archivos que la voz puede LEER libre pero no cambiar sin tu sí (los datos de ~/.orion, este guardia, tu shell)
PROTEGIDO = re.compile(r'\.orion\b|riesgo\.py|plataforma\.py|voz-settings|\.claude\b|LaunchAgents|\.ssh\b|\.zshrc|\.zprofile|'
                       r'\.bashrc|\.bash_profile|\.env\b', re.I)
SOLO_LEE = re.compile(r'''^\s*(cat|head|tail|less|grep|egrep|rg|sed\s+-n|awk|ls|wc|find(?![^|;&]*-(delete|exec))|file|stat|du|diff|
  defaults\s+read|launchctl\s+(list|print)|pgrep|ps|plutil\s+-p|cut|sort|uniq|tr|python3?\s+-c\s+["']import\s+json)\b''', re.X | re.I)
# nivel medio: manejar apps a clics y teclas, o cerrarlas. Un sí abre VENTANA_SEG para todo esto.
MEDIO = re.compile(r'''osascript[\s\S]*(keystroke|key\s+code|System\s+Events|click) | \bkillall\b | \bpkill\b | \bkill\s
  | \btaskkill\b | Stop-Process | SendKeys | keybd_event | mouse_event''', re.X | re.I)
CERRAR_APP = re.compile(r'''osascript -e ['"]quit app "[\w .-]+"['"]''')
# lo sensible de cada quien (config.sensibles: palabras o regex, vacío por defecto): leer y revisar sí; cambiar, solo con su sí
SENS = plataforma.sensibles_re(plataforma.config()['sensibles'])
CAMBIA = re.compile(r'''\bgit\s+(?!(status|log|diff|show|branch|remote|fetch|blame|rev-parse|ls-files)\b) | \brm\b | \bmv\b | \bcp\b
  | sed\s+-i | \btee\b | >\s*[^&\s] | \bdocker\b | \bpsql\b | \bmysql\b | \bssh\b | \bcurl\b | \bwget\b
  | \bmake\b | \bnpm\b | \bcomposer\b | artisan | \bpip\b | \bpython[0-9.]*\s+(?!-m\s+json)
  | Set-Content | Out-File | Copy-Item | Move-Item''', re.X | re.I)
# herramientas que mandan, borran o publican algo fuera de la compu
MCP = re.compile(r'send|reply|forward|delete|trash|remove|publish|post|share|deploy|merge|buy|purchase|pay|transfer|create_event|update_event|invite', re.I)
# archivos que la voz no puede tocar sin confirmar (incluido este guardia)
PATHS = re.compile(r'[/\\]\.orion[/\\]|riesgo\.py|plataforma\.py|[/\\]\.claude[/\\]|LaunchAgents|[/\\]\.ssh[/\\]|\.zshrc|\.zprofile|'
                   r'\.bashrc|\.env\b|^/(etc|usr|System|Library)/|^[a-z]:[/\\](Windows|Program Files)', re.I)


def firma(t):
    return hashlib.sha256(t.encode()).hexdigest()[:24]


def risky(tool, inp):
    """None si es libre; si no, (nivel, firma, descripción). La firma es del comando completo: un sí no destraba otro."""
    if tool == 'Bash':
        c = inp.get('command', '')
        if CERRAR_APP.fullmatch(c.strip()):  # cerrar una app (la app misma pide guardar lo pendiente)
            return None
        # lo protegido: leer es libre (cada parte del comando es de solo lectura y sin redirigir a archivo); cambiar pide tu sí
        cambia_protegido = PROTEGIDO.search(c) and not all(SOLO_LEE.match(x) for x in re.split(r'\|\|?|&&|;', c) if x.strip()) \
            or PROTEGIDO.search(c) and re.search(r'(^|[^-])>\s*\S', c)
        if BASH.search(c) or cambia_protegido or (SENS and SENS.search(c) and CAMBIA.search(c)):
            return 'alto', firma(c), c[:160]
        return MEDIO.search(c) and ('medio', 'medio', c[:160]) or None
    what = None
    if tool in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
        p = inp.get('file_path') or inp.get('notebook_path') or ''
        what = (PATHS.search(p) or (SENS and SENS.search(p))) and f'{tool} {p}'
    elif tool.startswith('mcp__'):
        what = MCP.search(tool.split('__')[-1]) and tool
    return ('alto', firma(json.dumps([tool, inp], sort_keys=True)), what) if what else None


def permitido(nivel, f, que='', fondo=False):
    """Le pregunta al servidor si ya hay un sí de la persona para esto. Si el servidor no contesta, no pasa."""
    q = urllib.parse.urlencode({'nivel': nivel, 'firma': f, 'que': que, 'fondo': '1' if fondo else '0'})
    try:
        with urllib.request.urlopen(f'{SERVIDOR}?{q}', timeout=5) as r:
            return bool(json.load(r).get('ok'))
    except (OSError, ValueError):
        return False


def main():
    try:
        d = json.load(sys.stdin)
    except ValueError:
        return 0
    r = risky(d.get('tool_name', ''), d.get('tool_input') or {})
    if not r or permitido(r[0], r[1], r[2], bool(os.environ.get('ORION_FONDO'))):
        return 0
    u = plataforma.config()['usuario']
    if os.environ.get('ORION_FONDO'):  # encargo en segundo plano: la persona no está para decir que sí
        print('Acción riesgosa bloqueada: ' + r[2] + f'. Estás en segundo plano y {u} no puede confirmar: no la hagas ni la '
              'rodees; déjala lista y anótala en tu resumen como pendiente de su sí.', file=sys.stderr)
        return 2
    print(f'Acción riesgosa bloqueada hasta que {u} confirme por voz: ' + r[2] +
          '. Dile en una sola frase qué vas a hacer y pregúntale "¿confirmas?". Cuando diga que sí, vuelve a correr '
          'EXACTAMENTE lo mismo (su sí vale solo para eso). No la intentes de otra forma.', file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
