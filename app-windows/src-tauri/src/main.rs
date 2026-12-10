// Orión en Windows: el cerebro chico flotando en la esquina, igual que la app de Mac (app-mac/main.swift).
// Tócalo (o Ctrl+Alt+O) y se abre el detalle en pantalla completa; Esc o Ctrl+Alt+O lo regresan.
// Arrástralo para moverlo y con la rueda (o pellizco) cambia su tamaño; desde la bandeja se oculta.
// La app solo es la ventana: abre el servidor de Python, le inyecta a la página el token y el puente de mensajes
// (src/puente.js), y la voz la hace la página misma con pagina/voz-cliente.js.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde_json::{json, Value};
use std::{
    fs::{self, OpenOptions},
    io::{Read, Write},
    net::{SocketAddr, TcpStream},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering::SeqCst},
        Mutex,
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem},
    tray::TrayIconBuilder,
    webview::{PageLoadEvent, PermissionKind, PermissionResponse},
    AppHandle, LogicalPosition, LogicalSize, Manager, Monitor, PhysicalPosition, RunEvent, Url, WebviewUrl,
    WebviewWindow, WebviewWindowBuilder, WindowEvent, Wry,
};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};
use tauri_plugin_notification::NotificationExt;

// ───────── archivos: todo vive en ~/.orion, igual que el servidor ─────────
fn orion_dir() -> PathBuf {
    std::env::var_os("USERPROFILE")
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_default()
        .join(".orion")
}
fn leer_json(nombre: &str) -> Value {
    fs::read_to_string(orion_dir().join(nombre)).ok().and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(Value::Null)
}
// app.log: qué hizo la app y lo que la página pide anotar (pasos de la pelea, la voz). Se recorta solo a ~200 KB.
fn vlog(s: &str) {
    let f = orion_dir().join("app.log");
    if fs::metadata(&f).map(|m| m.len() > 200_000).unwrap_or(false) {
        let _ = fs::remove_file(&f);
    }
    let _ = fs::create_dir_all(orion_dir());
    let t = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    if let Ok(mut h) = OpenOptions::new().create(true).append(true).open(&f) {
        let _ = writeln!(h, "{t} {s}");
    }
}

struct Config {
    puerto: u16,
    asistente: String,
    repo: Option<PathBuf>,
}
fn config() -> Config {
    let c = leer_json("config.json");
    Config {
        puerto: c["puerto"].as_u64().and_then(|p| u16::try_from(p).ok()).unwrap_or(8791),
        asistente: c["asistente"].as_str().unwrap_or("Orión").to_string(),
        repo: c["repo"].as_str().filter(|s| !s.is_empty()).map(PathBuf::from),
    }
}
fn url_pagina(puerto: u16) -> Url {
    format!("http://127.0.0.1:{puerto}/?app&modo=widget").parse().expect("url de la página")
}
fn propio(u: &Url, puerto: u16) -> bool {
    u.scheme() == "http" && matches!(u.host_str(), Some("127.0.0.1" | "localhost")) && u.port() == Some(puerto)
}

// lo que la app recuerda entre aperturas: dónde y de qué tamaño está el widget, y si lo ocultaste
#[derive(Clone, Copy)]
struct Prefs {
    x: Option<f64>,
    y: Option<f64>,
    tam: f64,
    oculto: bool,
}
fn cargar_prefs() -> Prefs {
    let p = leer_json("app-windows.json");
    Prefs {
        x: p["x"].as_f64(),
        y: p["y"].as_f64(),
        tam: p["tam"].as_f64().unwrap_or(200.0).clamp(90.0, 460.0),
        oculto: p["oculto"].as_bool().unwrap_or(false),
    }
}

