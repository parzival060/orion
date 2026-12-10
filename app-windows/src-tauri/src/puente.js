// Puente entre la página y la app de Windows. main.rs lo inyecta antes de que cargue la página, en cada carga.
// La página no cambia: habla con la app igual que en la Mac (window.webkit.messageHandlers.jarvis.postMessage).
(() => {
  const PUERTO = __PUERTO__;
  // el token solo es para la página propia del servidor local
  if (!['127.0.0.1', 'localhost'].includes(location.hostname) || location.port !== String(PUERTO)) return;
  window.__ORION_PLATAFORMA = 'windows';
  window.__ORION_TOKEN = __TOKEN__;
  const manda = m => {
    try { window.__TAURI_INTERNALS__?.invoke('mensaje', { m }).catch(e => console.warn('orión app:', e)); }
    catch (e) { console.warn('orión app:', e); }
  };
  window.webkit = { messageHandlers: { jarvis: { postMessage: manda } } };

  // 'widget' en el body = el cerebro chico (también mientras crece para un holograma; ahí la ventana no recibe clics)
  const widget = () => document.body?.classList.contains('widget');
  const corta = e => { e.stopImmediatePropagation(); e.preventDefault(); };

  // Con el detalle abierto, Esc o Ctrl+W regresan al widget: como en la Mac, la app gana sobre la página
  addEventListener('keydown', e => {
    if (widget() || !(e.key === 'Escape' || (e.ctrlKey && e.key.toLowerCase() === 'w'))) return;
    corta(e); manda({ esc: '1' });
  }, true);

  // En el widget: arrastrar lo mueve (lo hace Windows), un toque lo abre, la rueda o el pellizco cambian su tamaño
  let ini = null;
  addEventListener('pointerdown', e => {
    if (!widget()) return;
    corta(e);
    if (e.button === 0) ini = [e.screenX, e.screenY];
  }, true);
  addEventListener('pointermove', e => {
    if (!ini || !widget()) return;
    e.stopImmediatePropagation();
    if (Math.hypot(e.screenX - ini[0], e.screenY - ini[1]) > 3) { ini = null; manda({ arrastrar: '1' }); }  // con el botón aún abajo
  }, true);
  addEventListener('pointerup', e => {
    if (!widget()) return;
    corta(e);
    if (ini) { ini = null; manda({ abrir: '1' }); }
  }, true);
  for (const t of ['click', 'dblclick', 'contextmenu']) addEventListener(t, e => { if (widget()) corta(e); }, true);
  let rueda = 1, pendiente = false;  // los touchpads mandan muchas: se juntan en una por cuadro
  addEventListener('wheel', e => {
    if (!widget()) return;
    corta(e);
    // ponytail: una muesca de rueda (~100 px) ≈ 14 %; el pellizco llega como rueda con Ctrl
    rueda *= Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : e.deltaMode === 1 ? 0.04 : 0.0015));
    if (!pendiente) { pendiente = true; requestAnimationFrame(() => { manda({ tam: String(rueda) }); rueda = 1; pendiente = false; }); }
  }, { capture: true, passive: false });
})();
