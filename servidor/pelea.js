/* Protocolo pelea v2: "vamos a pelear". Boxeas contra el asistente con la cámara.
   El asistente entra como su cerebro (las mismas neuronas del widget) y se transforma en un boxeador 3D holográfico: un maniquí
   con esqueleto y animaciones reales (Quaternius, Universal Animation Library 2, CC0) dibujado como holograma (contorno de
   luz, líneas de escaneo, una banda que lo recorre) dentro de un ring con cuerdas de luz y bloom. Reacciona a tus golpes,
   se cubre, combina golpes y se burla con referencias; en el KO cae y al final vuelve a ser cerebro.
   Recursos: se carga solo al pedirlo (el modelo, 8 MB, también); usa el renderer del diagrama, que deja de dibujarse
   mientras dura; tus movimientos los lee MediaPipe Pose en la GPU. Al terminar: cámara apagada y todo liberado.
   Cómo se juega: golpea (brazo estirado rápido), cúbrete (las dos manos frente a la cara), esquiva hacia el lado contrario
   del golpe (su guante se carga en ámbar y el golpe viene más lento al principio) o agáchate cuando viene de arriba.
   Tus brazos se ven como guantes de box de partículas en primera persona (antes eran líneas: 30 nov). */
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';

const POSE = 'https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task';
// balance (30 nov, 2a pelea: 22 golpes a 1 en 38 s; tirar golpes sin parar le cancelaba todos sus ataques)
const DURA = 90, VIDA_K = 100, VIDA_O = 220;
// ponytail: umbrales a ojo, en anchos de hombro. Si no cuenta tus golpes, baja VEL_GOLPE; si cuenta de más, súbelo.
// Si las esquivas no entran, baja LADO / ABAJO (antes .42/.38 y no contó ninguna: 30 nov).
const VEL_GOLPE = 3.0, ESTIRADO = 1.0, LADO = .28, ABAJO = .26, VENTANA_ESQ = 450;
const CIAN = 0x7fe3ff, AMBAR = 0xffb86b;
const FRASES = {
  transforma: ['Modo pelea activado.', 'Cerebro a boxeador. Ahí te voy.'],
  inicio: ['Va, güey. No llores cuando te gane.', 'Guardia arriba. A ver de qué estás hecho.', '¿Neta quieres pelear con una IA? Órale.'],
  usuario: ['Ah, ¿con que esas tenemos?', 'Ok, esa sí dolió. A mi ego.', 'Suerte de principiante.', 'No te emociones, Rocky.', 'Esa estuvo bien puesta.'],
  combo: ['Esa fue de Canelo, a poco no.', '¿Quién te crees, Mike Tyson?', 'Combo de videojuego, güey: puro botón a lo loco.'],
  corte: ['¿Intercambio? Va, aguanta este.', 'Me pegas, te pego. Así es esto.'],
  asistente: ['¡Uy! Esa te la sentiste.', 'Te dije que te cubrieras.', 'Con esa guardia ni un superhéroe te salva.',
    'Flota como mariposa, güey. Tú ni flotas.', 'Ni en los videojuegos te dejan tan abierto.'],
  esquiva: ['Nada mal.', 'Te mueves bien para ser humano.', 'Ya te vi, Matrix.'],
  bloqueo: ['Buena guardia.', 'Ahí te cubriste. Bien.'],
  ganaU: ['Ok, ganaste. Pero me dejé.', 'Bien jugado, güey. La revancha es mía.', 'Me ganaste. Que no se entere nadie.'],
  ganaA: ['KO. Yo soy inevitable.', 'Gané. Vuelve cuando entrenes.', 'Ni modo, la máquina gana. Como en Terminator.'],
};
const una = k => FRASES[k][Math.random() * FRASES[k].length | 0];
const ease = k => k * k * (3 - 2 * k);

// el mismo golpe del otro lado: se intercambian los huesos _l/_r y se refleja en X
function espejo(clip) {
  const cambia = n => n.replace(/_l(?=\.|$)/, '_R§').replace(/_r(?=\.|$)/, '_l').replace('_R§', '_r');
  return new THREE.AnimationClip(clip.name + '_espejo', clip.duration, clip.tracks.map(t => {
    const v = t.values.slice();
    if (t.name.endsWith('.quaternion')) for (let i = 0; i < v.length; i += 4) { v[i + 1] = -v[i + 1]; v[i + 2] = -v[i + 2]; }
    else if (t.name.endsWith('.position')) for (let i = 0; i < v.length; i += 3) v[i] = -v[i];
    return new t.constructor(cambia(t.name), t.times, v);
  }));
}

// holograma con esqueleto: contorno (fresnel), líneas de escaneo y una banda de luz que lo recorre
function materialHolo() {
  return new THREE.ShaderMaterial({
    uniforms: { uTime: { value: 0 }, uCol: { value: new THREE.Color(CIAN) }, uHit: { value: 0 }, uOpac: { value: 0 } },
    vertexShader: `
      #include <common>
      #include <skinning_pars_vertex>
      varying vec3 vN, vV; varying float vY;
      void main() {
        #include <skinbase_vertex>
        #include <begin_vertex>
        #include <beginnormal_vertex>
        #include <skinnormal_vertex>
        #include <skinning_vertex>
        vec4 mv = modelViewMatrix * vec4(transformed, 1.);
        vN = normalize(normalMatrix * objectNormal); vV = normalize(-mv.xyz);
        vY = (modelMatrix * vec4(transformed, 1.)).y;
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      uniform vec3 uCol; uniform float uTime, uHit, uOpac; varying vec3 vN, vV; varying float vY;
      void main() {
        float f = pow(1. - abs(dot(normalize(vN), normalize(vV))), 2.2);
        float scan = .5 + .5 * sin(vY * 150. - uTime * 6.);
        float b = fract(vY * .45 - uTime * .3), banda = smoothstep(0., .03, b) * (1. - smoothstep(.03, .09, b));
        vec3 c = mix(uCol, vec3(1., .4, .28), uHit);
        gl_FragColor = vec4(c * (.06 + f * .9 + banda * .7), (.04 + f * .7 + scan * .04 + banda * .25) * uOpac);
      }`,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
  });
}