// ───────── geometría, en píxeles lógicos (los de CSS) y con y hacia abajo ─────────
#[derive(Clone, Copy, Debug, PartialEq)]
struct Rect {
    x: f64,
    y: f64,
    w: f64,
    h: f64,
}
impl Rect {
    fn mid_x(&self) -> f64 {
        self.x + self.w / 2.0
    }
    fn mid_y(&self) -> f64 {
        self.y + self.h / 2.0
    }
    fn cruza(&self, o: &Rect) -> bool {
        self.x < o.x + o.w && o.x < self.x + self.w && self.y < o.y + o.h && o.y < self.y + self.h
    }
}
fn rect_monitor(m: &Monitor, completo: bool) -> Rect {
    let sf = m.scale_factor();
    let (p, s) = if completo { (*m.position(), *m.size()) } else { (m.work_area().position, m.work_area().size) };
    Rect { x: p.x as f64 / sf, y: p.y as f64 / sf, w: s.width as f64 / sf, h: s.height as f64 / sf }
}
// Holograma: la ventana del widget crece hacia el centro de la pantalla sin mover el cerebro (la misma cuenta que
// mostrarHolo en la Mac). Devuelve el marco nuevo y lo que la página necesita para dejar el cerebro en su lugar.
fn marco_holo(w: Rect, scr: Rect) -> (Rect, Value) {
    let s = w.w;
    let izq = w.mid_x() > scr.mid_x();
    let (ancho, alto) = (s + 1010.0, s.max(440.0) + 40.0);
    let mut f = Rect { x: if izq { w.x + w.w - ancho } else { w.x }, y: w.mid_y() - alto / 2.0, w: ancho, h: alto };
    f.x = f.x.max(scr.x).min(scr.x + scr.w - ancho);
    f.y = f.y.max(scr.y).min(scr.y + scr.h - alto);
    let geo = json!({"ox": w.mid_x() - f.x, "oy": w.mid_y() - f.y, "s": s, "W": ancho, "H": alto,
                     "lado": if izq { "izq" } else { "der" }});
    (f, geo)
}

// ───────── estado ─────────
struct Estado {
    expandido: bool,
    holo_base: Option<Rect>, // el widget antes de crecer para un holograma
    camara_viva: bool,       // la página puede usar la cámara (caras en vivo, centinela, manos, pelea)
    centinela: bool,
    manos: bool,
    prefs: Prefs,
}
struct Shell {
    cfg: Config,
    st: Mutex<Estado>,
    servidor: Mutex<Option<Child>>,
    saliendo: AtomicBool,
    guardando: AtomicBool,
    menu: Mutex<Option<(MenuItem<Wry>, MenuItem<Wry>)>>,
}
// Regla: el candado de `st` nunca se tiene mientras se llama a la ventana (Windows avisa del movimiento en el mismo hilo).
fn sh(app: &AppHandle) -> &Shell {
    // inner() presta el estado por lo que vive el AppHandle; sin él, cada .lock() quedaba sobre un temporal (E0716)
    app.state::<Shell>().inner()
}
fn win(app: &AppHandle) -> Option<WebviewWindow> {
    app.get_webview_window("main")
}
fn js(app: &AppHandle, s: &str) {
    if let Some(w) = win(app) {
        let _ = w.eval(s);
    }
}
fn monitor(w: &WebviewWindow) -> Option<Monitor> {
    w.current_monitor().ok().flatten().or_else(|| w.primary_monitor().ok().flatten())
}
fn poner(w: &WebviewWindow, r: Rect) {
    let _ = w.set_position(LogicalPosition::new(r.x, r.y));
    let _ = w.set_size(LogicalSize::new(r.w, r.h));
}
fn marco_actual(w: &WebviewWindow) -> Option<Rect> {
    let sf = w.scale_factor().ok()?;
    let (p, s) = (w.outer_position().ok()?, w.outer_size().ok()?);
    Some(Rect { x: p.x as f64 / sf, y: p.y as f64 / sf, w: s.width as f64 / sf, h: s.height as f64 / sf })
}
// donde lo dejaste (si esa pantalla sigue conectada) o abajo a la derecha
fn marco_widget(app: &AppHandle, p: Prefs) -> Rect {
    let s = p.tam;
    if let (Some(x), Some(y)) = (p.x, p.y) {
        let r = Rect { x, y, w: s, h: s };
        if app.available_monitors().unwrap_or_default().iter().any(|m| rect_monitor(m, true).cruza(&r)) {
            return r;
        }
    }
    let v = app.primary_monitor().ok().flatten().map(|m| rect_monitor(&m, false)).unwrap_or(Rect { x: 0.0, y: 0.0, w: 1280.0, h: 720.0 });
    Rect { x: v.x + v.w - s - 24.0, y: v.y + v.h - s - 24.0, w: s, h: s }
}
// se escribe medio segundo después del último cambio (arrastrar manda muchos)
fn guardar(app: &AppHandle) {
    if sh(app).guardando.swap(true, SeqCst) {
        return;
    }
    let app = app.clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(600));
        let s = sh(&app);
        s.guardando.store(false, SeqCst);
        let p = s.st.lock().unwrap().prefs;
        let _ = fs::create_dir_all(orion_dir());
        let _ = fs::write(orion_dir().join("app-windows.json"), json!({"x": p.x, "y": p.y, "tam": p.tam, "oculto": p.oculto}).to_string());
    });
}

