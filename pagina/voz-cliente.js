// Cliente de voz de Orión para Windows (y cualquier navegador con ?voz-web): oído, boca y plática.
// Hace en la página lo mismo que la clase Ears de la app de Mac, pero el reconocimiento vive en el servidor (Vosk):
// el micrófono se baja a 16 kHz en un AudioWorklet y se manda en trozos de ~200 ms a /api/oido/trozo.
// El servidor avisa cuándo oyó la palabra de despertar y cuándo terminó tu frase; aquí se pregunta a Claude (/api/voz),
// se va diciendo cada frase con /api/habla y se puede interrumpir hablando encima.
// Recursos: un solo AudioContext (oído y boca), sin intervalos rápidos; el micrófono se suelta al salir de la página.

/* ───────── piezas puras (se prueban con `node pagina/voz-cliente.test.mjs`) ───────── */

// Baja el micrófono (44.1/48 kHz, flotante) a 16 kHz s16le mono. Promedia las muestras de cada paso (filtro de caja):
// quita lo que se doblaría arriba de 8 kHz sin gastar nada. Vive también dentro del AudioWorklet (se copia su código).
export class Remuestreo {
  constructor(rate, ms = 200) {
    this.paso = rate / 16000;
    this.n = Math.round(16 * ms);
    this.out = new Int16Array(this.n);
    this.i = 0; this.pos = 0; this.acc = 0; this.cuenta = 0;
  }
  // devuelve los trozos completos (Int16Array de ms milisegundos) o null
  push(x) {
    let listos = null;
    for (let k = 0; k < x.length; k++) {
      this.acc += x[k]; this.cuenta++;
      if (++this.pos >= this.paso) {
        this.pos -= this.paso;
        const v = this.acc / this.cuenta;
        this.acc = 0; this.cuenta = 0;
        this.out[this.i++] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
        if (this.i === this.n) { (listos ??= []).push(this.out); this.out = new Int16Array(this.n); this.i = 0; }
      }
    }
    return listos;
  }
}

// ndjson que llega en pedazos: devuelve las líneas completas y guarda la que va a medias
export function lineas() {
  let resto = '';
  const f = txt => { resto += txt; const p = resto.split('\n'); resto = p.pop(); return p.filter(l => l.trim()); };
  f.fin = () => { const l = resto.trim(); resto = ''; return l ? [l] : []; };
  return f;
}

// ── texto hablable (igual que la app de Mac): en voz alta solo va plática, nunca comandos, rutas, enlaces ni "Sources:" ──
export const FUENTES = /^\W*(sources|fuentes|referencias)\W*:/i;
export const limpia = s => s
  .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')                                   // [texto](enlace) → texto
  .replace(/`[^`]*`/g, '')                                                   // `comandos`
  .replace(/(https?:\/\/|www\.)\S+|(~|\/Users|\/opt|\/tmp|\/private|[A-Za-z]:\\)[\\/]?\S*/g, '')  // enlaces y rutas
  .replace(/[*_`#>|[\]]/g, '')
  .trim();
// dónde acaba la siguiente frase (índice justo después del corte, o -1): un punto pegado a más texto
// (open.spotify.com, 1.5, https:) no corta
export function corteFrase(p) {
  for (let i = 0; i < p.length; i++) {
    const c = p[i];
    if (c === '\n' || ('.!?:;'.includes(c) && i + 1 < p.length && /\s/.test(p[i + 1]))) return i + 1;
  }
  return -1;
}

// palabras sin acentos ni signos, para comparar lo que oyó con lo que dijo Orión
export const norm = x => x.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').split(/[^\p{L}]+/u).filter(Boolean);
// ¿lo que oyó es su propia respuesta saliendo por la bocina?
export function esEco(c, respuesta) {
  const w = norm(c), r = new Set(norm(respuesta));
  return w.length >= 3 && w.filter(x => r.has(x)).length / w.length >= 0.75;
}

