// El asistente (Orión por defecto): un cerebro chico flotando en la esquina que piensa en vivo con tu vault.
// Tócalo (o ⌥⌘J) y se abre el diagrama completo con la cámara para usarlo con las manos; Esc o ⌥⌘J lo regresa.
// Arrástralo para moverlo, rueda o pellizco del trackpad encima para cambiar su tamaño, y desde el menú se oculta.
// Di su nombre ("Orión, …") y habla: la voz se reconoce en la Mac (sin internet) y Claude contesta en voz alta.
// Todo lo personal sale de ~/.orion/config.json (nombre, palabra para despertarlo, puerto, voz); los datos viven en ~/.orion.
import Cocoa
import WebKit
import Carbon.HIToolbox
import Speech
import AVFoundation
import UserNotifications
import CoreAudio

// Volumen de la salida de audio de la Mac (la que esté: audífonos, bocinas). API pública, sin permisos ni procesos.
enum Volumen {
    static var dir = AudioObjectPropertyAddress(mSelector: kAudioHardwareServiceDeviceProperty_VirtualMainVolume,
                                                mScope: kAudioDevicePropertyScopeOutput, mElement: kAudioObjectPropertyElementMain)
    static func salida() -> AudioDeviceID? {
        var id = AudioDeviceID(0), size = UInt32(MemoryLayout<AudioDeviceID>.size)
        var a = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultOutputDevice, mScope: kAudioObjectPropertyScopeGlobal,
                                           mElement: kAudioObjectPropertyElementMain)
        return AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &a, 0, nil, &size, &id) == noErr ? id : nil
    }
    static func get() -> Float32? {
        guard let d = salida() else { return nil }
        var v = Float32(0), s = UInt32(4)
        return AudioObjectGetPropertyData(d, &dir, 0, nil, &s, &v) == noErr ? v : nil
    }
    static func set(_ v: Float32) {
        guard let d = salida() else { return }
        var x = max(0, min(1, v))
        AudioObjectSetPropertyData(d, &dir, 0, nil, 4, &x)
    }
}