// ───────── widget ↔ detalle ─────────
fn aplicar(app: &AppHandle) {
    let Some(w) = win(app) else { return };
    let (expandido, cerro_holo, prefs) = {
        let mut st = sh(app).st.lock().unwrap();
        if !st.expandido && st.holo_base.is_none() {
            st.camara_viva = st.centinela || st.manos; // fuera de la pelea: caras en vivo y centinela, sin cámara
        }
        let cerro = st.holo_base.take().is_some();
        (st.expandido, cerro, st.prefs)
    };
    if cerro_holo {
        let _ = w.set_ignore_cursor_events(false);
        let _ = w.eval("window.diagrama?.holo({tipo:'cerrar'})");
    }
    if let Some((a, o)) = sh(app).menu.lock().unwrap().as_ref() {
        let _ = a.set_text(if expandido { "Regresar al widget" } else { "Abrir detalle" });
        let _ = o.set_text(if prefs.oculto { "Mostrar widget" } else { "Ocultar widget" });
    }
    if prefs.oculto && !expandido {
        let _ = w.hide();
        let _ = w.eval("window.diagrama?.setMode('fondo')");
        return;
    }
    if expandido {
        // pantalla completa: el marco de todo el monitor, siempre encima (como la Mac, sin cambiar de modo de ventana)
        if let Some(m) = monitor(&w) {
            poner(&w, rect_monitor(&m, true));
        }
        let _ = w.show();
        let _ = w.set_focus(); // que el teclado le llegue a la página
    } else {
        poner(&w, marco_widget(app, prefs));
        let _ = w.show();
    }
    let _ = w.eval(format!("window.diagrama?.setMode('{}')", if expandido { "activo" } else { "widget" }));
}
fn alternar(app: &AppHandle) {
    {
        let mut st = sh(app).st.lock().unwrap();
        if st.prefs.oculto && !st.expandido {
            st.prefs.oculto = false;
        } else {
            st.expandido = !st.expandido;
        }
    }
    guardar(app);
    aplicar(app);
}
fn ocultar(app: &AppHandle) {
    {
        let mut st = sh(app).st.lock().unwrap();
        st.prefs.oculto = !st.prefs.oculto;
        st.expandido = false;
    }
    guardar(app);
    aplicar(app);
}
fn poner_expandido(app: &AppHandle, e: bool) {
    let cambio = {
        let mut st = sh(app).st.lock().unwrap();
        std::mem::replace(&mut st.expandido, e) != e
    };
    if cambio {
        aplicar(app);
    }
}
fn recargar(app: &AppHandle) {
    if let Some(w) = win(app) {
        let _ = w.navigate(url_pagina(sh(app).cfg.puerto));
    }
}
// rueda o pellizco sobre el widget: cambia de tamaño sin moverse del centro
fn cambiar_tam(app: &AppHandle, f: f64) {
    let (p, quieto) = {
        let st = sh(app).st.lock().unwrap();
        (st.prefs, !st.expandido && st.holo_base.is_none())
    };
    if !quieto || !f.is_finite() {
        return;
    }
    let a = marco_widget(app, p);
    let n = (p.tam * f).clamp(90.0, 460.0);
    let r = Rect { x: a.mid_x() - n / 2.0, y: a.mid_y() - n / 2.0, w: n, h: n };
    {
        let mut st = sh(app).st.lock().unwrap();
        st.prefs.tam = n;
        st.prefs.x = Some(r.x);
        st.prefs.y = Some(r.y);
    }
    guardar(app);
    if let Some(w) = win(app) {
        poner(&w, r);
    }
}
// lo arrastraste: se recuerda dónde quedó (solo como widget; crecer o la pantalla completa no cuentan)
fn recordar_lugar(app: &AppHandle, p: PhysicalPosition<i32>) {
    let Some(sf) = win(app).and_then(|w| w.scale_factor().ok()) else { return };
    let cambio = {
        let mut st = sh(app).st.lock().unwrap();
        let quieto = !st.expandido && st.holo_base.is_none() && !st.prefs.oculto;
        if quieto {
            st.prefs.x = Some(p.x as f64 / sf);
            st.prefs.y = Some(p.y as f64 / sf);
        }
        quieto
    };
    if cambio {
        guardar(app);
    }
}