function puntosMat(size, color) {
  return new THREE.ShaderMaterial({
    uniforms: { uPx: { value: 1 }, uSize: { value: size }, uCol: { value: new THREE.Color(color) }, uMorph: { value: 0 }, uFade: { value: 1 } },
    vertexShader: `
      attribute vec3 aFrom; attribute float aD, aV; uniform float uPx, uSize, uMorph; varying float vA, vT;
      void main() {
        float t = clamp(uMorph * 1.6 - aD * .6, 0., 1.); t = t * t * (3. - 2. * t);
        vec3 d = position - aFrom, p = mix(aFrom, position, t);
        p.xz += vec2(-d.z, d.x) * .35 * sin(t * 3.14159);  // de cerebro a cuerpo, en espiral
        vec4 mv = modelViewMatrix * vec4(p, 1.);
        gl_PointSize = uSize * uPx * 3. / -mv.z; vA = aV; vT = t;
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      uniform vec3 uCol; uniform float uFade; varying float vA, vT;
      void main() {
        float a = smoothstep(.5, 0., length(gl_PointCoord - .5));
        gl_FragColor = vec4(mix(vec3(.65, .55, .98), uCol, vT), a * vA * uFade);
      }`,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
  });
}

export async function iniciar({ renderer, MP, decir, fin, cerebro }) {
  const cfg = await fetch('/api/config').then(r => r.json()).catch(() => ({}));
  const yo = cfg.usuario || 'Tú', el = cfg.asistente || 'Orión', esc = t => String(t).replace(/[&<>"]/g, c => `&#${c.charCodeAt(0)};`);
  // ── pantalla: el juego dibuja todo en el lienzo; encima solo el marcador y tus brazos
  const css = document.createElement('style');
  css.textContent = `
    body.pelea > *:not(#stage):not(#peleaHud):not(script):not(style) { visibility: hidden; }
    #peleaHud { position: fixed; inset: 0; pointer-events: none; color: #e9eef3; font-family: var(--sans); }
    #peleaHud .barras { position: absolute; top: 28px; left: 48px; right: 48px; display: grid; grid-template-columns: 1fr auto 1fr; gap: 28px; align-items: center; }
    #peleaHud .b span { display: flex; justify-content: space-between; margin-bottom: 8px; font: 500 12px/1 var(--mono); letter-spacing: .2em; }
    #peleaHud .b.o span { flex-direction: row-reverse; color: #ffb86b; }
    #peleaHud .b.k span { color: #7fe3ff; }
    #peleaHud .b div { height: 6px; background: rgba(233, 238, 243, .12); }
    #peleaHud .b i { display: block; height: 100%; transition: transform 260ms cubic-bezier(.16, 1, .3, 1); }
    #peleaHud .b.k i { background: #7fe3ff; transform-origin: left; }
    #peleaHud .b.o i { background: #ffb86b; transform-origin: right; }
    #peleaHud time { font: 600 34px/1 var(--mono); font-variant-numeric: tabular-nums; text-shadow: 0 0 12px rgba(127, 227, 255, .35); }
    #peleaHud .msg { position: absolute; left: 0; right: 0; top: 36%; text-align: center; font: 800 72px/1 var(--sans); letter-spacing: -.02em;
      text-shadow: 0 2px 24px rgba(5, 7, 10, .9); opacity: 0; transform: scale(.94); transition: opacity 140ms, transform 220ms cubic-bezier(.16, 1, .3, 1); }
    #peleaHud .msg.on { opacity: 1; transform: none; }
    #peleaHud .sub { position: absolute; left: 0; right: 0; bottom: 28px; text-align: center; font: 12px var(--mono); color: #9aa7b4; letter-spacing: .06em; }
    #peleaHud .combo { position: absolute; left: 48px; top: 90px; font: 600 15px var(--mono); color: #7fe3ff; letter-spacing: .1em; }
    #peleaHud .rojo { position: absolute; inset: 0; box-shadow: inset 0 0 160px rgba(255, 70, 50, .55); opacity: 0; transition: opacity 320ms ease-out; }
    #peleaHud .rojo.on { opacity: 1; transition: none; }
    @media (prefers-reduced-motion: reduce) { #peleaHud .msg { transition: none; } }`;
  document.head.appendChild(css);
  const hud = Object.assign(document.createElement('div'), { id: 'peleaHud' });
  hud.innerHTML = `<div class="rojo"></div>
    <div class="barras"><div class="b k"><span><b>${esc(yo).toUpperCase()}</b><em class="nk"></em></span><div><i></i></div></div><time>1:30</time>
    <div class="b o"><span><b>${esc(el).toUpperCase()}</b><em class="no"></em></span><div><i></i></div></div></div>
    <div class="combo"></div><div class="msg" role="status" aria-live="assertive"></div><div class="sub">«${esc(cfg.palabra || el)}, me rindo» o Esc para salir</div>`;
  document.body.appendChild(hud);
  document.body.classList.add('pelea');
  const $ = s => hud.querySelector(s);
  const video = Object.assign(document.createElement('video'), { muted: true, playsInline: true });
  let msgT = 0;
  const msg = (t, ms = 900) => { const m = $('.msg'); m.textContent = t; m.classList.add('on'); clearTimeout(msgT); msgT = setTimeout(() => m.classList.remove('on'), ms); };
  let hablaT = 0;
  const habla = (k, forzar) => { const t = performance.now(); if (forzar || t - hablaT > 3500) { hablaT = t; decir(una(k)); } };

  // ── escena: ring, tú de fondo, y el asistente
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x04060a);
  const cam = new THREE.PerspectiveCamera(42, innerWidth / innerHeight, .05, 60), CAM0 = new THREE.Vector3(0, 1.38, 3.3);
  cam.position.copy(CAM0); cam.lookAt(0, 1.12, 0);
  const vtex = new THREE.VideoTexture(video); vtex.colorSpace = THREE.SRGBColorSpace;
  const fondo = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({  // tu cámara de fondo: tenue, en espejo, recortada como "cover"
    uniforms: { uTex: { value: vtex }, uAsp: { value: 1 } },
    vertexShader: 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, .9999, 1.); }',
    fragmentShader: `uniform sampler2D uTex; uniform float uAsp; varying vec2 vUv;
      void main() { vec2 uv = vUv; float va = 4. / 3.; if (uAsp > va) uv.y = .5 + (uv.y - .5) * va / uAsp; else uv.x = .5 + (uv.x - .5) * uAsp / va;
        uv.x = 1. - uv.x; vec3 c = texture2D(uTex, uv).rgb; gl_FragColor = vec4(c * c * .12 + vec3(.002, .004, .007), 1.); }`,
    depthTest: false, depthWrite: false,
  }));
  fondo.renderOrder = -10; fondo.frustumCulled = false;
  scene.add(fondo);
  const piso = new THREE.Mesh(new THREE.PlaneGeometry(14, 14), new THREE.ShaderMaterial({  // piso del ring: retícula que se apaga a lo lejos
    vertexShader: 'varying vec3 vP; void main() { vP = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.); }',
    fragmentShader: `varying vec3 vP; void main() { vec2 g = abs(fract(vP.xy * 2.) - .5) / fwidth(vP.xy * 2.); float l = 1. - min(min(g.x, g.y), 1.);
      float r = length(vP.xy); float d = smoothstep(4.5, .5, r); gl_FragColor = vec4(vec3(.5, .89, 1.) * (l * .14 + smoothstep(1.6, 0., r) * .04) * d, 1.); }`,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
  }));
  piso.rotation.x = -Math.PI / 2;
  scene.add(piso);
  const cuerdas = new THREE.Group(), lm = new THREE.LineBasicMaterial({ color: CIAN, transparent: true, opacity: .35, blending: THREE.AdditiveBlending });
  for (const h of [.55, .9, 1.25]) cuerdas.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(
    [[-2.2, h, 2.4], [-2.2, h, -2.2], [2.2, h, -2.2], [2.2, h, 2.4]].map(p => new THREE.Vector3(...p))), lm));
  for (const [x, z] of [[-2.2, -2.2], [2.2, -2.2]]) cuerdas.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(x, 0, z), new THREE.Vector3(x, 1.4, z)]), lm));
  scene.add(cuerdas);
  const cono = new THREE.Mesh(new THREE.CylinderGeometry(.25, 1.6, 4.4, 40, 1, true), new THREE.ShaderMaterial({  // reflector
    vertexShader: 'varying float vY; void main() { vY = uv.y; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.); }',
    fragmentShader: 'varying float vY; void main() { gl_FragColor = vec4(vec3(.5, .85, 1.) * .012 * vY * vY, 1.); }',
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide,
  }));
  cono.position.y = 2.2;
  scene.add(cono);

  // ── el boxeador 3D (se carga mientras el cerebro empieza a deshacerse)
  const gltf = await new GLTFLoader().loadAsync('/assets/ual2.glb');
  const orion = gltf.scene, holo = materialHolo();
  let malla = null;
  orion.traverse(o => { if (o.isSkinnedMesh) { malla = o; o.material = holo; o.frustumCulled = false; } });
  scene.add(orion);
  const mixer = new THREE.AnimationMixer(orion), clips = Object.fromEntries(gltf.animations.map(c => [c.name, c]));
  clips.Melee_Hook_espejo = espejo(clips.Melee_Hook);
  const acc = {}, A = n => (acc[n] ??= Object.assign(mixer.clipAction(clips[n]), { _n: n }));
  let actual = null;
  function pose(n, { vel = 1, fade = .14, una = true, desde = 0, pausa = false } = {}) {
    const a = A(n);
    a.reset(); a.time = desde; a.timeScale = vel; a.paused = pausa;
    a.setLoop(una ? THREE.LoopOnce : THREE.LoopRepeat, una ? 1 : Infinity);
    a.clampWhenFinished = true;
    a.play();
    if (actual && actual !== a) actual.crossFadeTo(a, fade, false);
    actual = a;
    return a;
  }
  const guardia = () => pose('Melee_Hook', { pausa: true, fade: .18 });  // el inicio del gancho es una guardia de box
  mixer.addEventListener('finished', e => { if (e.action === actual && !e.action._quedar) guardia(); });
  guardia();
  mixer.update(0); orion.updateMatrixWorld(true);
  const manoD = orion.getObjectByName('hand_r'), manoI = orion.getObjectByName('hand_l'), cabeza = orion.getObjectByName('Head');

  // partículas: el cerebro que se vuelve cuerpo (y de regreso), y las que se le desprenden
  const N = cerebro ? Math.min(3000, cerebro.length / 3) : 2400, V = malla.geometry.attributes.position.count;
  const pG = new THREE.BufferGeometry(), pF = new Float32Array(N * 3), pP = new Float32Array(N * 3), pD = new Float32Array(N), pV = new Float32Array(N);
  const idx = Int32Array.from({ length: N }, () => Math.random() * V | 0), vv = new THREE.Vector3();
  let cx = 0, cy = 0, cz = 0, rad = 1e-6;
  const m = cerebro ? cerebro.length / 3 : 0;
  if (m) { for (let i = 0; i < m; i++) { cx += cerebro[i * 3]; cy += cerebro[i * 3 + 1]; cz += cerebro[i * 3 + 2]; } cx /= m; cy /= m; cz /= m;
    for (let i = 0; i < m; i++) rad = Math.max(rad, Math.hypot(cerebro[i * 3] - cx, cerebro[i * 3 + 1] - cy, cerebro[i * 3 + 2] - cz)); }
  for (let i = 0; i < N; i++) {
    const j = m ? (i * 7919) % m : 0;
    if (m) pF.set([(cerebro[j * 3] - cx) / rad * .55, (cerebro[j * 3 + 1] - cy) / rad * .55 + 1.25, (cerebro[j * 3 + 2] - cz) / rad * .55], i * 3);
    else { vv.randomDirection().multiplyScalar(.55 * Math.cbrt(Math.random())); pF.set([vv.x, vv.y + 1.25, vv.z], i * 3); }
    pV[i] = .4 + .6 * Math.random();
  }
  const objetivos = () => {  // dónde está cada partícula sobre el cuerpo, en la pose de ahora
    orion.updateMatrixWorld(true);
    for (let i = 0; i < N; i++) {
      malla.getVertexPosition(idx[i], vv).applyMatrix4(malla.matrixWorld);
      pP.set([vv.x, vv.y, vv.z], i * 3);
      pD[i] = Math.min(1, Math.abs(vv.y - 1.25) / 1.3) * .8 + Math.random() * .2;
    }
    for (const k of ['position', 'aD']) pG.attributes[k].needsUpdate = true;
  };
  pG.setAttribute('position', new THREE.BufferAttribute(pP, 3)); pG.setAttribute('aFrom', new THREE.BufferAttribute(pF, 3));
  pG.setAttribute('aD', new THREE.BufferAttribute(pD, 1)); pG.setAttribute('aV', new THREE.BufferAttribute(pV, 1));
  const pM = puntosMat(2.4, CIAN), particulas = new THREE.Points(pG, pM);
  particulas.frustumCulled = false;
  scene.add(particulas);
  objetivos();
  const chispa = (n, size, color) => {  // pools: chispas de golpe y partículas que se desprenden
    const g = new THREE.BufferGeometry(), P = new Float32Array(n * 3).fill(-99), Vl = new Float32Array(n * 3), vida = new Float32Array(n);
    g.setAttribute('position', new THREE.BufferAttribute(P, 3));
    const mat = new THREE.PointsMaterial({ color, size, sizeAttenuation: true, transparent: true, opacity: .9, depthWrite: false, blending: THREE.AdditiveBlending });
    const o = new THREE.Points(g, mat); o.frustumCulled = false; scene.add(o);
    let k = 0;
    return {
      o, g, mat,
      soltar(p, vel, cuantas) { for (let c = 0; c < cuantas; c++) { const i = k++ % n; P.set([p.x, p.y, p.z], i * 3); vv.randomDirection().multiplyScalar(vel); Vl.set([vv.x, vv.y, vv.z], i * 3); vida[i] = 1; } },
      paso(dt, sube = 0) { for (let i = 0; i < n; i++) if (vida[i] > 0) { vida[i] -= dt * 1.6; for (let j = 0; j < 3; j++) P[i * 3 + j] += Vl[i * 3 + j] * dt; P[i * 3 + 1] += sube * dt; if (vida[i] <= 0) P.set([0, -99, 0], i * 3); } g.attributes.position.needsUpdate = true; },
    };
  };
  const golpes = chispa(320, .035, 0xffd9a0), polvo = chispa(240, .018, CIAN);
  const aviso = new THREE.Mesh(new THREE.SphereGeometry(.09, 16, 12), new THREE.MeshBasicMaterial({ color: AMBAR, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false }));
  scene.add(aviso);

  // ── tus guantes de box: dos nubes de partículas en primera persona; al golpear salen disparados hacia su cara
  const guantes = [-1, 1].map(lado => {
    // forma: puño grande, pulgar hacia adentro, puño de la muñeca y su cinta. Contorno holográfico (fresnel) + partículas encima
    const uni = { uPx: { value: 1 }, uT: { value: 0 }, uHit: { value: 0 }, uFade: { value: 0 }, uGuard: { value: 0 } };
    const color = `vec3 col() { return mix(vec3(1., .26, .2), vec3(1., .93, .86), clamp(uHit * .85, 0., 1.)); }`;
    const piel = new THREE.ShaderMaterial({
      uniforms: uni,
      vertexShader: `varying vec3 vN, vV; void main() { vec4 mv = modelViewMatrix * vec4(position, 1.); vN = normalize(normalMatrix * normal); vV = normalize(-mv.xyz); gl_Position = projectionMatrix * mv; }`,
      fragmentShader: `uniform float uHit, uFade, uGuard, uT; varying vec3 vN, vV; ${color}
        void main() { float f = 1. - abs(dot(vN, vV)); float a = pow(f, 2.4) * .62 + .05 + .03 * sin(uT * 6. + vN.y * 8.);
          gl_FragColor = vec4(col(), (a + uGuard * .08) * uFade); }`,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const o = new THREE.Group();
    const puno = new THREE.Mesh(new THREE.SphereGeometry(1, 28, 20), piel); puno.scale.set(.05, .056, .064);
    const pulgar = new THREE.Mesh(new THREE.CapsuleGeometry(.016, .032, 6, 14), piel);
    pulgar.position.set(-lado * .047, -.012, -.006); pulgar.rotation.set(1.25, 0, -lado * .35);
    const muneca = new THREE.Mesh(new THREE.CylinderGeometry(.04, .037, .06, 28, 1, true), piel);
    muneca.rotation.x = Math.PI / 2; muneca.position.z = .072;
    const cinta = new THREE.Mesh(new THREE.TorusGeometry(.041, .0045, 8, 40), new THREE.ShaderMaterial({
      uniforms: uni, vertexShader: 'void main() { gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.); }',
      fragmentShader: `uniform float uHit, uFade; ${color} void main() { gl_FragColor = vec4(col(), .32 * uFade); }`,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    }));
    cinta.position.z = .058;
    // partículas sobre la superficie: el brillo que se desprende al golpear sale de aquí
    const n = 520, P = new Float32Array(n * 3), B = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      vv.randomDirection();
      if (i % 5) P.set([vv.x * .053, vv.y * .059, vv.z * .067], i * 3);
      else { const a = Math.random() * 6.2832; P.set([Math.cos(a) * .042, Math.sin(a) * .045, .045 + Math.random() * .055], i * 3); }
      B[i] = .3 + .7 * Math.random() ** 3;
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(P, 3)); g.setAttribute('aB', new THREE.BufferAttribute(B, 1));
    const puntos = new THREE.Points(g, new THREE.ShaderMaterial({
      uniforms: uni,
      vertexShader: `attribute float aB; uniform float uPx, uT; varying float vB;
        void main() {
          vec3 p = position * (1. + .03 * sin(uT * 5. + aB * 40.));  // titilan: es luz, no un objeto sólido
          vec4 mv = modelViewMatrix * vec4(p, 1.);
          gl_PointSize = (.5 + aB) * uPx * 3. / -mv.z; vB = aB;
          gl_Position = projectionMatrix * mv;
        }`,
      fragmentShader: `uniform float uHit, uFade; varying float vB; ${color}
        void main() { float a = smoothstep(.5, 0., length(gl_PointCoord - .5)); gl_FragColor = vec4(mix(col(), vec3(1.), vB * .4), a * vB * .8 * uFade); }`,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    }));
    o.add(puno, pulgar, muneca, cinta, puntos);
    o.traverse(x => { x.frustumCulled = false; x.renderOrder = 5; });
    o.rotation.set(.95, lado * .3, lado * -.2);  // vistos desde atrás: nudillos al frente, la muñeca baja hacia ti
    cam.add(o);
    return { o, mat: { uniforms: uni }, lado, x: lado * .13, y: -.16, z: -.5, tx: lado * .13, ty: -.16, tz: -.5, visto: false, guardia: false, tGolpe: -1e4 };
  });
  scene.add(cam);
  const estela = chispa(180, .006, 0xff6a50), MIRA = new THREE.Vector3(0, .035, -.95), gp = new THREE.Vector3();
  function moverGuantes(now, dt) {
    const a = 1 - Math.exp(-dt * 22), sale = S.fase === 'transforma' || S.salida;
    for (const g of guantes) {
      g.x += (g.tx - g.x) * a; g.y += (g.ty - g.y) * a; g.z += (g.tz - g.z) * a;
      const k = (now - g.tGolpe) / 230, emp = k >= 0 && k < 1 ? Math.sin(Math.PI * k) : 0;  // el golpe: va y regresa en 230 ms
      gp.set(g.x, g.y, g.z).lerp(MIRA, emp * .75);
      g.o.position.copy(gp);
      g.o.scale.setScalar(1 + emp * .12);
      const u = g.mat.uniforms;
      u.uT.value = now / 1000; u.uHit.value *= .9;
      u.uFade.value += ((g.visto && !sale ? 1 : 0) - u.uFade.value) * a * .6;
      u.uGuard.value += ((g.guardia ? 1 : 0) - u.uGuard.value) * a;
      if (emp > .25) estela.soltar(g.o.getWorldPosition(vv), .12, 3);
    }
    estela.paso(dt);
  }

  // ── bloom: solo mientras peleas (y a media resolución, para que no pese)
  const comp = new EffectComposer(renderer);
  comp.setPixelRatio(1);
  const bloom = new UnrealBloomPass(new THREE.Vector2(innerWidth / 2, innerHeight / 2), .75, .35, .5);  // solo brilla lo que ya es luz
  comp.addPass(new RenderPass(scene, cam)); comp.addPass(bloom); comp.addPass(new OutputPass());
  const ajustar = () => {
    cam.aspect = innerWidth / innerHeight; cam.updateProjectionMatrix(); comp.setSize(innerWidth, innerHeight);
    guantes.forEach(g => g.mat.uniforms.uPx.value = innerHeight / 900);
    fondo.material.uniforms.uAsp.value = innerWidth / innerHeight; pM.uniforms.uPx.value = innerHeight / 900;
  };
  addEventListener('resize', ajustar);
  ajustar();

  // ── estado del juego
  const S = { fase: 'transforma', t0: performance.now(), vidaK: VIDA_K, vidaO: VIDA_O, golpesK: 0, golpesO: 0, esquivas: 0, bloqueos: 0,
    combo: 0, comboT: 0, ataque: null, proxAtaque: 0, guardiaO: 0, centro: null, ancho: .25, cal: [], prev: null, ultGolpe: [0, 0],
    kev: {}, hist: [], racha: [], pausa: 0, sacude: 0 };
  let terminado = false, ultPose = 0, stream, poseDet, ultT = performance.now();
  const marcador = () => {
    $('.b.k i').style.transform = `scaleX(${Math.max(0, S.vidaK) / VIDA_K})`; $('.b.o i').style.transform = `scaleX(${Math.max(0, S.vidaO) / VIDA_O})`;
    $('.nk').textContent = S.golpesK ? `${S.golpesK} golpes` : ''; $('.no').textContent = S.golpesO ? `${S.golpesO} golpes` : '';
  };
  marcador();
  habla('transforma', true);
  (async () => {  // cámara y pose, mientras se transforma
    // la cámara de la Mac, no la del iPhone (Continuidad): se elige por nombre y, si no hay, se cae a la de siempre
    const md = navigator.mediaDevices, base = { width: 640, height: 480 };
    const dePropia = l => /facetime|integrad|built-in|macbook|imac|studio display/i.test(l) && !/iphone|ipad|iriun|obs|virtual/i.test(l);
    let cams = (await md.enumerateDevices()).filter(d => d.kind === 'videoinput');
    stream = await md.getUserMedia({ video: cams.find(d => dePropia(d.label)) ? { ...base, deviceId: { exact: cams.find(d => dePropia(d.label)).deviceId } } : { ...base, facingMode: 'user' }, audio: false });
    if (!dePropia(stream.getVideoTracks()[0].label)) {  // las etiquetas solo salían con permiso (o es Iriun, OBS, iPhone): reintenta ya con ellas
      cams = (await md.enumerateDevices()).filter(d => d.kind === 'videoinput');
      const mac = cams.find(d => dePropia(d.label));
      if (mac) { stream.getTracks().forEach(t => t.stop()); stream = await md.getUserMedia({ video: { ...base, deviceId: { exact: mac.deviceId } }, audio: false }); }
    }
    video.srcObject = stream; await video.play();
    const { FilesetResolver, PoseLandmarker } = await import(MP + '/vision_bundle.mjs');
    poseDet = await PoseLandmarker.createFromOptions(await FilesetResolver.forVisionTasks(MP + '/wasm'),
      { baseOptions: { modelAssetPath: POSE, delegate: 'GPU' }, runningMode: 'VIDEO', numPoses: 1 });
  })().catch(e => { console.warn(e); msg(e.name === 'NotAllowedError' ? 'Sin permiso de cámara' : 'No pude abrir la cámara', 2500); setTimeout(() => detener('error'), 2600); });

  const X = p => 1 - p.x;  // en espejo: tu izquierda es la izquierda de la pantalla
  function leerPose(now) {
    if (!poseDet || now - ultPose < 33 || video.readyState < 2) return;
    const dt = (now - ultPose) / 1000;
    ultPose = now;
    // ponytail: __poseFalsa es la entrada de pruebas (sin cámara); en uso normal no existe
    const L = globalThis.__poseFalsa ? globalThis.__poseFalsa(now) : poseDet.detectForVideo(video, now).landmarks?.[0];
    if (!L) { S.kev = {}; guantes.forEach(g => g.visto = false); return; }
    const [nariz, hI, hD, cI, cD, mI, mD] = [L[0], L[11], L[12], L[13], L[14], L[15], L[16]];
    const ancho = Math.max(.08, Math.hypot(hI.x - hD.x, hI.y - hD.y));
    if (S.fase === 'calibra') S.cal.push([X(nariz), nariz.y, ancho]);
    const c = S.centro || [X(nariz), nariz.y];
    const dx = (X(nariz) - c[0]) / S.ancho, dy = (nariz.y - c[1]) / S.ancho;
    const cerca = q => Math.abs(X(q) - X(nariz)) < .95 * ancho && q.y < nariz.y + .6 * ancho;
    S.kev = { dx, dy, guardia: cerca(mI) && cerca(mD) };
    S.hist.push([now, dx, dy, S.kev.guardia]);
    while (S.hist.length && now - S.hist[0][0] > 900) S.hist.shift();
    if (S.prev && S.fase === 'pelea') {  // golpe: la muñeca sale rápido y el brazo queda estirado
      [[mI, hI, 0], [mD, hD, 1]].forEach(([q, h, k]) => {
        const p = S.prev[k], vel = Math.hypot(X(q) - p[0], q.y - p[1]) / ancho / dt, est = Math.hypot(q.x - h.x, q.y - h.y) / ancho;
        if (vel > VEL_GOLPE && est > ESTIRADO && now - S.ultGolpe[k] > 340) { S.ultGolpe[k] = now; golpeTuyo(now, k); }
      });
    }
    S.prev = [[X(mI), mI.y], [X(mD), mD.y]];
    // tus guantes siguen tus muñecas: en anchos de hombro respecto a tu cara, llevados a primera persona
    const c0 = S.centro || [X(nariz), nariz.y], an = S.centro ? S.ancho : ancho;
    [[mI, hI], [mD, hD]].forEach(([q, h], k) => {
      const g = guantes[k];
      g.tx = Math.max(-.32, Math.min(.32, g.lado * .07 + (X(q) - c0[0]) / an * .2));  // separados: no te tapan al asistente
      g.ty = Math.max(-.36, Math.min(.08, -.13 - (q.y - c0[1]) / an * .12));
      g.tz = -.5 - Math.max(0, Math.min(.15, (h.z - q.z) * .3));  // la muñeca más cerca de la cámara que el hombro: el guante se adelanta
      g.visto = (q.visibility ?? 1) > .4;
      g.guardia = S.kev.guardia;
    });
  }

  // sonidos sintetizados con WebAudio: sin archivos ni descargas; el contexto se cierra al terminar la pelea
  const sfx = (() => {
    const ac = new AudioContext(), comp = ac.createDynamicsCompressor(), sal = ac.createGain();
    sal.gain.value = 2; comp.connect(ac.destination); sal.connect(comp); ac.resume();  // ganancia antes del compresor: suena lleno sin saturar
    const ruido = ac.createBuffer(1, ac.sampleRate * .4 | 0, ac.sampleRate), d = ruido.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    const env = (g, vol, t, dur) => { g.gain.setValueAtTime(vol, t); g.gain.exponentialRampToValueAtTime(.001, t + dur); };
    function tono(f0, f1, dur, vol, t) {  // golpe sordo: seno que cae de tono
      const o = ac.createOscillator(), g = ac.createGain();
      o.frequency.setValueAtTime(f0, t); o.frequency.exponentialRampToValueAtTime(f1, t + dur); env(g, vol, t, dur);
      o.connect(g).connect(sal); o.start(t); o.stop(t + dur);
    }
    function soplo(tipo, f0, f1, q, dur, vol, t) {  // ruido filtrado: el chasquido del impacto o el aire del golpe
      const n = ac.createBufferSource(), f = ac.createBiquadFilter(), g = ac.createGain();
      n.buffer = ruido; f.type = tipo; f.Q.value = q;
      f.frequency.setValueAtTime(f0, t); f.frequency.exponentialRampToValueAtTime(f1, t + dur); env(g, vol, t, dur);
      n.connect(f).connect(g).connect(sal); n.start(t); n.stop(t + dur);
    }
    const t = () => ac.currentTime;
    return {
      golpe(combo) { const k = 1 + Math.min(4, combo - 1) * .07, a = t();  // tu golpe: seco, más agudo con el combo, con chispa holográfica
        tono(150 * k, 50, .14, .9, a); soplo('lowpass', 3200, 400, .7, .07, .7, a); soplo('bandpass', 4200, 2400, 6, .1, .16, a + .01); },
      recibe() { const a = t();  // su golpe: grave y pesado, con retumbo
        tono(95, 32, .32, 1, a); soplo('lowpass', 1800, 150, .8, .16, .9, a); tono(55, 38, .5, .35, a + .02); },
      bloqueo() { const a = t(); tono(230, 120, .08, .7, a); soplo('lowpass', 900, 300, 1, .07, .7, a); },
      aire(vol = .3) { soplo('bandpass', 450, 1800, 1, .22, vol * 3, t()); },
      cerrar() { ac.close(); },
    };
  })();
  function impacto(fuerza) { S.pausa = performance.now() + 70 * fuerza; S.sacude = .05 * fuerza; }
  function golpeTuyo(now, mano) {
    const gu = guantes[mano]; gu.tGolpe = now; gu.mat.uniforms.uHit.value = S.guardiaO > now ? .45 : 1;
    const p = cabeza.getWorldPosition(new THREE.Vector3());
    if (S.guardiaO > now) {
      msg('Bloqueó', 450); sfx.bloqueo(); golpes.soltar((mano ? manoI : manoD).getWorldPosition(new THREE.Vector3()), 1.2, 16); impacto(.5);
      return;
    }
    const intercambio = S.ataque && now < S.ataque.golpe;  // le pegas mientras carga: se lo llevas, pero su golpe igual sale
    S.combo = now - S.comboT < 1300 ? S.combo + 1 : 1;
    S.comboT = now;
    S.vidaO -= 4 + Math.min(5, (S.combo - 1) * 1.5);
    S.golpesK++;
    sfx.golpe(S.combo);
    holo.uniforms.uHit.value = 1;
    golpes.soltar(p, 1.6 + S.combo * .2, 40 + S.combo * 8);
    impacto(1 + Math.min(1, S.combo * .2));
    if (!intercambio) pose('Hit_Knockback', { vel: 1.4, fade: .06 });
    else if (Math.random() < .3) habla('corte');
    S.racha.push(now);
    S.racha = S.racha.filter(t => now - t < 1600);
    // si tiras golpes sin parar se cubre (como cualquiera): con 2 seguidos a veces, con 3 casi siempre
    if (!intercambio && Math.random() < (S.racha.length >= 3 ? .75 : S.racha.length === 2 ? .45 : 0)) S.guardiaO = now + 1200;
    $('.combo').textContent = S.combo > 1 ? `COMBO ×${S.combo}` : '';
    marcador();
    if (S.combo >= 3) habla('combo'); else if (Math.random() < .3) habla('usuario');
    if (S.vidaO <= 0) terminar(now);
  }

  const ATAQUES = {  // anim, de qué lado viene (para esquivar al contrario), mano, cuándo pega (s de la animación) y fin del aviso
    izq: { n: 'Melee_Hook', mano: () => manoD, imp: .29, carga: .15 },
    der: { n: 'Melee_Hook_espejo', mano: () => manoI, imp: .29, carga: .15 },
    arriba: { n: 'OverhandThrow', mano: () => manoD, imp: .55, carga: .33 },
  };
  function atacar(now, combo = false) {
    const tipo = ['izq', 'der', 'arriba'][Math.random() * 3 | 0], a = ATAQUES[tipo], aviso_ms = combo ? 380 : 620;
    const acc = pose(a.n, { vel: a.carga / (aviso_ms / 1000), fade: .1 });
    sfx.aire(.12);  // el aire de su brazo al cargar: te avisa de oído
    acc._quedar = true;
    S.ataque = { tipo, a, acc, t0: now, golpe: now + aviso_ms + (a.imp - a.carga) / 1.25 * 1000, cargado: false, aviso_ms };
  }
  function resolverAtaque(now) {
    const at = S.ataque, h = S.hist.filter(x => now - x[0] < VENTANA_ESQ);
    // esquiva si en el último medio segundo te moviste al lado contrario (o te agachaste con el de arriba)
    const libra = at.tipo === 'arriba' ? h.some(x => x[2] > ABAJO) : at.tipo === 'izq' ? h.some(x => x[1] > LADO) : h.some(x => x[1] < -LADO);
    const cubre = h.length && h.filter(x => x[3]).length / h.length > .5;
    if (libra) { sfx.aire(.35); S.esquivas++; msg('¡Esquivaste!', 600); if (Math.random() < .4) habla('esquiva'); }
    else if (cubre) { sfx.bloqueo(); S.bloqueos++; msg('Bloqueado', 500); impacto(.4); if (Math.random() < .3) habla('bloqueo'); }
    else {
      S.vidaK -= 12; S.golpesO++;
      sfx.recibe();
      $('.rojo').classList.add('on'); setTimeout(() => $('.rojo').classList.remove('on'), 80);
      impacto(1.3); habla('asistente'); marcador();
      if (S.vidaK <= 0) return terminar(now);
    }
    S.ataque.fin = now + 260;
  }

  function terminar(now) {
    if (S.fase === 'fin') return;
    S.fase = 'fin'; S.tFin = now; S.ataque = null; aviso.material.opacity = 0;
    S.gana = S.vidaO <= 0 ? 'usuario' : S.vidaK <= 0 ? 'asistente' : S.vidaK / VIDA_K >= S.vidaO / VIDA_O ? 'usuario' : 'asistente';
    if (S.gana === 'usuario') {
      const a = pose('LayToIdle', { vel: -.55, desde: clips.LayToIdle.duration, fade: .2 });  // se cae (levantarse, al revés y lento)
      a._quedar = true;
    } else { const a = pose('Idle_FoldArms_Loop', { una: false, fade: .3 }); a._quedar = true; }
    msg(S.gana === 'usuario' ? (S.vidaO <= 0 ? 'K.O.' : 'Ganaste') : (S.vidaK <= 0 ? 'K.O.' : `Ganó ${el}`), 3200);
    habla(S.gana === 'usuario' ? 'ganaU' : 'ganaA', true);
  }

  function detener(motivo) {
    if (terminado) return;
    terminado = true;
    removeEventListener('resize', ajustar);
    stream?.getTracks().forEach(t => t.stop());
    poseDet?.close();
    sfx.cerrar();
    mixer.stopAllAction(); mixer.uncacheRoot(orion);
    scene.traverse(o => { o.geometry?.dispose(); if (o.material) [].concat(o.material).forEach(x => x.dispose()); });
    vtex.dispose(); bloom.dispose(); comp.dispose();
    renderer.setRenderTarget(null);
    hud.remove(); css.remove();
    document.body.classList.remove('pelea');
    fin({ motivo, gana: S.gana || null, golpes_usuario: S.golpesK, golpes_asistente: S.golpesO, esquivas: S.esquivas, bloqueos: S.bloqueos,
      vida_usuario: Math.max(0, S.vidaK), vida_asistente: Math.max(0, S.vidaO), segundos: Math.round((performance.now() - S.t0) / 1000) });
  }

  return {
    detener,
    render(now) {
      if (terminado) return;
      const dt = Math.min(.05, (now - ultT) / 1000);
      ultT = now;
      leerPose(now);
      const t = now / 1000;
      holo.uniforms.uTime.value = t;
      holo.uniforms.uHit.value *= .88;
      if (now > S.pausa) mixer.update(dt);  // pausa de impacto: un instante congelado cuando conecta un golpe
      // respira y se mueve en su lugar
      orion.position.y = Math.sin(t * 4.2) * .012;
      orion.position.x = Math.sin(t * 1.3) * .07;
      orion.rotation.y = Math.sin(t * .9) * .08;
      if (S.fase === 'transforma') {  // cerebro → boxeador
        const k = Math.min(1, Math.max(0, (now - S.t0 - 300) / 1900));
        pM.uniforms.uMorph.value = ease(k);
        holo.uniforms.uOpac.value = ease(Math.max(0, (k - .65) / .35));
        pM.uniforms.uFade.value = 1 - ease(Math.max(0, (k - .85) / .15)) * .85;
        if (k >= 1 && poseDet) { S.fase = 'calibra'; msg('Ponte en guardia frente a la cámara', 2200); }
      } else if (S.fase === 'calibra') {
        if (S.cal.length > 40) {
          const med = i => S.cal.map(c => c[i]).sort((a, b) => a - b)[S.cal.length >> 1];
          S.centro = [med(0), med(1)]; S.ancho = med(2);
          S.fase = 'cuenta'; S.tCuenta = now;
          habla('inicio', true);
          pose('Yes', { fade: .2 })._quedar = false;
        }
      } else if (S.fase === 'cuenta') {
        const n = 3 - Math.floor((now - S.tCuenta) / 800);
        if (n !== S.n) { S.n = n; msg(n > 0 ? String(n) : '¡A pelear!', 700); }
        if (n <= 0) { S.fase = 'pelea'; S.tPelea = now; S.proxAtaque = now + 1400; guardia(); }
      } else if (S.fase === 'pelea') {
        const quedan = Math.max(0, DURA - (now - S.tPelea) / 1000);
        $('time').textContent = `${quedan / 60 | 0}:${String(Math.ceil(quedan % 60) % 60).padStart(2, '0')}`;
        if (quedan <= 0) terminar(now);
        const at = S.ataque;
        if (!at && now > S.proxAtaque && S.guardiaO < now) atacar(now);
        if (at) {
          const carg = now < at.t0 + at.aviso_ms;
          if (!carg && !at.cargado) { at.cargado = true; at.acc.timeScale = 1.25; }  // sale el golpe
          aviso.position.copy(at.a.mano().getWorldPosition(vv));
          aviso.material.opacity = carg ? .35 + .35 * Math.sin(now / 45) : 0;
          if (now >= at.golpe && !at.fin) resolverAtaque(now);
          if (S.ataque && at.fin && now > at.fin) {
            S.ataque = null; at.acc._quedar = false;
            // a veces encadena otro; si vas ganando por mucho, ataca más seguido
            const ventaja = S.vidaK / VIDA_K - S.vidaO / VIDA_O;
            if (Math.random() < .35 + Math.max(0, ventaja) * .4) atacar(now + 120, true);
            else { guardia(); S.proxAtaque = now + (1000 + Math.random() * 900) * (1 - Math.max(0, ventaja) * .45); }
          }
        }
        if (S.guardiaO > now && !S.ataque && actual?._n !== 'Melee_Hook_Rec') pose('Melee_Hook_Rec', { pausa: true, desde: .53, fade: .1 });
        if (S.guardiaO < now && actual?._n === 'Melee_Hook_Rec' && !S.ataque) guardia();
        if (now - S.comboT > 1300) $('.combo').textContent = '';
      } else if (S.fase === 'fin' && now - S.tFin > 3400) {  // regresa a ser cerebro
        if (!S.salida) { S.salida = now; objetivos(); }
        const k = Math.min(1, (now - S.salida) / 1600);
        holo.uniforms.uOpac.value = 1 - ease(Math.min(1, k * 2.5));
        pM.uniforms.uFade.value = .15 + .85 * ease(Math.min(1, k * 3));
        pM.uniforms.uMorph.value = 1 - ease(Math.max(0, (k - .2) / .8));
        if (k >= 1) return detener('terminó');
      }
      // partículas que se le desprenden, chispas, cámara con sacudida
      if (holo.uniforms.uOpac.value > .5 && Math.random() < .7) { malla.getVertexPosition(Math.random() * V | 0, vv).applyMatrix4(malla.matrixWorld); polvo.soltar(vv, .08, 2); }
      polvo.paso(dt, .25); golpes.paso(dt); moverGuantes(now, dt);
      S.sacude *= .86;
      cam.position.set(CAM0.x + (Math.random() - .5) * S.sacude, CAM0.y + (Math.random() - .5) * S.sacude, CAM0.z);
      cam.lookAt(0, 1.12, 0);
      comp.render(dt);
    },
  };
}