// Interrumpir como entre personas: lo que oye mientras habla y NO viene en su respuesta eres tú (no su eco).
// Corta con "¡espera!", con "no, mejor…" o si te pones a hablar de otra cosa. Devuelve en qué palabra empezaste
// a hablar (o -1). soloFuertes: aún no habla, así que el ruido de fondo no lo corta, solo "¡espera!".
const FUERTES = new Set(['espera', 'esperate', 'esperame', 'pera', 'callate', 'basta', 'detente', 'alto', 'silencio', 'momento', 'oye', 'oiga', 'perdon', 'stop']);
const DEBILES = new Set(['para', 'ya', 'no', 'pero', 'mejor', 'ok', 'okey', 'sale', 'va', 'este', 'eh', 'ah', 'mira', 'neta', 'nel']);
const RISA = new Set(['ja', 'jaja', 'jajaja', 'je', 'jeje', 'ji', 'jiji', 'mmm', 'mm', 'aja']);  // reírte no es interrumpir
export function interrumpe(t, respuesta, antes = '', soloFuertes = false, musica = false) {
  const ws = t.split(/\s+/).map(w => norm(w).join('')), r = new Set(norm(respuesta + ' ' + antes));
  let run = 0;
  for (let i = 0; i < ws.length; i++) {
    const w = ws[i];
    if (!w || r.has(w) || RISA.has(w)) { run = 0; continue; }
    run++;
    const ini = i - run + 1;
    if (FUERTES.has(ws[ini])) return ini;
    if (soloFuertes) continue;
    if (!musica && run >= 2 && DEBILES.has(ws[ini])) return ini;
    // ponytail: 4 palabras ajenas seguidas = estás hablando (con 3 cortaba con ruido de fondo); con música, 5
    if (run >= (musica ? 5 : 4)) return ini;
  }
  return -1;
}

// "oye Orión, …" → "…": el pedido va sin la llamada
const SALUDO = new Set(['hola', 'oye', 'ey', 'hey', 'ok', 'okey', 'orale']);
export function quitaLlamada(t, palabra) {
  const ws = t.trim().split(/\s+/).filter(Boolean), p = norm(palabra).join(''), n = i => norm(ws[i] ?? '').join('');
  const i = ws.length > 1 && SALUDO.has(n(0)) && n(1) === p ? 2 : n(0) === p ? 1 : 0;
  return ws.slice(i).join(' ').replace(/^[\s,.!¡?¿]+/, '');
}

export const CANCELA = /^\W*(cancela|cancelar|olv[ií]dalo|d[eé]jalo|nada|no,? nada|ya no)\W*$/i;
export const CALLA = /^\W*((espera|esp[eé]rate|esp[eé]rame|pera|c[aá]llate|basta|detente|alto|silencio|para|ya|ok|okey|sale|va|gracias|est[aá] bien|ya entend[ií]|un momento|perd[oó]n)\W*)+$/i;