// ───────── mensajes de la página (window.webkit.messageHandlers.jarvis.postMessage, vía puente.js) ─────────
#[tauri::command]
fn mensaje(app: AppHandle, m: Value) {
    if m.as_str() == Some("cerrar") {
        return poner_expandido(&app, false); // Esc dentro del detalle sin nada abierto
    }
    let Some(o) = m.as_object() else { return };
    let s = |k: &str| o.get(k).and_then(Value::as_str);
    if let Some(t) = s("alerta") {
        avisar(&app, t, s("nivel") != Some("bien"));
    }
    if let Some(h) = s("holo") {
        mostrar_holo(&app, h);
    }
    if s("holoFin").is_some() {
        cerrar_holo(&app);
    }
    if let Some(t) = s("decir") {
        js(&app, &format!("window.__orionDecir?.({})", Value::from(t))); // la dice voz-cliente.js
    }
    if let Some(t) = s("log") {
        vlog(&format!("página: {}", t.chars().take(200).collect::<String>()));
    }
    // al terminar la pelea la página se recarga: regresa limpia y suelta toda la memoria del juego
    if s("peleaFin").is_some() {
        let estaba = {
            let mut st = sh(&app).st.lock().unwrap();
            let e = st.expandido;
            if e {
                st.expandido = false;
                st.camara_viva = false;
            }
            e
        };
        if estaba {
            aplicar(&app);
        }
        recargar(&app);
    }
    // del puente: el mouse sobre el widget y Esc
    if s("esc").is_some() {
        poner_expandido(&app, false);
    }
    if s("abrir").is_some() {
        poner_expandido(&app, true);
    }
    if s("arrastrar").is_some() {
        if let Some(w) = win(&app) {
            let _ = w.start_dragging(); // Windows lo mueve mientras sigas con el botón abajo
        }
    }
    if let Some(f) = s("tam").and_then(|t| t.parse::<f64>().ok()) {
        cambiar_tam(&app, f);
    }
}

fn avisar(app: &AppHandle, texto: &str, mal: bool) {
    let a = &sh(app).cfg.asistente;
    let titulo = if mal { format!("{a} · algo falla") } else { format!("{a} · todo bien otra vez") };
    if let Err(e) = app.notification().builder().title(titulo).body(texto).show() {
        vlog(&format!("no pude avisar: {e}"));
    }
}