// ───────── configuración: ~/.orion/config.json (la misma para Mac y Windows) ─────────
let DIR = FileManager.default.homeDirectoryForCurrentUser.path + "/.orion"
let CFG: [String: Any] = {
    try? FileManager.default.createDirectory(atPath: DIR, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    guard let d = FileManager.default.contents(atPath: DIR + "/config.json"),
          let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return [:] }
    return j
}()
let PORT = CFG["puerto"] as? Int ?? 8791
let ASISTENTE = (CFG["asistente"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "Orión"
let PALABRA = ((CFG["palabra"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? ASISTENTE).lowercased()
let VOZ_MAC = (CFG["voz"] as? [String: Any])?["mac"] as? String ?? ""
// el repo del kit: el de la config ("repo") o el que dejó build.sh en el Info.plist al compilar
let REPO = (CFG["repo"] as? String).map { ($0 as NSString).expandingTildeInPath }
    ?? Bundle.main.object(forInfoDictionaryKey: "OrionRepo") as? String ?? ""
let SERVER = REPO + "/servidor/server.py"
// La palabra como regex que no distingue acentos: "orión" → "[oó]r[ií][oó]n". El reconocedor a veces junta o separa letras.
func patronPalabra(_ p: String) -> String {
    let base = p.folding(options: .diacriticInsensitive, locale: nil)
    let vocal: [Character: String] = ["a": "[aá]", "e": "[eé]", "i": "[ií]", "o": "[oó]", "u": "[uúü]"]
    var r = ""
    for c in base {
        if let v = vocal[c] { r += v } else if c == " " { r += "\\s?" } else { r += NSRegularExpression.escapedPattern(for: String(c)) }
    }
    // ponytail: variantes que la Mac escribía mal con "Orión"; para otro nombre, agrégalas aquí si no lo despierta
    return base == "orion" ? "(?:" + r + "|oreon|orio|o\\s?ri[oó]n)" : "(?:" + r + ")"
}
// voz.log: qué oyó y qué falló, para saber por qué no despertó. Se recorta solo a ~200 KB.
func vlog(_ s: String) {
    let f = DIR + "/voz.log"
    let line = "\(Date().formatted(date: .numeric, time: .standard)) \(s)\n"
    if let a = try? FileManager.default.attributesOfItem(atPath: f), (a[.size] as? Int ?? 0) > 200_000 { try? FileManager.default.removeItem(atPath: f) }
    if let h = FileHandle(forWritingAtPath: f) { h.seekToEndOfFile(); h.write(Data(line.utf8)); try? h.close() }
    else { FileManager.default.createFile(atPath: f, contents: Data(line.utf8), attributes: [.posixPermissions: 0o600]) }
}
// voz-metricas.jsonl: tiempos y eventos de la voz, sin lo que dijiste (el servidor los resume en /api/estado)
func metric(_ e: String, _ x: [String: Double] = [:]) {
    var d: [String: Any] = ["t": Date().timeIntervalSince1970, "e": e]
    x.forEach { d[$0] = $1 }
    guard let j = try? JSONSerialization.data(withJSONObject: d) else { return }
    let f = DIR + "/voz-metricas.jsonl", line = j + Data("\n".utf8)
    if let a = try? FileManager.default.attributesOfItem(atPath: f), (a[.size] as? Int ?? 0) > 500_000 { try? FileManager.default.removeItem(atPath: f) }
    if let h = FileHandle(forWritingAtPath: f) { h.seekToEndOfFile(); h.write(line); try? h.close() }
    else { FileManager.default.createFile(atPath: f, contents: line, attributes: [.posixPermissions: 0o600]) }
}
let PAGE = URL(string: "http://127.0.0.1:\(PORT)/?app&modo=widget")!
let prefs = UserDefaults.standard

final class Win: NSWindow {  // sin bordes, pero puede recibir teclado cuando está expandida
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

final class App: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler, UNUserNotificationCenterDelegate {
    var win: Win!
    var web: WKWebView!
    var server: Process?
    var bar: NSStatusItem!
    var expanded = false
    var hidden = prefs.bool(forKey: "oculto")
    var quitting = false
    let ears = Ears()
    var drag: (start: NSPoint, origin: NSPoint, moved: Bool)?

    func applicationDidFinishLaunching(_ n: Notification) {
        // Uno solo: dos a la vez oyen y hablan doble (pasó tras reiniciar: macOS reabrió la app y launchd abrió otra).
        // Manda el que abre launchd; uno abierto a mano o por macOS se cierra si ya hay otro.
        let mine = ProcessInfo.processInfo.environment["XPC_SERVICE_NAME"] == "io.orion.asistente"
        let others = NSRunningApplication.runningApplications(withBundleIdentifier: Bundle.main.bundleIdentifier ?? "")
            .filter { $0.processIdentifier != getpid() }
        if !others.isEmpty {
            if !mine { vlog("ya hay otro abierto: este se cierra"); exit(0) }
            vlog("cerré \(others.count) de más")
            others.forEach { $0.forceTerminate() }
        }
        startServer()
        let cfg = WKWebViewConfiguration()
        cfg.mediaTypesRequiringUserActionForPlayback = []
        cfg.userContentController.add(self, name: "jarvis")
        web = WKWebView(frame: .zero, configuration: cfg)
        web.setValue(false, forKey: "drawsBackground")  // transparente: el widget es solo el cerebro
        web.uiDelegate = self
        web.navigationDelegate = self
        win = Win(contentRect: widgetFrame(), styleMask: [.borderless], backing: .buffered, defer: false)
        win.isOpaque = false
        win.backgroundColor = .clear
        win.hasShadow = false
        win.contentView = web
        win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        win.isReleasedWhenClosed = false
        apply()
        web.load(URLRequest(url: PAGE))
        menu()
        hotkey()
        mouse()
        ears.app = self
        if prefs.object(forKey: "escucha") as? Bool ?? true { ears.start() }
        UNUserNotificationCenter.current().delegate = self
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    // ───────── widget ↔ detalle ─────────
    var size: CGFloat {
        get { let s = prefs.double(forKey: "tam"); return s > 0 ? s : 200 }
        set { prefs.set(Double(min(460, max(90, newValue))), forKey: "tam") }
    }
    func screen() -> NSScreen { NSScreen.screens.first ?? NSScreen.main! }
    func widgetFrame() -> NSRect {
        let v = screen().visibleFrame, s = size
        if prefs.object(forKey: "x") != nil {
            let r = NSRect(x: prefs.double(forKey: "x"), y: prefs.double(forKey: "y"), width: s, height: s)
            if NSScreen.screens.contains(where: { $0.frame.intersects(r) }) { return r }
        }
        return NSRect(x: v.maxX - s - 24, y: v.minY + 24, width: s, height: s)
    }
    func apply() {
        if !expanded && holoBase == nil { camaraViva = centinela || manos }  // fuera de la pelea, las caras en vivo y el centinela, sin cámara
        if holoBase != nil { holoBase = nil; win.ignoresMouseEvents = false; js("window.diagrama?.holo({tipo:'cerrar'})") }
        bar?.menu?.item(withTag: 1)?.title = expanded ? "Regresar al widget" : "Abrir detalle"
        bar?.menu?.item(withTag: 2)?.title = hidden ? "Mostrar widget" : "Ocultar widget"
        if hidden && !expanded { win.orderOut(nil); js("window.diagrama?.setMode('fondo')"); return }
        win.level = .floating
        if expanded {
            win.setFrame(screen().frame, display: true)
            NSApp.activate(ignoringOtherApps: true)
            win.makeKeyAndOrderFront(nil)
            win.makeFirstResponder(web)  // que el teclado le llegue a la página
        } else {
            win.setFrame(widgetFrame(), display: true)
            win.orderFrontRegardless()
        }
        js("window.diagrama?.setMode('\(expanded ? "activo" : "widget")')")
    }
    @objc func toggle() { if hidden && !expanded { hidden = false; prefs.set(false, forKey: "oculto") } else { expanded.toggle() }; apply() }
    @objc func hideToggle() { hidden.toggle(); prefs.set(hidden, forKey: "oculto"); expanded = false; apply() }
    @objc func setSize(_ m: NSMenuItem) { resize(to: CGFloat(m.tag)) }
    @objc func earsToggle(_ m: NSMenuItem) {
        let on = !ears.on
        prefs.set(on, forKey: "escucha")
        on ? ears.start() : ears.stop()
        m.state = on ? .on : .off
    }
    // con gente alrededor: el nombre no lo despierta, solo mantener ⌥⌘O
    @objc func soloToggle(_ m: NSMenuItem) { let on = !prefs.bool(forKey: "soloTecla"); prefs.set(on, forKey: "soloTecla"); m.state = on ? .on : .off }
    @objc func testAlert() { notify("Así te voy a avisar cuando algo falle o se arregle.", bad: true) }
    @objc func testHolo() { URLSession.shared.dataTask(with: URL(string: "http://127.0.0.1:\(PORT)/api/holo/prueba")!).resume() }
    @objc func reload() { web.load(URLRequest(url: PAGE)) }
    @objc func quit() { quitting = true; ears.subirAudio(); server?.terminate(); NSApp.terminate(nil) }

    func resize(to s: CGFloat) {
        let c = NSPoint(x: win.frame.midX, y: win.frame.midY)
        size = s
        let n = size
        let r = NSRect(x: c.x - n / 2, y: c.y - n / 2, width: n, height: n)
        prefs.set(r.minX, forKey: "x"); prefs.set(r.minY, forKey: "y")
        if !expanded { win.setFrame(r, display: true) }
    }

    func js(_ s: String) { web?.evaluateJavaScript(s) }

    func menu() {
        bar = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        bar.button?.image = NSImage(systemSymbolName: "brain.head.profile", accessibilityDescription: ASISTENTE)
        let m = NSMenu()
        let open = m.addItem(withTitle: "Abrir detalle", action: #selector(toggle), keyEquivalent: "j")
        open.keyEquivalentModifierMask = [.command, .option]; open.tag = 1
        m.addItem(withTitle: "Ocultar widget", action: #selector(hideToggle), keyEquivalent: "").tag = 2
        let sizes = NSMenu()
        for (t, s) in [("Chico", 120), ("Mediano", 200), ("Grande", 320)] {
            sizes.addItem(withTitle: t, action: #selector(setSize(_:)), keyEquivalent: "").tag = s
        }
        sizes.items.forEach { $0.target = self }
        m.addItem(withTitle: "Tamaño", action: nil, keyEquivalent: "").submenu = sizes
        let ear = m.addItem(withTitle: "Escuchar \"\(ASISTENTE)\"", action: #selector(earsToggle(_:)), keyEquivalent: "")
        ear.state = prefs.object(forKey: "escucha") as? Bool ?? true ? .on : .off
        let solo = m.addItem(withTitle: "Solo con la tecla ⌥⌘O (sin decir el nombre)", action: #selector(soloToggle(_:)), keyEquivalent: "")
        solo.state = prefs.bool(forKey: "soloTecla") ? .on : .off
        m.addItem(withTitle: "Probar aviso", action: #selector(testAlert), keyEquivalent: "")
        m.addItem(withTitle: "Probar holograma", action: #selector(testHolo), keyEquivalent: "")
        m.addItem(.separator())
        m.addItem(withTitle: "Recargar", action: #selector(reload), keyEquivalent: "")
        m.addItem(withTitle: "Salir", action: #selector(quit), keyEquivalent: "")
        m.items.forEach { if $0.submenu == nil { $0.target = self } }
        bar.menu = m
    }

    // En el detalle: Esc o ⌘W regresan al widget (la página no siempre tiene el teclado, así que lo atrapa la app)
    // En el widget: arrastrar lo mueve, un toque lo abre, rueda o pellizco cambian su tamaño
    func mouse() {
        NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
            guard let self, self.expanded else { return e }
            let cmdW = e.modifierFlags.contains(.command) && e.charactersIgnoringModifiers == "w"
            guard e.keyCode == UInt16(kVK_Escape) || cmdW else { return e }
            self.expanded = false
            self.apply()
            return nil
        }
        NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .leftMouseDragged, .leftMouseUp, .scrollWheel, .magnify]) { [weak self] e in
            guard let self, e.window === self.win, !self.expanded else { return e }
            let p = NSEvent.mouseLocation
            switch e.type {
            case .leftMouseDown:
                self.drag = (p, self.win.frame.origin, false)
            case .leftMouseDragged:
                guard var d = self.drag else { return nil }
                if hypot(p.x - d.start.x, p.y - d.start.y) > 3 { d.moved = true }
                self.drag = d
                if d.moved { self.win.setFrameOrigin(NSPoint(x: d.origin.x + p.x - d.start.x, y: d.origin.y + p.y - d.start.y)) }
            case .leftMouseUp:
                if let d = self.drag {
                    if d.moved { prefs.set(self.win.frame.minX, forKey: "x"); prefs.set(self.win.frame.minY, forKey: "y") }
                    else { self.expanded = true; self.apply() }
                }
                self.drag = nil
            case .scrollWheel:
                self.resize(to: self.size * exp(-e.scrollingDeltaY * (e.hasPreciseScrollingDeltas ? 0.004 : 0.04)))
            case .magnify:
                self.resize(to: self.size * (1 + e.magnification))
            default: return e
            }
            return nil
        }
    }

    // Desde cualquier app y sin permisos de accesibilidad: ⌥⌘J abre o cierra el detalle; mantener ⌥⌘O es hablar con el asistente
    func hotkey() {
        var r1: EventHotKeyRef?, r2: EventHotKeyRef?
        RegisterEventHotKey(UInt32(kVK_ANSI_J), UInt32(cmdKey | optionKey), EventHotKeyID(signature: 0x4A52_5653, id: 1),
                            GetApplicationEventTarget(), 0, &r1)
        RegisterEventHotKey(UInt32(kVK_ANSI_O), UInt32(cmdKey | optionKey), EventHotKeyID(signature: 0x4A52_5653, id: 2),
                            GetApplicationEventTarget(), 0, &r2)
        var specs = [EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
                     EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased))]
        InstallEventHandler(GetApplicationEventTarget(), { _, ev, me in
            var id = EventHotKeyID()
            GetEventParameter(ev, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                              MemoryLayout<EventHotKeyID>.size, nil, &id)
            let app = Unmanaged<App>.fromOpaque(me!).takeUnretainedValue()
            let down = GetEventKind(ev) == UInt32(kEventHotKeyPressed)
            if id.id == 1 { if down { app.toggle() } } else { down ? app.ears.pushStart() : app.ears.pushEnd() }
            return noErr
        }, 2, &specs, Unmanaged.passUnretained(self).toOpaque(), nil)
    }

    // Esc dentro del detalle sin nada abierto: regresa al widget. Una alerta del monitor: notificación de macOS
    func userContentController(_ u: WKUserContentController, didReceive m: WKScriptMessage) {
        if m.body as? String == "cerrar", expanded { expanded = false; apply() }
        if let d = m.body as? [String: String], let t = d["alerta"] { notify(t, bad: d["nivel"] != "bien") }
        if let d = m.body as? [String: String], let h = d["holo"] { mostrarHolo(h) }
        if let d = m.body as? [String: String], d["holoFin"] != nil { cerrarHolo() }
        if let d = m.body as? [String: String], let t = d["decir"] { ears.decirSuelto(t) }
        if let d = m.body as? [String: String], let t = d["log"] { vlog("página: \(t.prefix(200))") }  // pasos de la pelea, para diagnosticar
        // al terminar la pelea la página del widget se recarga: regresa limpia y suelta toda la memoria del juego
        // (sin esto el cerebro flotante se quedaba sin dibujar aunque el asistente siguiera funcionando)
        if let d = m.body as? [String: String], d["peleaFin"] != nil {
            if expanded { expanded = false; camaraViva = false; apply() }
            reload()
        }
    }

    // ───────── holograma: el cerebro del widget se convierte en la ventana y luego vuelve a ser cerebro ─────────
    // La ventana del widget crece hacia el centro de la pantalla sin mover el cerebro (la página conserva su cámara) y
    // no recibe clics mientras dura, para nunca estorbarte. Sin otra página ni ventana: cero memoria extra.
    var holoBase: NSRect?  // el widget antes de crecer
    var camaraViva = false  // la ventana de caras en vivo está abierta: la página puede usar la cámara
    var centinela = false  // modo centinela: la cámara vigila sin ventana (lo prende y apaga el servidor)
    var manos = false  // modo manos: mueves los hologramas con las manos (lo prendes por voz; se apaga solo al minuto sin verte)
    func mostrarHolo(_ json: String) {
        if json.contains("\"tipo\":\"manos\"") {  // la mesa de las manos: pantalla completa con la cámara, como la pelea
            manos = json.contains("\"on\":true")
            vlog("manos: \(manos ? "prendidas" : "apagadas")")
            if manos {
                if holoBase != nil { cerrarHolo() }
                js("window.diagrama?.holo(\(json))")  // primero la página arma la mesa (con lo que había en el holograma), luego crece
                expanded = true; camaraViva = true; apply()
            } else {
                camaraViva = centinela
                if expanded { expanded = false; apply() }
                js("window.diagrama?.holo(\(json))")
            }
            return
        }
        if json.contains("\"tipo\":\"centinela\"") {  // sin ventana: solo el permiso de cámara y la luz roja en el widget
            centinela = json.contains("\"on\":true")
            camaraViva = centinela || manos || expanded || holoBase != nil
            vlog("centinela: \(centinela ? "vigilando" : "apagado")")
            js("window.diagrama?.holo(\(json))")
            return
        }
        if json.contains("\"tipo\":\"pelea\"") {  // protocolo pelea: pantalla completa con la cámara
            vlog("pelea: abro el ring (expandido: \(expanded), oculto: \(hidden))")
            if holoBase != nil { cerrarHolo() }
            js("window.diagrama?.holo(\(json))")  // primero la página entra en modo pelea (pantalla oscura), luego crece
            expanded = true; camaraViva = true; apply()
            return
        }
        if json.contains("\"tipo\":\"caras\"") { camaraViva = true }
        if json.contains("\"cerrar\"") || expanded || holoBase != nil { js("window.diagrama?.holo(\(json))"); return }
        if hidden { return }  // con el widget oculto no se enseña nada
        let w = win.frame, s = w.width, scr = (win.screen ?? screen()).visibleFrame
        // espacio para dos ventanas lado a lado (la segunda un paso atrás); es transparente y no recibe clics
        let izq = w.midX > scr.midX, W = s + 1010, H = max(s, 440) + 40
        var f = NSRect(x: izq ? w.maxX - W : w.minX, y: w.midY - H / 2, width: W, height: H)
        f.origin.x = min(max(f.minX, scr.minX), scr.maxX - W)
        f.origin.y = min(max(f.minY, scr.minY), scr.maxY - H)
        holoBase = w
        vlog("holograma: \(json.prefix(80))")
        let geo = "{ox:\(w.midX - f.minX),oy:\(f.maxY - w.midY),s:\(s),W:\(W),H:\(H),lado:'\(izq ? "izq" : "der")'}"
        web.evaluateJavaScript("window.diagrama?.holoPrep(\(geo))") { [weak self] _, _ in
            guard let self, self.holoBase != nil else { return }
            self.win.ignoresMouseEvents = true
            self.win.setFrame(f, display: true)
            self.js("window.diagrama?.holo(\(json))")
        }
    }
    func cerrarHolo() {
        camaraViva = centinela || manos
        guard let b = holoBase else { return }
        holoBase = nil
        win.setFrame(b, display: true)
        win.ignoresMouseEvents = false
    }
    func notify(_ text: String, bad: Bool) {
        let c = UNMutableNotificationContent()
        c.title = bad ? "\(ASISTENTE) · algo falla" : "\(ASISTENTE) · todo bien otra vez"
        c.body = text
        if bad { c.sound = .default }
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: c, trigger: nil))
    }
    // que el aviso se vea aunque la app esté al frente
    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) { done([.banner, .sound]) }

    // ───────── servidor en vivo: lo arranca la app y lo revive si se cae ─────────
    func startServer() {
        guard !quitting else { return }
        if portOpen() {
            // otro servidor ocupa el puerto: el de la app anterior (se cierra solo en ~1 s) o uno de la terminal.
            // Se vuelve a revisar hasta poder arrancar el propio.
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
                if self?.server?.isRunning != true { self?.startServer() }
            }
            return
        }
        guard FileManager.default.fileExists(atPath: SERVER) else {
            vlog("no encuentro el servidor en \(SERVER): pon \"repo\" en ~/.orion/config.json o vuelve a correr build.sh")
            return
        }
        let p = Process()
        // el Python del kit (~/.orion/venv, con los extras opcionales) si existe; si no, el del sistema
        let venv = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".orion/venv/bin/python3").path
        p.executableURL = URL(fileURLWithPath: FileManager.default.isExecutableFile(atPath: venv) ? venv : "/usr/bin/python3")
        p.arguments = ["-I", SERVER]
        p.currentDirectoryURL = URL(fileURLWithPath: DIR)
        p.environment = ProcessInfo.processInfo.environment.merging(["JARVIS_APP_PID": String(getpid())]) { $1 }
        p.terminationHandler = { [weak self] _ in
            guard let self, !self.quitting else { return }
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { self.startServer() }
        }
        try? p.run()
        server = p
    }
    func portOpen() -> Bool {
        let s = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(s) }
        var a = sockaddr_in()
        a.sin_family = sa_family_t(AF_INET)
        a.sin_port = in_port_t(UInt16(PORT).bigEndian)
        a.sin_addr.s_addr = inet_addr("127.0.0.1")
        return withUnsafePointer(to: &a) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(s, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } } == 0
    }

    func webView(_ w: WKWebView, didFailProvisionalNavigation _: WKNavigation!, withError _: Error) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.reload() }  // el servidor todavía arranca
    }
    func webView(_ w: WKWebView, didFinish _: WKNavigation!) {
        apply()
    }
    func webViewWebContentProcessDidTerminate(_ w: WKWebView) { reload() }
    func webView(_ w: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame _: WKFrameInfo,
                 type _: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        // cámara: solo la página local, y solo con el diagrama abierto o con la ventana de caras en vivo (que tú pediste)
        decisionHandler(origin.host == "127.0.0.1" && (expanded || camaraViva) ? .grant : .deny)
    }
    func applicationWillTerminate(_ n: Notification) { quitting = true; ears.subirAudio(); server?.terminate() }
}

// ───────── Oído y voz ─────────
// Escucha siempre en la Mac (reconocimiento en el equipo, nada sale a internet).
// Se despierta solo si su nombre (config "palabra") va al INICIO de lo que dices, después de una pausa: "Orión, …",
// "oye Orión, …", "hola Orión, …". Mencionarlo a media plática no lo despierta. Lo que sigue hasta tu pausa es el pedido.
// Cuando contesta, sigue escuchando: 8 s, o 25 s si te hizo una pregunta, para que respondas sin decir su nombre.
// Decir su nombre mientras habla lo interrumpe; "cancela" u "olvídalo" como pedido no manda nada.
// La boca: la voz del sistema pasa por un filtro sutil de IA antes de sonar (un semitono más grave, un eco
// metálico muy corto y un poco de sala). Cada frase se genera más rápido que tiempo real y se encola, así que no tarda más.
// Si el filtro no arranca (sin salida de audio), habla directo como antes para nunca quedarse mudo.
final class Boca: NSObject, AVSpeechSynthesizerDelegate {
    let synth = AVSpeechSynthesizer(), respaldo = AVSpeechSynthesizer()
    let engine = AVAudioEngine(), player = AVAudioPlayerNode()
    let pitch = AVAudioUnitTimePitch(), metal = AVAudioUnitDelay(), sala = AVAudioUnitReverb(), mezcla = AVAudioMixerNode()
    // cuando la Mac se baja para oírlo, su voz sube; el limitador evita que truene
    let realceEQ = AVAudioUnitEQ(numberOfBands: 0)
    let limitador = AVAudioUnitEffect(audioComponentDescription: AudioComponentDescription(componentType: kAudioUnitType_Effect,
        componentSubType: kAudioUnitSubType_PeakLimiter, componentManufacturer: kAudioUnitManufacturer_Apple, componentFlags: 0, componentFlagsMask: 0))
    func realce(_ on: Bool) { realceEQ.globalGain = on ? 9 : 0 }
    var fmt: AVAudioFormat?
    var cola: [AVSpeechUtterance] = [], generando = false, gen = 0, actual: AVSpeechUtterance?
    var alTerminar: (() -> Void)?  // una frase terminó de sonar
    override init() {
        super.init()
        // ponytail: el "sabor JARVIS" vive en estos 6 números; muévelos al gusto (pitch en centésimas de semitono)
        pitch.pitch = -100
        metal.delayTime = 0.011; metal.feedback = 35; metal.wetDryMix = 9; metal.lowPassCutoff = 9000
        sala.loadFactoryPreset(.smallRoom); sala.wetDryMix = 8
        [player, mezcla, pitch, metal, sala, realceEQ, limitador].forEach { engine.attach($0) }
        synth.delegate = self; respaldo.delegate = self
        // cambiaste de audífonos a bocina (o al revés): se vuelve a conectar en la siguiente frase
        NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { [weak self] _ in self?.fmt = nil }
    }
    func flotante(_ b: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
        if b.format.commonFormat == .pcmFormatFloat32 && !b.format.isInterleaved { return b }
        guard let f = AVAudioFormat(standardFormatWithSampleRate: b.format.sampleRate, channels: b.format.channelCount),
              let c = AVAudioConverter(from: b.format, to: f), let o = AVAudioPCMBuffer(pcmFormat: f, frameCapacity: b.frameLength) else { return nil }
        return (try? c.convert(to: o, from: b)) != nil ? o : nil
    }
    func conectar(_ f: AVAudioFormat) -> Bool {
        if let fmt, fmt == f, engine.isRunning { return true }
        engine.stop()
        // la voz llega en mono y la sala/eco solo aceptan estéreo (en mono truena la app): la mezcla la abre a estéreo
        guard let st = AVAudioFormat(standardFormatWithSampleRate: f.sampleRate, channels: 2) else { return false }
        engine.connect(player, to: mezcla, format: f); engine.connect(mezcla, to: pitch, format: st)
        engine.connect(pitch, to: metal, format: st); engine.connect(metal, to: sala, format: st)
        engine.connect(sala, to: realceEQ, format: st); engine.connect(realceEQ, to: limitador, format: st); engine.connect(limitador, to: engine.mainMixerNode, format: st)
        do { try engine.start(); fmt = f; return true } catch { vlog("no arrancó el filtro de voz: \(error.localizedDescription); hablo directo"); return false }
    }
    func decir(_ u: AVSpeechUtterance) { cola.append(u); siguiente() }
    func siguiente() {
        guard !generando, !cola.isEmpty else { return }
        generando = true
        let u = cola.removeFirst(), g = gen
        actual = u
        synth.write(u) { [weak self] b in
            guard let pcm = b as? AVAudioPCMBuffer else { return }
            DispatchQueue.main.async {
                guard let self, g == self.gen else { return }
                if pcm.frameLength == 0 { return self.finFrase(g, u) }
                guard let f = self.flotante(pcm), self.conectar(f.format) else {
                    self.gen += 1; self.synth.stopSpeaking(at: .immediate); self.generando = false
                    self.respaldo.speak(u); return
                }
                self.player.scheduleBuffer(f)
                if !self.player.isPlaying { self.player.play() }
            }
        }
    }
    // terminó de generarse una frase: un marcador al final de la cola avisa cuando de verdad terminó de sonar
    func finFrase(_ g: Int, _ u: AVSpeechUtterance) {
        guard generando, g == gen, u === actual else { return }
        generando = false
        if let fmt, let m = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 1) {
            m.frameLength = 1
            player.scheduleBuffer(m) { DispatchQueue.main.async { [weak self] in if g == self?.gen { self?.alTerminar?() } } }
        } else { alTerminar?() }
        siguiente()
    }
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) {
        if s === respaldo { alTerminar?(); siguiente() } else { finFrase(gen, u) }  // por si macOS no manda el búfer vacío final
    }
    func callar() { gen += 1; cola = []; generando = false; synth.stopSpeaking(at: .immediate); respaldo.stopSpeaking(at: .immediate); player.stop() }
}

