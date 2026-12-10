// Pruebas de las piezas puras del cliente de voz: `node pagina/voz-cliente.test.mjs` (sin paquetes)
import assert from 'node:assert/strict';
import { Remuestreo, lineas, limpia, corteFrase, FUENTES, esEco, interrumpe, quitaLlamada, CANCELA, CALLA } from './voz-cliente.js';

// remuestreo: 1 s a 48 kHz y a 44.1 kHz → 16 000 muestras en trozos de 200 ms, con la misma onda
for (const rate of [48000, 44100]) {
  const r = new Remuestreo(rate), trozos = [], f = 440;
  for (let i = 0; i < rate * 1.01; i += 128) {  // un poquito más de 1 s: el redondeo puede dejar la última muestra para después
    const b = new Float32Array(128).map((_, k) => 0.5 * Math.sin(2 * Math.PI * f * (i + k) / rate));
    trozos.push(...(r.push(b) ?? []));
  }
  assert.equal(trozos.length, 5, `${rate}: 5 trozos de 200 ms`);
  assert.ok(trozos.every(t => t.length === 3200));
  const todo = Int16Array.from(trozos.flatMap(t => [...t]));
  const pico = Math.max(...todo);
  assert.ok(pico > 0.45 * 32767 && pico < 0.51 * 32767, `${rate}: amplitud ${pico}`);
  // se parece a la misma senoide muestreada a 16 kHz (el promedio la retrasa un poquito: se compara con correlación)
  let c = 0, a = 0, b = 0;
  for (let n = 0; n < todo.length; n++) { const s = Math.sin(2 * Math.PI * f * n / 16000); c += todo[n] * s; a += todo[n] ** 2; b += s * s; }
  assert.ok(c / Math.sqrt(a * b) > 0.97, `${rate}: correlación ${c / Math.sqrt(a * b)}`);
}
assert.equal(new Remuestreo(48000).push(new Float32Array([2, -2, 2]))?.length ?? 0, 0, 'sin trozo completo no devuelve nada');

// ndjson partido en pedazos arbitrarios
const L = lineas();
assert.deepEqual(L('{"a":"feliz"}\n{"t":"Ho'), ['{"a":"feliz"}']);
assert.deepEqual(L('la."}\n\n{"t":" Qué'), ['{"t":"Hola."}']);
assert.deepEqual(L(' tal"}'), []);
assert.deepEqual(L.fin(), ['{"t":" Qué tal"}']);

// frases: un punto pegado a más texto no corta
assert.equal(corteFrase('Hola. Qué tal'), 5, 'corta justo después del punto');
assert.equal(corteFrase('abre open.spotify.com ya'), -1);
assert.equal(corteFrase('pesa 1.5 kilos'), -1);
assert.equal(corteFrase('uno\ndos'), 4);
assert.equal(corteFrase('listo.'), -1, 'al final espera a ver si sigue');

// texto hablable
assert.equal(limpia('Mira [esta canción](https://open.spotify.com/x) y corre `ls -la`.'), 'Mira esta canción y corre .');
assert.equal(limpia('Está en /Users/ana/Documents/notas.md o en C:\\Users\\ana\\x.txt'), 'Está en  o en');
assert.equal(limpia('**Listo** — https://ejemplo.com'), 'Listo —');
assert.ok(FUENTES.test('Sources: [x](y)') && FUENTES.test('  Fuentes:') && !FUENTES.test('Las fuentes de agua'));

// eco: lo que oyó es lo que él dijo
assert.ok(esEco('el clima de hoy es soleado', 'El clima de hoy es soleado, con 30 grados.'));
assert.ok(!esEco('pon música de rock', 'El clima de hoy es soleado.'));
assert.ok(!esEco('el clima', 'El clima de hoy.'), 'menos de 3 palabras no cuenta');

// interrumpir
const dijo = 'Hoy tienes tres juntas en la tarde';
assert.equal(interrumpe('hoy tienes tres juntas', dijo), -1, 'su propio eco no lo corta');
assert.equal(interrumpe('hoy tienes pon música de queen', dijo), 2, '4 palabras ajenas: corta desde la primera');
assert.equal(interrumpe('pon la canción de queen', dijo), -1, '"la" viene en su respuesta: la racha vuelve a empezar');
assert.equal(interrumpe('hoy tienes espera', dijo), 2, '"espera" corta solo');
assert.equal(interrumpe('no mejor', dijo), 0, '"no, mejor…" corta');
assert.equal(interrumpe('pon la canción de queen', dijo, '', true), -1, 'antes de hablar el ruido no corta');
assert.equal(interrumpe('jaja jaja jaja jaja', dijo), -1, 'reírte no es interrumpir');
assert.equal(interrumpe('Espérate', dijo, '', true), 0, 'acentos y mayúsculas no importan');

// la llamada no va en el pedido
assert.equal(quitaLlamada('oye orión qué hora es', 'orión'), 'qué hora es');
assert.equal(quitaLlamada('Orion, pon música', 'orión'), 'pon música');
assert.equal(quitaLlamada('oye pon música', 'orión'), 'oye pon música');
assert.equal(quitaLlamada('qué hora es', 'orión'), 'qué hora es');

assert.ok(CANCELA.test('olvídalo') && !CANCELA.test('olvídalo y pon música'));
assert.ok(CALLA.test('ya gracias') && !CALLA.test('ya pon la música'));

console.log('voz-cliente: todo bien');