// ───────── holograma: el cerebro del widget se convierte en la ventana y luego vuelve a ser cerebro ─────────
// La ventana crece sin mover el cerebro (la página conserva su cámara) y no recibe clics mientras dura.
fn mostrar_holo(app: &AppHandle, json: &str) {
    let Ok(v) = serde_json::from_str::<Value>(json) else { return };
    let tipo = v["tipo"].as_str().unwrap_or("");
    let on = v["on"].as_bool() == Some(true);
    let llama = format!("window.diagrama?.holo({v})");
    match tipo {
        // la mesa de las manos: pantalla completa con la cámara, como la pelea
        "manos" => {
            vlog(&format!("manos: {}", if on { "prendidas" } else { "apagadas" }));
            if on {
                let habia = {
                    let mut st = sh(app).st.lock().unwrap();
                    st.manos = true;
                    st.holo_base.is_some()
                };
                if habia {
                    cerrar_holo(app);
                }
                js(app, &llama); // primero la página arma la mesa (con lo que había en el holograma), luego crece
                {
                    let mut st = sh(app).st.lock().unwrap();
                    st.expandido = true;
                    st.camara_viva = true;
                }
                aplicar(app);
            } else {
                let estaba = {
                    let mut st = sh(app).st.lock().unwrap();
                    st.manos = false;
                    st.camara_viva = st.centinela;
                    std::mem::replace(&mut st.expandido, false)
                };
                if estaba {
                    aplicar(app);
                }
                js(app, &llama);
            }
        }
        // sin ventana: solo el permiso de cámara y la luz roja en el widget
        "centinela" => {
            {
                let mut st = sh(app).st.lock().unwrap();
                st.centinela = on;
                st.camara_viva = on || st.manos || st.expandido || st.holo_base.is_some();
            }
            vlog(&format!("centinela: {}", if on { "vigilando" } else { "apagado" }));
            js(app, &llama);
        }
        // protocolo pelea: pantalla completa con la cámara
        "pelea" => {
            let (exp, oc, habia) = {
                let st = sh(app).st.lock().unwrap();
                (st.expandido, st.prefs.oculto, st.holo_base.is_some())
            };
            vlog(&format!("pelea: abro el ring (expandido: {exp}, oculto: {oc})"));
            if habia {
                cerrar_holo(app);
            }
            js(app, &llama); // primero la página entra en modo pelea (pantalla oscura), luego crece
            {
                let mut st = sh(app).st.lock().unwrap();
                st.expandido = true;
                st.camara_viva = true;
            }
            aplicar(app);
        }
        _ => {
            let (directo, oculto) = {
                let mut st = sh(app).st.lock().unwrap();
                if tipo == "caras" {
                    st.camara_viva = true;
                }
                (json.contains("\"cerrar\"") || st.expandido || st.holo_base.is_some(), st.prefs.oculto)
            };
            if directo {
                return js(app, &llama);
            }
            if oculto {
                return; // con el widget oculto no se enseña nada
            }
            let Some(w) = win(app) else { return };
            let Some(w0) = marco_actual(&w) else { return };
            let scr = monitor(&w).map(|m| rect_monitor(&m, false)).unwrap_or(w0);
            let (f, geo) = marco_holo(w0, scr);
            sh(app).st.lock().unwrap().holo_base = Some(w0);
            vlog(&format!("holograma: {}", json.chars().take(80).collect::<String>()));
            // la página guarda dónde queda el cerebro; si la ventana aún no crece cuando llega holo(), lo deja pendiente
            let _ = w.eval(format!("window.diagrama?.holoPrep({geo})"));
            let _ = w.set_ignore_cursor_events(true);
            poner(&w, f);
            let _ = w.eval(llama);
        }
    }
}
fn cerrar_holo(app: &AppHandle) {
    let b = {
        let mut st = sh(app).st.lock().unwrap();
        st.camara_viva = st.centinela || st.manos;
        st.holo_base.take()
    };
    if let (Some(b), Some(w)) = (b, win(app)) {
        poner(&w, b);
        let _ = w.set_ignore_cursor_events(false);
    }
}