/* ───────── la boca: /api/habla → wav → la misma cadena de la app de Mac ───────── */
// Un semitono más grave, un eco metálico muy corto y un poco de sala, con limitador. Cada frase se pide en cuanto
// llega (una a la vez, para no amontonar al servidor) y suena en orden; la siguiente se baja mientras suena la actual.
class Boca {
  constructor(ctx, cabeceras) {
    this.ctx = ctx; this.cab = cabeceras;
    this.gen = 0; this.ctrl = new AbortController();
    this.prox = Promise.resolve(); this.cadena = Promise.resolve();
    // ponytail: el "sabor JARVIS" vive en estos números, igual que en la Mac (tono, eco y sala); muévelos al gusto
    const g = v => { const n = ctx.createGain(); n.gain.value = v; return n; };
    this.entrada = g(1);
    const eco = ctx.createDelay(0.05), vuelta = g(0.35), agudos = ctx.createBiquadFilter(), m1 = g(1);
    eco.delayTime.value = 0.011; agudos.type = 'lowpass'; agudos.frequency.value = 9000;
    this.entrada.connect(g(0.91)).connect(m1);
    this.entrada.connect(eco).connect(agudos).connect(g(0.09)).connect(m1);
    agudos.connect(vuelta).connect(eco);
    const sala = ctx.createConvolver(), m2 = g(1);
    sala.buffer = salaChica(ctx);
    m1.connect(g(0.92)).connect(m2);
    m1.connect(sala).connect(g(0.08)).connect(m2);
    // en Windows no se baja el volumen de lo demás (v1): su voz sube un poco y el limitador evita que truene
    const lim = ctx.createDynamicsCompressor();
    lim.threshold.value = -2; lim.knee.value = 0; lim.ratio.value = 20; lim.attack.value = 0.002; lim.release.value = 0.1;
    m2.connect(g(1.6)).connect(lim).connect(ctx.destination);
  }
  async trae(texto, animo, signal) {
    const r = await fetch('/api/habla', { method: 'POST', signal, headers: { ...this.cab(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ texto, animo }) });
    if (!r.ok) throw new Error('habla ' + r.status);
    return this.ctx.decodeAudioData(await r.arrayBuffer());
  }
  // alTerminar corre siempre (aunque falle la frase), para que la cuenta de frases nunca se atore
  decir(texto, animo, alTerminar) {
    const g = this.gen, signal = this.ctrl.signal;
    const audio = this.prox = this.prox.catch(() => {}).then(() => g === this.gen ? this.trae(texto, animo, signal) : null);
    this.cadena = this.cadena.then(async () => {
      let buf = null;
      try { buf = await audio; } catch (e) { if (g === this.gen) console.warn('orión: no pude decir una frase', e); }
      if (buf && g === this.gen) await this.tocar(buf);
      if (g === this.gen) alTerminar();
    });
  }
  tocar(buf) {
    if (this.ctx.state === 'suspended') this.ctx.resume();
    const s = this.src = this.ctx.createBufferSource();
    s.buffer = buf;
    s.detune.value = -100;  // ponytail: un semitono abajo cambiando la velocidad (~6 % más lento); un pitch-shift real si estorba
    s.connect(this.entrada);
    return new Promise(ok => { s.onended = ok; s.start(); });
  }
  callar() {
    this.gen++;
    this.ctrl.abort(); this.ctrl = new AbortController();
    try { this.src?.stop(); } catch {}
    this.prox = Promise.resolve(); this.cadena = Promise.resolve();
  }
}
// respuesta de impulso de un cuarto chico: ruido que se apaga en ~0.35 s (sin descargar nada)
function salaChica(ctx) {
  const n = Math.round(ctx.sampleRate * 0.35), b = ctx.createBuffer(2, n, ctx.sampleRate);
  for (let c = 0; c < 2; c++) {
    const d = b.getChannelData(c);
    for (let i = 0; i < n; i++) d[i] = (Math.random() * 2 - 1) * Math.exp(-i / (ctx.sampleRate * 0.07));
  }
  return b;
}

/* ───────── el oído y la plática ───────── */
// modos, igual que la Mac: dormido (espera su nombre) · comando (te escucha) · esperando (Claude piensa) ·
// hablando · sigue (terminó de contestar y te sigue oyendo unos segundos sin que digas su nombre)
const SIGUE = 8000, SIGUE_PREGUNTO = 25000, RINDE = 8000;  // RINDE: despierto y sin oír nada, se vuelve a dormir