final class Ears: NSObject, AVSpeechSynthesizerDelegate {
    enum Mode { case wake, command, waiting, speaking, followup }
    weak var app: App?
    let rec = SFSpeechRecognizer(locale: Locale(identifier: "es-MX"))
    let engine = AVAudioEngine()
    let boca = Boca()
    var req: SFSpeechAudioBufferRecognitionRequest?
    var task: SFSpeechRecognitionTask?
    var gen = 0
    var mode = Mode.wake
    var on = false
    var text = "", cmd = "", base = "", lastChange = Date(), since = Date(), taskStart = Date()
    var pending = "", reply = "", streamDone = false, followFor = 8.0
    var queued = 0          // frases que faltan por decir (isSpeaking tarda en ponerse en true y cortaba antes)
    var deafUntil = Date()  // justo al terminar de hablar no escucha, para no oírse a sí mismo
    var stream: Task<Void, Never>?
    var tick: Timer?, poll: Timer?
    var sentAt = Date()
    var speechStart = Date()  // cuándo empezaste a hablar en este pedido: el audio para revisar tu voz arranca aquí
    // lo último que dijiste (~12 s de audio, solo en memoria): al mandar un pedido se guarda para que el servidor
    // revise que el "sí" de algo riesgoso sea tu voz; el archivo se sobreescribe y el servidor lo borra a los 2 min
    var audio: [(Date, AVAudioPCMBuffer)] = []
    let audioQ = DispatchQueue(label: "orion.audio")
    func keep(_ b: AVAudioPCMBuffer) {
        guard let c = AVAudioPCMBuffer(pcmFormat: b.format, frameCapacity: b.frameLength), let src = b.floatChannelData, let dst = c.floatChannelData else { return }
        c.frameLength = b.frameLength
        for ch in 0..<Int(b.format.channelCount) { dst[ch].update(from: src[ch], count: Int(b.frameLength)) }
        let now = Date()
        audioQ.async { self.audio.append((now, c)); self.audio.removeAll { now.timeIntervalSince($0.0) > 12 } }
    }
    func saveAudio(from: Date) {
        audioQ.sync {
            let bufs = audio.filter { $0.0 >= from }
            guard let f0 = bufs.first?.1.format else { return }
            let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".orion/cache")  // el servidor lee aquí el audio de tu último pedido
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            let url = dir.appendingPathComponent("ultimo.wav")
            try? FileManager.default.removeItem(at: url)
            let set: [String: Any] = [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: f0.sampleRate, AVNumberOfChannelsKey: f0.channelCount,
                                      AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false]
            guard let file = try? AVAudioFile(forWriting: url, settings: set, commonFormat: .pcmFormatFloat32, interleaved: false) else { return }
            for (_, b) in bufs { try? file.write(from: b) }
        }
    }
    // cómo puede transcribir la Mac el nombre (sale de "palabra" en la config)
    let NAME = patronPalabra(PALABRA)
    var WAKE: NSRegularExpression { try! NSRegularExpression(pattern: "^\\W*(?:(?:hola|oye|ey|hey|ok|okey|órale)\\W+)?" + NAME + "\\b[\\s,.!¡?¿]*", options: .caseInsensitive) }
    // "oye/hola <nombre>" cuenta aunque haya ruido o un video sonando antes; el nombre solo, nada más al inicio
    var CALL: NSRegularExpression { try! NSRegularExpression(pattern: "\\b(?:hola|oye|ey|hey|okey|ok)\\W+" + NAME + "\\b[\\s,.!¡?¿]*", options: .caseInsensitive) }
    func wakeRest(_ t: String) -> String? { match(WAKE, t) ?? match(CALL, t) }
    func stripCall(_ t: String) -> String { t.replacingOccurrences(of: "^\\W*(?:(?:hola|oye|ey|hey|okey|ok|órale)\\b\\W*)?", with: "", options: [.regularExpression, .caseInsensitive]) }
    // ¿lo que oyó es su propia respuesta saliendo por la bocina?
    func norm(_ x: String) -> [String] { x.lowercased().folding(options: .diacriticInsensitive, locale: nil).components(separatedBy: CharacterSet.letters.inverted).filter { !$0.isEmpty } }
    func isEcho(_ c: String) -> Bool {
        let w = norm(c), r = Set(norm(reply))
        return w.count >= 3 && Double(w.filter { r.contains($0) }.count) / Double(w.count) >= 0.75
    }
    // Interrumpir como entre personas: lo que oye mientras habla y NO viene en su respuesta eres tú (no su eco).
    // Corta con "¡espera!", con "no, mejor…" o si te pones a hablar de otra cosa (3 palabras seguidas).
    // Devuelve en qué palabra empezaste a hablar, para que tu pedido no lleve su eco.
    let STRONG: Set<String> = ["espera", "esperate", "esperame", "pera", "callate", "basta", "detente", "alto", "silencio", "momento", "oye", "oiga", "perdon", "stop"]
    let WEAK: Set<String> = ["para", "ya", "no", "pero", "mejor", "ok", "okey", "sale", "va", "este", "eh", "ah", "mira", "neta", "nel"]
    let RISA: Set<String> = ["ja", "jaja", "jajaja", "je", "jeje", "ji", "jiji", "mmm", "mm", "aja"]  // reírte no es interrumpir
    var musica = false  // Spotify o Música sonando: la letra de una canción no debe cortarlo
    var antes = ""      // su respuesta anterior: su eco o sus muletillas ("dame un segundo") tampoco son tú
    func bargeIn(_ t: String, strongOnly: Bool) -> Int? {
        let ws = t.split(separator: " ").map { norm(String($0)).joined() }, r = Set(norm(reply + " " + antes))
        var run = 0
        for (i, w) in ws.enumerated() {
            if w.isEmpty || r.contains(w) || RISA.contains(w) { run = 0; continue }
            run += 1
            let start = i - run + 1
            if STRONG.contains(ws[start]) { return start }
            if strongOnly { continue }  // aún no habla: ruido de fondo no lo corta, solo "¡espera!"
            if !musica && run >= 2 && WEAK.contains(ws[start]) { return start }
            // ponytail: 4 palabras ajenas seguidas = estás hablando (con 3 cortaba con ruido y voces de fondo, 17 % de las
            // respuestas el 27–29 nov); con música, 5. Si tarda en dejarte interrumpir, bájalo a 3
            if run >= (musica ? 5 : 4) { return start }
        }
        return nil
    }
    let STOP = try! NSRegularExpression(pattern: "^\\W*((espera|esp[eé]rate|esp[eé]rame|pera|c[aá]llate|basta|detente|alto|silencio|para|ya|ok|okey|sale|va|gracias|est[aá] bien|ya entend[ií]|un momento|perd[oó]n)\\W*)+$", options: .caseInsensitive)
    var ANYWHERE: NSRegularExpression { try! NSRegularExpression(pattern: "\\b" + NAME + "\\b[\\s,.!¡?¿]*", options: .caseInsensitive) }
    var ptt = false
    // palabras de antes de tu última pausa: no se corta la transcripción (cortarla perdía lo que ibas diciendo),
    // solo se marca dónde empieza la frase nueva
    var mark = 0, markHead = ""
    func head(_ t: String) -> String { t.split(separator: " ").prefix(2).joined(separator: " ").lowercased().folding(options: .diacriticInsensitive, locale: nil) }
    func tail(_ t: String) -> String { t.split(separator: " ").dropFirst(mark).joined(separator: " ") }
    let CANCEL = try! NSRegularExpression(pattern: "^\\W*(cancela|cancelar|olv[ií]dalo|d[eé]jalo|nada|no,? nada|ya no)\\W*$", options: .caseInsensitive)
    // si la frase va a medias ("abre Spotify y…"), espera más antes de mandarla
    let HANGING = try! NSRegularExpression(pattern: "\\b(y|o|que|de|del|para|con|en|a|al|el|la|los|las|un|una|mi|tu|su|por|pero|como|cuando|donde|si|este|esta|eh|em|mm)\\W*$", options: .caseInsensitive)
    // ponytail: 1.0 s de silencio y manda (antes 1.2; cada décima cuenta). Si te corta a media idea, regrésalo a 1.2
    let PAUSE = 1.0, PAUSE_HANGING = 2.6, GIVE_UP = 7.0, BREAK = 0.9, FOLLOW = 8.0, FOLLOW_ASKED = 25.0
    // la voz de la config (voz.mac, p. ej. "Juan (Enhanced)"); si no está instalada, la mejor de México que tengas
    // (entre iguales, Juan y luego Paulina). Si bajas una voz nueva en Ajustes, la toma sola en la siguiente frase.
    var vozElegida: AVSpeechSynthesisVoice??
    var voice: AVSpeechSynthesisVoice? {
        if let v = vozElegida { return v }
        let todas = AVSpeechSynthesisVoice.speechVoices()
        let quiero = VOZ_MAC.replacingOccurrences(of: "\\s*\\(.*\\)\\s*$", with: "", options: .regularExpression).lowercased()
        let propia = todas.filter { !quiero.isEmpty && $0.name.lowercased() == quiero }.max { $0.quality.rawValue < $1.quality.rawValue }
        let pref = ["Juan": 2, "Paulina": 1], mx = todas.filter { $0.language == "es-MX" }
        let v = propia ?? mx.max { ($0.quality.rawValue, pref[$0.name] ?? 0) < ($1.quality.rawValue, pref[$1.name] ?? 0) }
        vozElegida = .some(v)
        vlog("voz: \(v?.name ?? "ninguna") (calidad \(v?.quality.rawValue ?? 0))")
        return v
    }

    func start() {
        boca.alTerminar = { [weak self] in self?.terminoFrase() }
        if let v = prefs.object(forKey: "volAntes") as? Double { volAntes = Float32(v); subirAudio() }  // se cerró con la Mac bajita
        if #available(macOS 14, *) {
            NotificationCenter.default.addObserver(forName: AVSpeechSynthesizer.availableVoicesDidChangeNotification, object: nil, queue: .main) { [weak self] _ in self?.vozElegida = nil }
        }
        // ¿suena música? Spotify y Música lo avisan solos (sin permisos); así la letra de una canción no lo interrumpe
        for (n, app) in [("com.spotify.client.PlaybackStateChanged", "Spotify"), ("com.apple.Music.playerInfo", "Music")] {
            DistributedNotificationCenter.default().addObserver(forName: Notification.Name(n), object: nil, queue: .main) { [weak self] e in
                guard let self else { return }
                let suena = (e.userInfo?["Player State"] as? String) == "Playing"
                if suena { self.musica = true; self.musicaApp = app } else if self.musicaApp == app { self.musica = false }
            }
        }
        // al arrancar: ¿ya sonaba algo? (sin esto no lo sabía hasta que la canción cambiara)
        duckQ.async {
            for app in ["Spotify", "Music"] where NSRunningApplication.runningApplications(withBundleIdentifier: app == "Spotify" ? "com.spotify.client" : "com.apple.Music").count > 0 {
                if self.osa("tell application \"\(app)\" to get player state as string") == "playing" {
                    DispatchQueue.main.async { self.musica = true; self.musicaApp = app }
                    return
                }
            }
        }
        // si cambia el micrófono (AirPods, iPhone, otro monitor) el motor de audio se detiene: lo volvemos a armar
        NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { [weak self] _ in
            vlog("cambió el audio: reinicio el micrófono"); self?.restart()
        }
        SFSpeechRecognizer.requestAuthorization { st in
            guard st == .authorized else { vlog("SIN permiso de reconocimiento de voz (\(st.rawValue))"); return }
            AVCaptureDevice.requestAccess(for: .audio) { ok in
                guard ok else { vlog("SIN permiso de micrófono"); return }
                DispatchQueue.main.async { self.listen() }
            }
        }
    }
    func listen() {
        guard !on else { return }
        let input = engine.inputNode
        input.installTap(onBus: 0, bufferSize: 1024, format: input.outputFormat(forBus: 0)) { [weak self] b, _ in
            self?.req?.append(b)
            self?.keep(b)
        }
        engine.prepare()
        do { try engine.start() } catch {
            vlog("no arrancó el micrófono: \(error.localizedDescription); reintento en 3 s")
            input.removeTap(onBus: 0)
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in self?.listen() }
            return
        }
        vlog("formato del micrófono: \(input.outputFormat(forBus: 0))")
        vlog("escuchando (micrófono: \(AVCaptureDevice.default(for: .audio)?.localizedName ?? "?"), en el equipo: \(rec?.supportsOnDeviceRecognition == true), reconocedor listo: \(rec?.isAvailable == true))")
        on = true
        mode = .wake
        fresh()
        tick = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in self?.onTick() }
        poll = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in self?.sondeo() }
    }
    func stop() {
        on = false
        tick?.invalidate(); poll?.invalidate()
        task?.cancel()
        engine.stop()
        engine.inputNode.removeTap(onBus: 0)
        boca.callar()
        stream?.cancel()
        subirAudio()
        show("listo", nil)
    }
    func restart() {
        guard on else { return }
        tick?.invalidate(); poll?.invalidate(); task?.cancel()
        engine.stop(); engine.inputNode.removeTap(onBus: 0)
        on = false
        listen()
    }

    // transcripción nueva: solo cuenta lo que se oiga desde ahora
    func fresh() {
        gen += 1
        let g = gen
        task?.cancel()
        req?.endAudio()
        let r = SFSpeechAudioBufferRecognitionRequest()
        r.shouldReportPartialResults = true
        if rec?.supportsOnDeviceRecognition == true { r.requiresOnDeviceRecognition = true }
        r.contextualStrings = [ASISTENTE, "oye \(ASISTENTE)", "hola \(ASISTENTE)"]  // ayuda a que escriba bien el nombre
        r.taskHint = .search          // frases cortas tipo comando: no borra el "oye <nombre>" como si fuera muletilla
        r.addsPunctuation = false
        req = r
        text = ""
        mark = 0
        base = mode == .command ? cmd + " " : ""  // si el reconocedor corta a media frase, lo nuevo se suma al pedido
        taskStart = Date()
        task = rec?.recognitionTask(with: r) { [weak self] res, err in
            DispatchQueue.main.async {
                guard let self, g == self.gen, self.on else { return }
                if self.DEBUG && (err != nil || res?.isFinal == true) { vlog("[fin] final=\(res?.isFinal == true) err=\((err as NSError?)?.code ?? 0) \(err?.localizedDescription ?? "")") }
                if let res { self.heard(res.bestTranscription.formattedString) }
                if let err = err as NSError?, err.code != 216, err.code != 301 {  // 216/301 = lo cancelamos nosotros
                    vlog("error del reconocedor \(err.domain) \(err.code): \(err.localizedDescription)")
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1) { if g == self.gen { self.fresh() } }
                } else if err != nil || res?.isFinal == true { self.fresh() }
            }
        }
    }

    func match(_ re: NSRegularExpression, _ t: String) -> String? {
        let ns = t as NSString
        guard let m = re.matches(in: t, range: NSRange(location: 0, length: ns.length)).last else { return nil }
        return ns.substring(from: m.range.upperBound).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    let DEBUG = FileManager.default.fileExists(atPath: DIR + "/voz.debug")  // crea ese archivo para ver todo lo que oye
    func heard(_ t: String) {
        if DEBUG && t != text { vlog("[\(mode)] mark=\(mark) t=\(t.suffix(70))") }
        // tras una pausa el reconocedor a veces empieza el texto de cero: entonces ya no hay nada que saltar
        if mark > 0 && head(t) != markHead { mark = 0 }
        if t != text { text = t; lastChange = Date() }
        switch mode {
        case .wake:
            if prefs.bool(forKey: "soloTecla") { return }
            // cada pausa reinicia la transcripción, así que "al inicio" es al inicio de lo que acabas de decir
            if let rest = wakeRest(tail(t)) { wake(rest) }
        case .command:
            let c = (base + (wakeRest(tail(t)) ?? stripCall(tail(t)))).trimmingCharacters(in: .whitespacesAndNewlines)
            if c != cmd { cmd = c; show("oye", cmd) }
        case .followup:
            if Date() < deafUntil { fresh(); return }
            let c = wakeRest(t) ?? t.trimmingCharacters(in: .whitespacesAndNewlines)
            if !c.isEmpty { speechStart = Date() - 1.2; mode = .command; base = ""; cmd = c; show("oye", cmd) }
        case .waiting, .speaking:
            // su nombre mientras habla lo interrumpe (salvo que él mismo esté diciendo su nombre)
            if let rest = match(ANYWHERE, t), match(ANYWHERE, reply) == nil {
                cut()
                fresh()
                wake(rest)
            } else if let i = bargeIn(t, strongOnly: mode == .waiting) {
                metric("interrupcion")
                vlog("me interrumpiste: \(t.split(separator: " ").dropFirst(i).prefix(6).joined(separator: " "))")
                cut()
                // sin re-armar el oído: lo que vas diciendo sigue llegando y desde esa palabra es tu nuevo pedido
                mode = .command
                mark = i; markHead = head(t); base = ""
                cmd = tail(t)
                since = Date(); lastChange = Date(); speechStart = Date() - 1.2
                show("escucha", cmd)
            }
        }
    }

    // se calla al instante y Claude deja esa respuesta (sigue despierto para lo siguiente)
    func cut() {
        boca.callar()
        stream?.cancel()
        post("/api/voz/corta")
    }

    func wake(_ rest: String) {
        vlog("DESPERTÉ con: \(text.prefix(80))")
        metric("desperto")
        mode = .command
        cmd = rest
        followFor = FOLLOW
        speechStart = Date() - 2.0; since = Date(); lastChange = Date()
        NSSound(named: "Tink")?.play()
        bajarAudio()  // para oírte bien y que lo oigas
        show("escucha", rest.isEmpty ? "te escucho" : rest)
        post("/api/voz/prep")  // Claude despierta mientras terminas de hablar
    }

    func onTick() {
        if on && !engine.isRunning { vlog("el micrófono se detuvo: lo reinicio"); restart(); return }
        let quiet = Date().timeIntervalSince(lastChange)
        switch mode {
        case .command:
            if ptt { return }  // con la tecla, manda cuando la sueltas
            let wait = match(HANGING, cmd) != nil ? PAUSE_HANGING : PAUSE
            if !cmd.isEmpty && quiet > wait { send(cmd) }
            else if cmd.isEmpty && quiet > GIVE_UP { idle() }
        case .followup:
            if Date().timeIntervalSince(since) > followFor { idle() }
        case .wake:
            // una pausa cierra la frase: lo siguiente que digas empieza de cero
            let tl = tail(text)
            // si solo va "Oye" el nombre suele llegar tarde: espera más antes de dar la frase por cerrada
            let soloLlamada = tl.range(of: "^\\W*(oye|hola|hey|ey|ok|okey)\\W*$", options: [.regularExpression, .caseInsensitive]) != nil
            if !tl.isEmpty && quiet > (soloLlamada ? 2.5 : BREAK) {
                // solo anota lo que parece un intento de llamarlo (frase corta o que empieza con "oye/hola…"), nunca tus pláticas
                if tl.split(separator: " ").count <= 4 || tl.range(of: "^\\W*(oye|hola|hey|ey|ok)", options: [.regularExpression, .caseInsensitive]) != nil { vlog("oí (no desperté): \(tl.prefix(50))") }
                mark = text.split(separator: " ").count; markHead = head(text)
            }
            // en silencio se re-arma cada 3 s: si el reconocedor se queda mucho rato esperando, pierde la primera
            // palabra de lo siguiente que digas (justo el "oye <nombre>"). Solo en silencio, para no cortar palabras.
            else if quiet > 3 && Date().timeIntervalSince(taskStart) > 3 { fresh() }
            else if Date().timeIntervalSince(taskStart) > 180 { fresh() }
        default: break
        }
    }
    // ⌥⌘O: mientras la mantienes escucha sin necesidad del nombre; al soltarla manda lo que dijiste
    func pushStart() {
        guard on, !ptt else { return }
        if mode == .waiting || mode == .speaking { cut() }
        ptt = true
        mode = .command
        followFor = FOLLOW
        cmd = ""
        fresh()
        base = ""
        speechStart = Date(); since = Date(); lastChange = Date()
        NSSound(named: "Tink")?.play()
        bajarAudio()
        show("escucha", "te escucho")
        post("/api/voz/prep")
    }
    func pushEnd() {
        guard ptt else { return }
        ptt = false
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in  // la última palabra alcanza a llegar
            guard let self, self.mode == .command else { return }
            self.cmd.isEmpty ? self.idle() : self.send(self.cmd)
        }
    }

    func idle() {
        if DEBUG { vlog("[idle]") }
        subirAudio()
        mode = .wake
        cmd = ""
        fresh()
        show("listo", nil)
    }

    // estado para el cerebro y, abajo, lo que entendió (para saber si te oyó bien)
    func show(_ state: String, _ caption: String?) {
        app?.js("window.diagrama?.voz('\(state)')")
        let c = caption.map { "'" + $0.replacingOccurrences(of: "\\", with: "").replacingOccurrences(of: "'", with: "’").replacingOccurrences(of: "\n", with: " ") + "'" } ?? "null"
        app?.js("window.diagrama?.oye?.(\(c))")
    }

    // ───────── Claude ─────────
    func send(_ text: String) {
        // modo prueba (existe voz.prueba): no manda nada a Claude, solo anota qué habría mandado
        if FileManager.default.fileExists(atPath: DIR + "/voz.prueba") { vlog("PRUEBA, habría mandado: \(text)"); NSSound(named: "Pop")?.play(); idle(); return }
        if match(CANCEL, stripCall(text)) != nil { metric("cancelo"); NSSound(named: "Pop")?.play(); idle(); return }
        if isEcho(text) { metric("eco"); vlog("ignoré mi propio eco: \(text.prefix(40))"); idle(); return }
        // "espera", "ya", "gracias"… solo era para que se callara: sigue escuchando por si quieres decir algo más
        if followFor < FOLLOW_ASKED, match(STOP, stripCall(text)) != nil {  // si te preguntó, "va" u "ok" es tu respuesta
            metric("callar")
            mode = .followup; cmd = ""; followFor = FOLLOW; since = Date(); lastChange = Date()
            fresh(); show("escucha", nil); return
        }
        saveAudio(from: max(speechStart, Date() - 10))  // solo tu pedido: sin lo que se oyó antes (otras voces, su eco)
        metric("pedido")
        followFor = FOLLOW  // su pregunta ya se contestó: a partir de aquí "ya" u "ok" vuelven a ser para callarlo
        pedir(["texto": text, "frente": frente()], sonido: "Pop", aviso: text)
    }
    // qué tienes al frente: la app y el título de su ventana, para que "¿qué es esto?" o "arréglame esto" no necesiten
    // explicación. Sin capturas: solo el nombre (el título se lee con el permiso de grabar pantalla que la app ya tiene).
    func frente() -> String {
        guard let app = NSWorkspace.shared.frontmostApplication, app.bundleIdentifier != Bundle.main.bundleIdentifier else { return "" }
        let ws = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
        let titulo = ws.first { ($0[kCGWindowOwnerPID as String] as? Int32) == app.processIdentifier && ($0[kCGWindowLayer as String] as? Int) == 0 }?[kCGWindowName as String] as? String ?? ""
        return (app.localizedName ?? "") + (titulo.isEmpty ? "" : " — " + titulo)
    }
    // Habla primero: cada 15 s, en reposo y en silencio, le pregunta al servidor si hay algo que decirte (llegaste,
    // una junta, tu asistente externo terminó algo…). Con "solo con la tecla" (gente alrededor) no pregunta.
    func sondeo() {
        guard on, mode == .wake, !ptt, !prefs.bool(forKey: "soloTecla"), Date().timeIntervalSince(lastChange) > 4 else { return }
        var r = request("/api/voz/proactivo")
        r.httpMethod = "GET"
        URLSession.shared.dataTask(with: r) { [weak self] d, resp, _ in
            guard (resp as? HTTPURLResponse)?.statusCode == 200, let d,
                  let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any], let id = j["id"] as? Int else { return }
            DispatchQueue.main.async {
                guard let self, self.on, self.mode == .wake else { return }  // justo empezaste a hablarle: tú primero
                metric("proactivo")
                vlog("hablo primero (aviso \(id))")
                self.pedir(["proactivo": id], sonido: "Glass", aviso: nil)
            }
        }.resume()
    }
    // manda a Claude y va diciendo la respuesta: lo que tú dijiste, o lo que el asistente dice por su cuenta
    func pedir(_ body: [String: Any], sonido: String, aviso: String?) {
        sentAt = Date()
        mode = .waiting
        cmd = ""
        antes = reply
        callado = false
        pending = ""; reply = ""; streamDone = false; queued = 0
        fresh()  // desde aquí solo cuenta lo nuevo, para poder interrumpir
        NSSound(named: sonido)?.play()
        show("piensa", aviso)
        stream = Task { [weak self] in
            guard let self else { return }
            do {
                var r = self.request("/api/voz")
                r.httpBody = try JSONSerialization.data(withJSONObject: body)
                r.timeoutInterval = 600
                let (bytes, resp) = try await URLSession.shared.bytes(for: r)
                if (resp as? HTTPURLResponse)?.statusCode == 409 { await MainActor.run { self.feed("Sigo con lo anterior."); self.feed(nil) }; return }
                for try await line in bytes.lines {
                    if Task.isCancelled { return }
                    guard let d = line.data(using: .utf8), let j = try? JSONSerialization.jsonObject(with: d) as? [String: String] else { continue }
                    if let a = j["a"] { await MainActor.run { self.animo = a } }
                    if let t = j["t"] { await MainActor.run { self.feed(t) } }
                }
                await MainActor.run { self.feed(nil) }
            } catch {
                if Task.isCancelled { return }
                await MainActor.run { NSSound(named: "Basso")?.play(); self.feed("No pude hablar con Claude."); self.feed(nil) }
            }
        }
    }
    func request(_ path: String) -> URLRequest {
        var r = URLRequest(url: URL(string: "http://127.0.0.1:\(PORT)\(path)")!)
        r.httpMethod = "POST"
        let tk = (try? String(contentsOfFile: DIR + "/voz.token", encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        r.setValue(tk, forHTTPHeaderField: "X-Jarvis")
        return r
    }
    func post(_ path: String) { URLSession.shared.dataTask(with: request(path)).resume() }

    // ── texto hablable: en voz alta solo va plática, nunca comandos, rutas, enlaces ni "Sources:" (al poner música,
    // la búsqueda web hacía que Claude agregara "Sources: [canción](https://open.spotify.com/…)" y se leía) ──
    let FUENTES = try! NSRegularExpression(pattern: "^\\W*(sources|fuentes|referencias)\\W*:", options: .caseInsensitive)
    var callado = false  // ya empezaron las fuentes: lo que resta de esta respuesta no se dice
    func limpia(_ s: String) -> String {
        s.replacingOccurrences(of: "\\[([^\\]]*)\\]\\([^)]*\\)", with: "$1", options: .regularExpression)  // [texto](enlace) → texto
            .replacingOccurrences(of: "`[^`]*`", with: "", options: .regularExpression)                    // `comandos`
            .replacingOccurrences(of: "(https?://|www\\.)\\S+|(~|/Users|/opt|/tmp|/private)/\\S*", with: "", options: .regularExpression)
            .replacingOccurrences(of: "[*_`#>|\\[\\]]", with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
    // dónde acaba la siguiente frase: un punto pegado a más texto (open.spotify.com, 1.5, https:) no corta
    func corteFrase(_ p: String) -> String.Index? {
        var i = p.startIndex
        while i < p.endIndex {
            let c = p[i], n = p.index(after: i)
            if c == "\n" || (".!?:;".contains(c) && n < p.endIndex && p[n].isWhitespace) { return n }
            i = n
        }
        return nil
    }
    // ── fin texto hablable ──

    // va diciendo cada frase completa en cuanto llega; nil = ya no viene más
    func feed(_ t: String?) {
        guard mode == .waiting || mode == .speaking else { return }
        if let t { pending += t; reply += t } else { streamDone = true }
        while let r = corteFrase(pending) {
            let s = String(pending[..<r])
            pending = String(pending[r...])
            say(s)
        }
        if streamDone {
            say(pending); pending = ""
            if queued == 0 { done() }
        }
    }
    func say(_ s: String) {
        if FUENTES.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)) != nil { callado = true }
        let clean = limpia(s)
        guard !callado, clean.rangeOfCharacter(from: .alphanumerics) != nil else { return }
        queued += 1
        let u = AVSpeechUtterance(string: clean)
        u.voice = voice
        let (r, p) = VOZ_ANIMO[animo] ?? (1, 1)
        u.rate = AVSpeechUtteranceDefaultSpeechRate * 1.04 * r
        u.pitchMultiplier = p
        boca.decir(u)
        if mode != .speaking { metric("respuesta", ["s": Date().timeIntervalSince(sentAt)]); mode = .speaking; show("habla", nil); bajarAudio() }
    }
    // cómo se le nota el ánimo en la voz: (velocidad, tono). ponytail: a ojo; si suena exagerado, acércalos a 1
    var animo = "tranquilo"
    let VOZ_ANIMO: [String: (Float, Float)] = [
        "feliz": (1.06, 1.05), "de buenas": (1.04, 1.03), "emocionado": (1.13, 1.10), "enojado": (1.08, 0.93),
        "medio gruñón": (1.0, 0.95), "frustrado": (1.05, 0.95), "cansado": (0.92, 0.93), "flojera": (0.9, 0.94),
        "dormido": (0.86, 0.9), "serio": (0.98, 0.97), "miedo": (1.12, 1.07), "nervioso": (1.1, 1.05), "preocupado": (0.95, 0.97), "triste": (0.9, 0.92)]

    // ── mientras te habla, la música baja (Spotify o Música, con su propio volumen) y al terminar regresa ──
    // La primera vez macOS pregunta si la app puede controlar Spotify o Música.
    var musicaApp = ""
    let duckQ = DispatchQueue(label: "orion.musica")
    func osa(_ s: String) -> String {
        let p = Process(), o = Pipe()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", s]
        p.standardOutput = o; p.standardError = FileHandle.nullDevice
        guard (try? p.run()) != nil else { return "" }
        p.waitUntilExit()
        return String(data: o.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }
    // ── su voz por encima de todo el audio (con el navegador sonando casi no se oía). macOS no deja bajar el volumen de cada app: se baja el de la Mac entera
    // mientras te escucha y te habla, su voz sube +9 dB (con limitador) y al terminar todo regresa como estaba. Si tú
    // moviste el volumen mientras, se respeta lo tuyo. ponytail: 0.4 del volumen; si aún se oye mucho lo demás, bájalo.
    let BAJA: Float32 = 0.4
    var volAntes: Float32?
    func bajarAudio() {
        guard volAntes == nil, let v = Volumen.get(), v > 0.05 else { return }
        volAntes = v
        prefs.set(Double(v), forKey: "volAntes")  // si la app se cierra a medias, al volver a abrir regresa tu volumen
        Volumen.set(v * BAJA)
        boca.realce(true)
    }
    func subirAudio() {
        guard let v = volAntes else { return }
        volAntes = nil
        prefs.removeObject(forKey: "volAntes")
        if let ahora = Volumen.get(), abs(ahora - v * BAJA) < 0.03 { Volumen.set(v) }
        boca.realce(false)
    }

    // una frase suelta con su voz y su filtro (las burlas de la pelea): no abre plática ni cambia lo que está escuchando
    func decirSuelto(_ t: String) {
        let u = AVSpeechUtterance(string: String(t.prefix(140)))
        u.voice = voice
        u.rate = AVSpeechUtteranceDefaultSpeechRate * 1.1
        queued += 1  // cuenta como frase, para que al terminar no desajuste una respuesta que esté sonando
        boca.decir(u)
    }

    func terminoFrase() {
        queued = max(0, queued - 1)
        if streamDone && queued == 0 && mode == .speaking { done() }
    }
    // terminó de contestar: sigue escuchando sin necesidad de decir su nombre; más tiempo si te preguntó algo
    func done() {
        mode = .followup
        cmd = ""
        followFor = reply.trimmingCharacters(in: .whitespacesAndNewlines).hasSuffix("?") ? FOLLOW_ASKED : FOLLOW
        since = Date(); lastChange = Date()
        deafUntil = Date() + 0.8  // lo último que dijo todavía suena en la bocina
        fresh()
        show("escucha", followFor > FOLLOW ? "te escucho" : nil)
    }
}

// Prueba sin micrófono ni ventanas: `open -n ~/Applications/<asistente>.app --args --probar resultados.txt audio1.aiff …`
// transcribe cada audio como lo haría el oído y anota si despertaría al asistente y con qué pedido.
if let i = CommandLine.arguments.firstIndex(of: "--probar") {
    let ears = Ears(), rec = SFSpeechRecognizer(locale: Locale(identifier: "es-MX"))!
    let ok = DispatchSemaphore(value: 0)
    SFSpeechRecognizer.requestAuthorization { _ in ok.signal() }
    ok.wait()
    var report = ""
    for f in CommandLine.arguments[(i + 2)...] {
        let r = SFSpeechURLRecognitionRequest(url: URL(fileURLWithPath: f))
        r.requiresOnDeviceRecognition = rec.supportsOnDeviceRecognition
        r.contextualStrings = [ASISTENTE, "oye \(ASISTENTE)", "hola \(ASISTENTE)"]
        var out = ""
        let done = DispatchSemaphore(value: 0)
        rec.recognitionTask(with: r) { res, err in
            if let res, res.isFinal { out = res.bestTranscription.formattedString; done.signal() }
            if let err { out = "ERROR " + err.localizedDescription; done.signal() }
        }
        while done.wait(timeout: .now() + 0.05) == .timedOut { RunLoop.current.run(until: Date() + 0.05) }
        let w = ears.wakeRest(out)
        report += "\((f as NSString).lastPathComponent)\toyó: \(out)\t→ \(w == nil ? "no despierta" : "DESPIERTA · pedido: \(w!)")\n"
    }
    try? report.write(toFile: CommandLine.arguments[i + 1], atomically: true, encoding: .utf8)
    exit(0)
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.accessory)  // sin ícono en el Dock: vive en la barra de menú
app.run()