// ───────── servidor en vivo: lo arranca la app, lo revive si se cae y lo cierra al salir ─────────
fn puerto_abierto(p: u16) -> bool {
    TcpStream::connect_timeout(&SocketAddr::from(([127, 0, 0, 1], p)), Duration::from_millis(300)).is_ok()
}
fn sin_consola(_c: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        _c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW: sin ventana negra
    }
}
// el Python de verdad: el venv de ~/.orion (lo arman los instaladores, con extras como Vosk), "py -3" (el lanzador
// de python.org) o "python"; el atajo de Microsoft Store no cuenta
fn python() -> Option<PathBuf> {
    let venv = orion_dir().join("venv").join("Scripts").join("python.exe");
    if venv.is_file() {
        return Some(venv);
    }
    let candidatos: [(&str, &[&str]); 3] = [("py", &["-3"]), ("python", &[]), ("python3", &[])];
    for (exe, args) in candidatos {
        let mut c = Command::new(exe);
        c.args(args).args(["-c", "import sys; print(sys.executable)"]).stdin(Stdio::null()).stderr(Stdio::null());
        sin_consola(&mut c);
        if let Ok(o) = c.output() {
            let p = PathBuf::from(String::from_utf8_lossy(&o.stdout).trim());
            if o.status.success() && p.is_file() {
                return Some(p);
            }
        }
    }
    None
}
// el repo de config.json ("repo") gana: así un `git pull` actualiza el servidor; si no, el que trae el instalador
fn servidor_py(app: &AppHandle) -> Option<PathBuf> {
    let mut c = vec![];
    if let Some(r) = &sh(app).cfg.repo {
        c.push(r.join("servidor").join("server.py"));
    }
    if let Ok(r) = app.path().resource_dir() {
        c.push(r.join("servidor").join("server.py"));
    }
    if let Ok(e) = std::env::current_exe() {
        c.extend(e.ancestors().map(|a| a.join("servidor").join("server.py"))); // en desarrollo, dentro del repo
    }
    c.into_iter().find(|p| p.is_file())
}
fn arrancar_servidor(app: &AppHandle) -> Result<Child, String> {
    let script = servidor_py(app).ok_or("No encontré servidor/server.py. Pon la carpeta del kit en \"repo\" de ~/.orion/config.json.")?;
    let py = python().ok_or("No encontré Python 3. Instálalo de python.org (con el lanzador \"py\") y vuelve a abrir Orión.")?;
    let _ = fs::create_dir_all(orion_dir());
    let log = OpenOptions::new().create(true).append(true).open(orion_dir().join("servidor.log")).map_err(|e| e.to_string())?;
    let err = log.try_clone().map_err(|e| e.to_string())?;
    let mut c = Command::new(&py);
    // sin -I (a diferencia de la Mac): sin venv, pip suele instalar Vosk en el site de usuario y -I lo escondería
    c.arg(&script)
        .current_dir(script.parent().unwrap_or(Path::new(".")))
        .env("JARVIS_PORT", sh(app).cfg.puerto.to_string())
        .env("JARVIS_APP_PID", std::process::id().to_string())
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::null())
        .stdout(log)
        .stderr(err);
    sin_consola(&mut c);
    vlog(&format!("arranco el servidor: {} {}", py.display(), script.display()));
    c.spawn().map_err(|e| format!("No pude abrir el servidor: {e}"))
}
fn vigilar_servidor(app: AppHandle) {
    thread::spawn(move || {
        let s = sh(&app);
        let (mut inicio, mut caidas, mut avisado) = (Instant::now(), 0u32, false);
        loop {
            if s.saliendo.load(SeqCst) {
                return;
            }
            let vivo = s.servidor.lock().unwrap().as_mut().map(|c| matches!(c.try_wait(), Ok(None))).unwrap_or(false);
            if vivo {
                thread::sleep(Duration::from_secs(1));
                continue;
            }
            if s.servidor.lock().unwrap().take().is_some() {
                // se cayó: se revive en 3 s; si se cae en cuanto arranca, cada 30 s y avisando una vez
                caidas = if inicio.elapsed() < Duration::from_secs(15) { caidas + 1 } else { 0 };
                vlog(&format!("el servidor se cerró (caídas seguidas: {caidas}); lo revivo"));
                if caidas >= 3 && !avisado {
                    avisado = true;
                    avisar(&app, "El servidor se cierra solo. Revisa ~/.orion/servidor.log.", true);
                }
                thread::sleep(Duration::from_secs(if caidas >= 3 { 30 } else { 3 }));
                continue;
            }
            // otro servidor ocupa el puerto (uno de la terminal, o el anterior que se está cerrando): se espera
            if puerto_abierto(s.cfg.puerto) {
                thread::sleep(Duration::from_secs(3));
                continue;
            }
            match arrancar_servidor(&app) {
                Ok(mut c) => {
                    inicio = Instant::now();
                    if s.saliendo.load(SeqCst) {
                        let _ = c.kill();
                        return;
                    }
                    *s.servidor.lock().unwrap() = Some(c);
                }
                Err(e) => {
                    vlog(&e);
                    if !avisado {
                        avisado = true;
                        avisar(&app, &e, true);
                    }
                    thread::sleep(Duration::from_secs(30));
                }
            }
        }
    });
}
fn salir(app: &AppHandle) {
    let s = sh(app);
    s.saliendo.store(true, SeqCst);
    if let Some(mut c) = s.servidor.lock().unwrap().take() {
        let _ = c.kill();
        let _ = c.wait();
    }
}
fn probar_holo(puerto: u16) {
    thread::spawn(move || {
        let a = SocketAddr::from(([127, 0, 0, 1], puerto));
        if let Ok(mut t) = TcpStream::connect_timeout(&a, Duration::from_secs(1)) {
            let _ = t.set_read_timeout(Some(Duration::from_secs(5)));
            let _ = write!(t, "GET /api/holo/prueba HTTP/1.0\r\nHost: 127.0.0.1:{puerto}\r\n\r\n");
            let _ = t.read(&mut [0u8; 256]);
        }
    });
}