export function iniciar(api = {}) {
  const S = Math.random().toString(36).slice(2, 10);
  const cab = () => ({ 'X-Jarvis': window.__ORION_TOKEN ?? '' });
  const voz = s => { try { api.voz?.(s); } catch {} };
  const oye = t => { try { (api.oye ?? window.diagrama?.oye)?.(t); } catch {} };
  const log = t => { console.info('orión voz:', t); window.webkit?.messageHandlers?.jarvis?.postMessage({ log: 'voz: ' + t }); };
  const post = p => fetch(p, { method: 'POST', headers: cab() }).catch(() => {});

  let palabra = 'orión';
  fetch('/api/config').then(r => r.json()).then(c => { if (c?.palabra) palabra = c.palabra; }).catch(() => {});

  let ctx, stream, nodo, boca, modulo, vivo = true;
  let modo = 'dormido', desde = Date.now(), ultimoCambio = Date.now(), sordoHasta = 0, sigueMs = SIGUE;
  let respuesta = '', antes = '', pendiente = '', fin = false, cola = 0, callado = false, animo = 'tranquilo';
  let prefijo = 0, ultimoParcial = '', gen = 0, ctrl = null;

  const sonido = (f, ms) => {  // los "Tink"/"Pop" de la Mac, hechos con un oscilador
    if (!ctx) return;
    const o = ctx.createOscillator(), g = ctx.createGain(), t = ctx.currentTime;
    o.frequency.value = f; g.gain.setValueAtTime(0.12, t); g.gain.exponentialRampToValueAtTime(0.001, t + ms / 1000);
    o.connect(g).connect(ctx.destination); o.start(t); o.stop(t + ms / 1000);
  };
  const cambia = m => { modo = m; desde = Date.now(); ultimoCambio = Date.now(); };

  function despertar(parcial) {
    cambia('comando'); prefijo = 0; sigueMs = SIGUE;
    sonido(1800, 70);
    voz('escucha'); oye(quitaLlamada(parcial || '', palabra) || 'te escucho');
    post('/api/voz/prep');  // Claude despierta mientras terminas de hablar
  }
  function dormir() {
    cambia('dormido'); prefijo = 0;
    post(`/api/oido/reset?s=${S}`);
    voz('listo'); oye(null);
  }
  // se calla al instante y Claude deja esa respuesta
  function cortar() {
    gen++; ctrl?.abort(); boca?.callar(); cola = 0;
    post('/api/voz/corta');
  }

  function enviar(texto) {
    texto = quitaLlamada(texto.split(/\s+/).slice(prefijo).join(' '), palabra);
    prefijo = 0;
    if (!texto) return dormir();
    if (CANCELA.test(texto)) { sonido(600, 50); return dormir(); }
    if (esEco(texto, respuesta)) { log('ignoré mi propio eco'); return dormir(); }
    // "espera", "ya", "gracias"… solo era para que se callara: sigue escuchando por si quieres decir algo más
    if (sigueMs < SIGUE_PREGUNTO && CALLA.test(texto)) { cambia('sigue'); sigueMs = SIGUE; voz('escucha'); oye(null); return; }
    sigueMs = SIGUE;
    pedir({ texto, frente: '' }, () => sonido(600, 50), texto);
  }

  // manda a Claude y va diciendo la respuesta (ndjson: {"a": ánimo} y {"t": texto}, igual que la app de Mac)
  async function pedir(body, tono, aviso) {
    const g = ++gen;
    ctrl = new AbortController();
    cambia('esperando');
    antes = respuesta; respuesta = ''; pendiente = ''; fin = false; cola = 0; callado = false;
    tono(); voz('piensa'); oye(aviso);
    try {
      const r = await fetch('/api/voz', { method: 'POST', signal: ctrl.signal, headers: { ...cab(), 'Content-Type': 'application/json' },
        body: JSON.stringify(body) });
      if (r.status === 409) { alimenta('Sigo con lo anterior.'); return alimenta(null); }
      if (!r.ok) throw new Error('voz ' + r.status);
      const lector = r.body.pipeThrough(new TextDecoderStream()).getReader(), L = lineas();
      const linea = l => { try { const j = JSON.parse(l); if (typeof j.a === 'string') animo = j.a; if (typeof j.t === 'string') alimenta(j.t); } catch {} };
      for (;;) {
        const { value, done } = await lector.read();
        if (g !== gen) return;
        if (done) break;
        L(value).forEach(linea);
      }
      L.fin().forEach(linea);
      alimenta(null);
    } catch (e) {
      if (g !== gen) return;
      log('no pude hablar con Claude: ' + (e?.message || e));
      sonido(150, 250); alimenta('No pude hablar con Claude.'); alimenta(null);
    }
  }
  // va diciendo cada frase completa en cuanto llega; null = ya no viene más
  function alimenta(t) {
    if (modo !== 'esperando' && modo !== 'hablando') return;
    if (t != null) { pendiente += t; respuesta += t; } else fin = true;
    for (let r; (r = corteFrase(pendiente)) >= 0;) { decir(pendiente.slice(0, r)); pendiente = pendiente.slice(r); }
    if (fin) { decir(pendiente); pendiente = ''; if (cola === 0) terminado(); }
  }
  function decir(s) {
    if (FUENTES.test(s)) callado = true;
    const limpio = limpia(s);
    if (callado || !/[\p{L}\p{N}]/u.test(limpio) || !boca) return;
    cola++;
    const g = gen;
    boca.decir(limpio, animo, () => { if (g === gen) terminoFrase(); });
    if (modo !== 'hablando') { cambia('hablando'); voz('habla'); oye(null); }
  }
  function terminoFrase() {
    cola = Math.max(0, cola - 1);
    if (fin && cola === 0 && modo === 'hablando') terminado();
  }
  // terminó de contestar: sigue escuchando sin necesidad de decir su nombre; más tiempo si te preguntó algo
  function terminado() {
    cambia('sigue');
    sigueMs = respuesta.trim().endsWith('?') ? SIGUE_PREGUNTO : SIGUE;
    sordoHasta = Date.now() + 800;  // lo último que dijo todavía suena en la bocina
    voz('escucha'); oye(sigueMs > SIGUE ? 'te escucho' : null);
  }

  // lo que contesta /api/oido/trozo: {estado, parcial, final, despierta}
  function oido(r) {
    const parcial = (r.parcial || '').trim(), final = r.final?.trim() || null, ahora = Date.now();
    if (parcial !== ultimoParcial) { ultimoParcial = parcial; ultimoCambio = ahora; }
    switch (modo) {
      case 'dormido':
        if (r.despierta) despertar(parcial);
        if (final && modo === 'comando') enviar(final);
        return;
      case 'comando':
        if (final) return enviar(final);
        if (parcial) oye(quitaLlamada(parcial.split(/\s+/).slice(prefijo).join(' '), palabra) || 'te escucho');
        else if (r.estado === 'dormido' && ahora - desde > 1500) return dormir();  // el servidor se rindió sin frase
        if (ahora - ultimoCambio > RINDE) dormir();
        return;
      case 'sigue':
        if (ahora < sordoHasta) return;
        if (final) return enviar(final);
        if (parcial || r.despierta) { cambia('comando'); voz('escucha'); oye(quitaLlamada(parcial, palabra) || 'te escucho'); return; }
        if (ahora - desde > sigueMs) dormir();
        return;
      case 'esperando':
      case 'hablando': {
        // su nombre mientras habla lo interrumpe; o que hables encima (lo que no viene en su respuesta)
        if (r.despierta && !esEco(parcial, respuesta)) { cortar(); despertar(parcial); return; }
        const i = parcial ? interrumpe(parcial, respuesta, antes, modo === 'esperando') : -1;
        if (i >= 0) {
          log('me interrumpiste');
          cortar();
          cambia('comando'); prefijo = i;  // desde esa palabra es tu nuevo pedido (sin su eco)
          voz('escucha'); oye(parcial.split(/\s+/).slice(i).join(' '));
        }
      }
    }
  }

  // ── envío de trozos: uno a la vez; si se juntan mientras contesta el servidor, van juntos en el siguiente ──
  let pend = [], enVuelo = false, pausaHasta = 0, avisos = new Set();
  const avisaUnaVez = (k, t) => { if (avisos.has(k)) return; avisos.add(k); log(t); oye(t); };
  function trozo(t) {
    if (!vivo || Date.now() < pausaHasta) return;
    pend.push(t);
    if (!enVuelo) vaciar();
  }
  async function vaciar() {
    enVuelo = true;
    while (pend.length && vivo) {
      const partes = pend; pend = [];
      const cuerpo = new Int16Array(partes.reduce((n, p) => n + p.length, 0));
      partes.reduce((o, p) => (cuerpo.set(p, o), o + p.length), 0);
      // fuera del reposo se le pide al servidor el reconocedor completo: para tu pedido, para interrumpirlo y para seguir
      const completo = modo !== 'dormido' ? '&despierto=1' : '';
      try {
        const r = await fetch(`/api/oido/trozo?s=${S}${completo}`, { method: 'POST', headers: { ...cab(), 'Content-Type': 'application/octet-stream' }, body: cuerpo });
        // sin Vosk no hay oído, pero la boca sigue (avisos por su cuenta y frases de la página)
        if (r.status === 503) { avisaUnaVez(503, 'Falta el reconocimiento de voz (Vosk): corre el instalador de voz y reinicia Orión.'); pend = []; enVuelo = false; return apagar(false); }
        if (r.status === 403) { avisaUnaVez(403, 'El servidor no aceptó la voz (token u origen).'); pausaHasta = Date.now() + 10000; continue; }
        if (!r.ok) throw new Error('oído ' + r.status);
        oido(await r.json());
      } catch (e) {
        avisaUnaVez('red', 'no llego al servidor de voz: ' + (e?.message || e));
        pausaHasta = Date.now() + 2000;  // el servidor reinicia: se tira el audio un par de segundos
      }
    }
    enVuelo = false;
  }

  // Orión habla primero: cada 15 s, en reposo y en silencio, pregunta si hay algo que decirte
  async function sondeo() {
    if (!vivo) return;
    setTimeout(sondeo, 15000);
    if (modo !== 'dormido' || Date.now() - ultimoCambio < 4000) return;
    try {
      const r = await fetch('/api/voz/proactivo', { headers: cab() });
      if (r.status !== 200) return;
      const j = await r.json();
      if (Number.isInteger(j?.id) && modo === 'dormido') { log('hablo primero (aviso ' + j.id + ')'); pedir({ proactivo: j.id }, () => sonido(1300, 200), null); }
    } catch {}
  }

  async function encender() {
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
      ctx ??= new AudioContext({ latencyHint: 'interactive' });
      boca ??= new Boca(ctx, cab);
      const codigo = `${Remuestreo}\nregisterProcessor('orion-oido', class extends AudioWorkletProcessor {
        constructor(o) { super(); this.r = new Remuestreo(o.processorOptions.rate); }
        process(ins) { const c = ins[0] && ins[0][0]; if (c) for (const t of this.r.push(c) || []) this.port.postMessage(t, [t.buffer]); return true; }
      });`;
      if (!modulo) {  // una vez por contexto: registrar el mismo procesador dos veces truena
        const url = URL.createObjectURL(new Blob([codigo], { type: 'text/javascript' }));
        await ctx.audioWorklet.addModule(url);
        URL.revokeObjectURL(url);
        modulo = true;
      }
      nodo = new AudioWorkletNode(ctx, 'orion-oido', { numberOfInputs: 1, numberOfOutputs: 0, processorOptions: { rate: ctx.sampleRate } });
      nodo.port.onmessage = e => trozo(e.data);
      ctx.createMediaStreamSource(stream).connect(nodo);
      if (ctx.state === 'suspended') {  // en un navegador normal el audio espera un clic
        ctx.resume().catch(() => {});
        const d = () => ctx.resume(); addEventListener('keydown', d, { once: true }); addEventListener('pointerdown', d, { once: true });
      }
      // cambiaste de micrófono o se desconectó: se vuelve a abrir
      stream.getAudioTracks()[0]?.addEventListener('ended', () => { log('se fue el micrófono: lo vuelvo a abrir'); apagar(false); setTimeout(() => vivo && encender(), 3000); });
      log(`escuchando (${ctx.sampleRate} Hz → 16 kHz)`);
    } catch (e) {
      avisaUnaVez('mic', 'No pude abrir el micrófono: ' + (e?.name || e));
    }
  }
  // suelta el micrófono; total=true también la boca y los avisos (al salir de la página)
  function apagar(total = true) {
    stream?.getTracks().forEach(t => t.stop()); stream = null;
    nodo?.port.close(); nodo?.disconnect(); nodo = null;
    if (total) { vivo = false; cortar(); ctx?.close().catch(() => {}); ctx = null; boca = null; modulo = false; voz('listo'); }
  }

  // una frase suelta con su voz (las burlas de la pelea, avisos de la página): no abre plática
  window.__orionDecir = t => {
    if (!boca || !t) return;
    cola++;
    const g = gen;
    boca.decir(limpia(String(t).slice(0, 140)), animo, () => { if (g === gen) terminoFrase(); });
  };
  addEventListener('pagehide', () => apagar(), { once: true });
  encender();
  setTimeout(sondeo, 15000);
}