// ───────── la ventana: se crea cuando el servidor ya contesta (así ya existe voz.token) ─────────
fn crear_ventana(app: &AppHandle) -> tauri::Result<()> {
    let puerto = sh(app).cfg.puerto;
    let token = fs::read_to_string(orion_dir().join("voz.token")).map(|t| t.trim().to_string()).unwrap_or_default();
    if token.is_empty() {
        vlog("no hay ~/.orion/voz.token: la voz no va a poder hablar con el servidor");
    }
    let puente = include_str!("puente.js").replace("__PUERTO__", &puerto.to_string()).replace("__TOKEN__", &Value::from(token).to_string());
    let prefs = sh(app).st.lock().unwrap().prefs;
    let r = marco_widget(app, prefs);
    let w = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url_pagina(puerto)))
        .title(&sh(app).cfg.asistente)
        .decorations(false)
        .transparent(true)
        .shadow(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .resizable(false)
        .inner_size(r.w, r.h)
        .position(r.x, r.y)
        .visible(false) // se enseña cuando la página termina de cargar (sin parpadeo blanco)
        .focused(false)
        .initialization_script(&puente)
        .on_navigation(move |u| propio(u, puerto)) // nada de páginas ajenas dentro de la app
        .on_permission_request(move |wv, kind| {
            // micrófono: la página propia. Cámara: además, solo con el detalle abierto o algo que la pidió
            let propia = wv.url().map(|u| propio(&u, puerto)).unwrap_or(false);
            match kind {
                PermissionKind::Microphone if propia => PermissionResponse::Allow,
                PermissionKind::Camera if propia && {
                    let st = wv.state::<Shell>();
                    let st = st.st.lock().unwrap();
                    st.expandido || st.camara_viva
                } => PermissionResponse::Allow,
                PermissionKind::Microphone | PermissionKind::Camera => PermissionResponse::Deny,
                _ => PermissionResponse::Default,
            }
        })
        .on_page_load(|w, p| {
            if matches!(p.event(), PageLoadEvent::Finished) {
                aplicar(w.app_handle());
            }
        })
        .build()?;
    let a = app.clone();
    w.on_window_event(move |e| match e {
        WindowEvent::Moved(p) => recordar_lugar(&a, *p),
        WindowEvent::CloseRequested { api, .. } => api.prevent_close(), // Alt+F4 no lo cierra: se sale desde la bandeja
        _ => {}
    });
    Ok(())
}
fn esperar_y_abrir(app: AppHandle) {
    thread::spawn(move || {
        let (t0, mut avisado) = (Instant::now(), false);
        while !puerto_abierto(sh(&app).cfg.puerto) {
            if sh(&app).saliendo.load(SeqCst) {
                return;
            }
            if !avisado && t0.elapsed() > Duration::from_secs(40) {
                avisado = true;
                avisar(&app, "El servidor no arranca. Revisa que Python 3 esté instalado y mira ~/.orion/servidor.log.", true);
            }
            thread::sleep(Duration::from_millis(400));
        }
        if let Err(e) = crear_ventana(&app) {
            vlog(&format!("no pude crear la ventana: {e}"));
        }
    });
}

fn bandeja(app: &AppHandle) -> tauri::Result<()> {
    let abrir = MenuItem::with_id(app, "abrir", "Abrir detalle", true, None::<&str>)?;
    let ocultar_item = MenuItem::with_id(app, "ocultar", "Ocultar widget", true, None::<&str>)?;
    let holo = MenuItem::with_id(app, "holo", "Probar holograma", true, None::<&str>)?;
    let recargar_item = MenuItem::with_id(app, "recargar", "Recargar", true, None::<&str>)?;
    let salir_item = MenuItem::with_id(app, "salir", "Salir", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&abrir, &ocultar_item, &holo, &PredefinedMenuItem::separator(app)?, &recargar_item, &salir_item])?;
    let mut t = TrayIconBuilder::with_id("orion")
        .tooltip(&sh(app).cfg.asistente)
        .menu(&menu)
        .on_menu_event(|app, e| match e.id().as_ref() {
            "abrir" => alternar(app),
            "ocultar" => ocultar(app),
            "holo" => probar_holo(sh(app).cfg.puerto),
            "recargar" => recargar(app),
            "salir" => {
                salir(app);
                app.exit(0);
            }
            _ => {}
        });
    if let Some(i) = app.default_window_icon() {
        t = t.icon(i.clone());
    }
    t.build(app)?;
    *sh(app).menu.lock().unwrap() = Some((abrir, ocultar_item));
    Ok(())
}
// Ctrl+Alt+O desde cualquier app: abre o regresa el detalle
fn atajo() -> Shortcut {
    Shortcut::new(Some(Modifiers::CONTROL | Modifiers::ALT), Code::KeyO)
}

fn main() {
    let shell = Shell {
        cfg: config(),
        st: Mutex::new(Estado { expandido: false, holo_base: None, camara_viva: false, centinela: false, manos: false, prefs: cargar_prefs() }),
        servidor: Mutex::new(None),
        saliendo: AtomicBool::new(false),
        guardando: AtomicBool::new(false),
        menu: Mutex::new(None),
    };
    tauri::Builder::default()
        // un solo Orión: dos a la vez oyen y hablan doble. Abrirlo otra vez abre o regresa el detalle
        .plugin(tauri_plugin_single_instance::init(|app, _, _| alternar(app)))
        .plugin(tauri_plugin_notification::init())
        .manage(shell)
        .invoke_handler(tauri::generate_handler![mensaje])
        .setup(|app| {
            let h = app.handle().clone();
            h.plugin(
                tauri_plugin_global_shortcut::Builder::new()
                    .with_handler(|app, sc, ev| {
                        if *sc == atajo() && matches!(ev.state(), ShortcutState::Pressed) {
                            alternar(app);
                        }
                    })
                    .build(),
            )?;
            if let Err(e) = h.global_shortcut().register(atajo()) {
                vlog(&format!("Ctrl+Alt+O ya lo usa otra app: {e}"));
            }
            bandeja(&h)?;
            vigilar_servidor(h.clone());
            esperar_y_abrir(h);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("no arrancó Orión")
        .run(|app, e| {
            if let RunEvent::Exit = e {
                salir(app);
            }
        });
}

#[cfg(test)]
mod pruebas {
    use super::*;

    // la misma cuenta que mostrarHolo en la Mac, pasada a coordenadas con y hacia abajo
    #[test]
    fn holo_crece_hacia_el_centro_sin_mover_el_cerebro() {
        let scr = Rect { x: 0.0, y: 0.0, w: 1920.0, h: 1040.0 };
        // widget abajo a la derecha: crece a la izquierda y el cerebro queda en el mismo punto de la pantalla
        let w = Rect { x: 1696.0, y: 816.0, w: 200.0, h: 200.0 };
        let (f, g) = marco_holo(w, scr);
        assert_eq!((f.w, f.h), (1210.0, 480.0));
        assert_eq!(g["lado"], "izq");
        assert_eq!(f.x + f.w, w.x + w.w); // pegado al borde derecho del widget
        assert_eq!(f.y + f.h, scr.h); // no se sale por abajo
        assert_eq!(f.x + g["ox"].as_f64().unwrap(), w.mid_x());
        assert_eq!(f.y + g["oy"].as_f64().unwrap(), w.mid_y());
        // widget arriba a la izquierda: crece a la derecha
        let w = Rect { x: 24.0, y: 24.0, w: 120.0, h: 120.0 };
        let (f, g) = marco_holo(w, scr);
        assert_eq!(g["lado"], "der");
        assert_eq!((f.x, f.y), (24.0, 0.0));
        assert_eq!(f.y + g["oy"].as_f64().unwrap(), w.mid_y());
    }
}
