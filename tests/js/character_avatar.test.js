'use strict';
// Tests for static/js/character-avatar.js (plan B5 "Avatar", B7 mood mapping,
// B8 settings). The pure helpers are tested directly; the load / show / hide /
// destroy lifecycle runs against mocks of the browser: fetch, a Worker that
// runs the real worker pipeline (character-psd-worker.js handleMessage) in
// this process, a WebGL1 context that counts live GL objects, the DOM and
// requestAnimationFrame. The real headless-Chrome check is in the B5 report.
// Run: node --test tests/js/   (all JS tests), or
//      node --test tests/js/character_avatar.test.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const CharacterAvatar = require('../../static/js/character-avatar.js');
const Core = require('../../static/js/character-rig-core.js');
const PsdWorker = require('../../static/js/character-psd-worker.js');
const { VENDOR, agPsd, Rigger, RigRuntime, GenericParts } = require('./helpers/psd.js');
const { syntheticRig } = require('./helpers/synthetic.js');
const { RigRenderer } = require(path.join(VENDOR, 'renderer.js'));

const built = syntheticRig();               // 512 x 512 See-Through-style PSD
const PSD = new Uint8Array(built.bytes);
const PSD_URL = '/character-files/abc/layers.psd';
const SETTINGS_URL = '/character-files/abc/rig-settings.json';
const tick = () => new Promise(r => setImmediate(r));

// ---------------------------------------------------------------------------
// Pure helpers
// ---------------------------------------------------------------------------

test('moodToPreset: plan B7 mapping, word variants, negation, anything else neutral', () => {
  const m = CharacterAvatar.moodToPreset;
  const table = {
    smile: ['happy', 'Happy', 'happiness', 'excited', 'exciting', 'Excitement', 'playful', 'romantic', 'romance', 'a happy, light mood'],
    surprise: ['surprised', 'surprise', 'Surprising!', 'shocked', 'shocking'],
    usume: ['calm', 'calming', 'relaxed', 'relaxing', 'sleepy', 'sad', 'sadness', 'calm and slightly sad'],
    jito: ['annoyed', 'annoying', 'sceptical', 'skeptical', 'Skepticism'],
    neutral: ['neutral', 'curious', 'informative', 'mysterious', 'tense', '', '   ', 'not happy', 'never sad', 'roman',
      'unhappy', 'sadistic', 'sleepless', 'calmar', null, undefined, 42, {}]
  };
  for (const [preset, moods] of Object.entries(table)) {
    for (const mood of moods) assert.equal(m(mood), preset, JSON.stringify(mood));
  }
  // The first mood word decides; a negated word is skipped.
  assert.equal(m('surprised but happy'), 'surprise');
  assert.equal(m('not sad, rather excited'), 'smile');
  // Every result is a preset the core knows (or neutral).
  for (const preset of Object.keys(table)) assert.ok(Core.PRESET_ORDER.includes(preset), preset);
});

test('computeLayout matches Live2DAvatar.positionModel (80 % / 90 %, centred, 50 px down)', () => {
  const L = CharacterAvatar.computeLayout;
  assert.deepEqual(L(768, 768, 1280, 800), { scale: 0.9375, width: 720, height: 720, left: 280, top: 90 });
  // A wide window is limited by height, a narrow one by width.
  const wide = L(1000, 500, 3000, 600);
  assert.equal(wide.scale, 600 * 0.9 / 500);
  const narrow = L(1000, 500, 500, 2000);
  assert.equal(narrow.scale, 500 * 0.8 / 1000);
  // The positionModel formula: centre at (w/2, h/2 + 50) for any size.
  for (const [pw, ph, ww, wh] of [[768, 768, 1920, 1080], [1280, 900, 800, 1200], [600, 1000, 1366, 768]]) {
    const b = L(pw, ph, ww, wh);
    const scale = Math.min((ww * 0.8) / pw, (wh * 0.9) / ph);
    assert.ok(Math.abs(b.scale - scale) < 1e-12);
    assert.ok(Math.abs(b.left + b.width / 2 - ww / 2) < 1e-9);
    assert.ok(Math.abs(b.top + b.height / 2 - (wh / 2 + 50)) < 1e-9);
    assert.ok(b.width <= ww * 0.8 + 1e-9 && b.height <= wh * 0.9 + 1e-9);
  }
  for (const bad of [[0, 768, 1280, 800], [768, 768, 0, 800], [NaN, 1, 1, 1], [1, 1, 1, undefined]]) assert.equal(L(...bad), null);
});

test('pointerToRig: -1..1 around the canvas centre in screen axes (upstream app.js:938)', () => {
  const P = CharacterAvatar.pointerToRig;
  const rect = { left: 280, top: 90, width: 720, height: 720 };
  assert.deepEqual(P(640, 450, rect), { x: 0, y: 0 });
  assert.deepEqual(P(280, 90, rect), { x: -1, y: -1 });
  assert.deepEqual(P(1000, 810, rect), { x: 1, y: 1 });
  assert.deepEqual(P(100, 450, rect), { x: -1.5, y: 0 });   // outside: the core clamps to +-1.5
  assert.equal(P(640, 450, { left: 0, top: 0, width: 0, height: 0 }), null);   // hidden canvas
  assert.equal(P(NaN, 1, rect), null);
  assert.equal(P(1, 1, null), null);
});

test('genericOpts: built-in GenericParts only (port of upstream app.js 239-244)', () => {
  const g = CharacterAvatar.genericOpts(GenericParts);
  assert.deepEqual(Object.keys(g.generic), ['eyeL', 'eyeR', 'mouth']);
  for (const k of ['eyeL', 'eyeR', 'mouth']) {
    const p = g.generic[k];
    assert.ok(p.width > 0 && p.height > 0 && p.data.length === p.width * p.height * 4, k);
  }
  assert.deepEqual(CharacterAvatar.genericOpts(null), {});
  assert.equal(CharacterAvatar.WORKER_URL, '/static/js/character-psd-worker.js');
  assert.equal(CharacterAvatar.MAX_PSD_BYTES, RigRuntime.MAX_FILE_BYTES);
  assert.equal(CharacterAvatar.MOOD_HOLD_MS, 20000);
  assert.deepEqual({ ...CharacterAvatar.GL_ATTRIBUTES }, { alpha: true, antialias: true, premultipliedAlpha: true, preserveDrawingBuffer: false });
});

// ---------------------------------------------------------------------------
// Browser mocks
// ---------------------------------------------------------------------------

function classList(initial) {
  const s = new Set(initial || []);
  return { add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c), toggle: (c, on) => (on ? s.add(c) : s.delete(c)), get size() { return s.size; } };
}
function listenerTarget() {
  const map = new Map();   // fn -> type
  return {
    listeners: map,
    addEventListener(type, fn) { map.set(fn, type); },
    removeEventListener(type, fn) { map.delete(fn); },
    fire(type, ev) { for (const [fn, t] of [...map]) if (t === type) fn(ev || {}); }
  };
}
/** WebGL1 mock (as in character_rig_core.test.js) that also tracks live objects, limits and context loss. */
function mockGl(opts) {
  const o = Object.assign({ maxTexture: 4096, maxViewport: 4096 }, opts);
  const consts = { NO_ERROR: 0, FRAMEBUFFER_COMPLETE: 36053 };
  let next = 1000, current = null;
  const live = { texture: new Set(), buffer: new Set(), framebuffer: new Set(), program: new Set() };
  const draws = [];
  const state = { lost: false, live, draws, framebufferIncomplete: !!o.framebufferIncomplete };
  const create = kind => () => { const h = { kind, n: next++ }; live[kind].add(h); return h; };
  const del = kind => h => { live[kind].delete(h); };
  let proxy;
  const impl = {
    state,
    createShader: () => ({ kind: 'shader', n: next++ }), createProgram: create('program'), createTexture: create('texture'),
    createBuffer: create('buffer'), createFramebuffer: create('framebuffer'),
    deleteProgram: del('program'), deleteTexture: del('texture'), deleteBuffer: del('buffer'), deleteFramebuffer: del('framebuffer'),
    getShaderParameter: () => true, getProgramParameter: () => true, getAttachedShaders: () => [],
    getShaderInfoLog: () => '', getProgramInfoLog: () => '', getAttribLocation: (p, n) => (n === 'aPos' ? 0 : 1),
    getUniformLocation: (p, n) => ({ uniform: n }), getError: () => 0,
    useProgram: p => { current = p; },
    isContextLost: () => state.lost,
    getParameter: p => {
      if (p === proxy.MAX_TEXTURE_SIZE) return o.maxTexture;
      if (p === proxy.MAX_VIEWPORT_DIMS) return [o.maxViewport, o.maxViewport];
      if (p === proxy.CURRENT_PROGRAM) return current;
      return null;
    },
    checkFramebufferStatus: () => (state.framebufferIncomplete ? 36054 : 36053),
    drawElements: (...a) => { draws.push(a); },
    loseContext() { state.lost = true; current = null; for (const s of Object.values(live)) s.clear(); }
  };
  proxy = new Proxy(impl, {
    get(target, prop) {
      if (prop in target) return target[prop];
      if (typeof prop === 'string' && /^[A-Z0-9_]+$/.test(prop)) {
        if (!(prop in consts)) consts[prop] = 0x8000 + Object.keys(consts).length;
        return consts[prop];
      }
      if (typeof prop === 'string') return () => {};
      return undefined;
    }
  });
  return proxy;
}

/**
 * Install the browser globals CharacterAvatar uses; returns handles and restore().
 * routes: url -> {status, body, delayMs, headers} | function returning a fetch result.
 */
function installEnv(opts) {
  const o = Object.assign({ glOpts: {}, workerDelayMs: 0, noGl: false }, opts);
  const saved = {};
  const set = (k, v) => { saved[k] = Object.getOwnPropertyDescriptor(globalThis, k); Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true }); };
  const win = listenerTarget();
  const overlay = { classList: classList(['hidden']) };
  const gl = o.noGl ? null : mockGl(o.glOpts);
  const canvasEvents = listenerTarget();
  const canvas = Object.assign(canvasEvents, {
    width: 300, height: 150, style: {}, classList: classList(['hidden']), contextAttrs: null,
    getContext(type, attrs) { this.contextAttrs = attrs; return type === 'webgl' ? gl : null; },
    getBoundingClientRect() { return this.classList.contains('hidden') ? { left: 0, top: 0, width: 0, height: 0 } : { left: 280, top: 90, width: 720, height: 720 }; }
  });
  const routes = Object.assign({}, o.routes);
  const fetchLog = [];
  const workers = [];
  const frames = new Map();
  let rafId = 0, clock = 1000;
  const overlayLog = [];
  class MockWorker {
    constructor(url) { this.url = url; this.terminated = false; this.onmessage = null; this.onerror = null; workers.push(this); }
    terminate() { this.terminated = true; }
    postMessage(data) {
      this.sent = data;
      setTimeout(() => {
        if (this.terminated) return;
        PsdWorker.handleMessage(data, { agPsd, Rigger, RigRuntime }, msg => {
          if (!this.terminated && this.onmessage) this.onmessage({ data: msg });
        });
      }, o.workerDelayMs);
    }
  }
  set('CharacterRigCore', Core);
  set('RigRenderer', RigRenderer);
  set('RigRuntime', RigRuntime);
  set('GenericParts', GenericParts);
  set('Worker', MockWorker);
  set('innerWidth', 1280);
  set('innerHeight', 800);
  set('addEventListener', win.addEventListener);
  set('removeEventListener', win.removeEventListener);
  set('requestAnimationFrame', fn => { frames.set(++rafId, fn); return rafId; });
  set('cancelAnimationFrame', id => { frames.delete(id); });
  set('document', {
    getElementById: id => (id === 'loading-overlay' ? overlay : null)
  });
  set('fetch', (url, init) => {
    fetchLog.push({ url, init });
    const r = routes[url];
    const signal = init && init.signal;
    return new Promise((resolve, reject) => {
      const abort = () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
      if (signal && signal.aborted) return abort();
      if (signal) signal.addEventListener('abort', abort, { once: true });
      const respond = () => {
        if (signal && signal.aborted) return;
        if (!r) return resolve(new Response('not found', { status: 404 }));
        if (typeof r === 'function') return resolve(r());
        resolve(new Response(r.body, { status: r.status || 200, headers: r.headers || {} }));
      };
      setTimeout(respond, (r && r.delayMs) || 0);
    });
  });
  // Record the overlay state at each change.
  const ocl = overlay.classList, add = ocl.add, remove = ocl.remove;
  ocl.add = c => { add(c); overlayLog.push(c === 'hidden' ? 'hide' : 'add ' + c); };
  ocl.remove = c => { remove(c); overlayLog.push(c === 'hidden' ? 'show' : 'remove ' + c); };
  return {
    gl, canvas, win, overlay, overlayLog, workers, fetchLog, frames, routes,
    overlayVisible: () => !overlay.classList.contains('hidden'),
    /** Run n animation frames, 1/60 s apart. */
    pump(n) {
      for (let i = 0; i < (n || 1); i++) {
        clock = Math.max(clock, performance.now()) + 1000 / 60;
        const fns = [...frames.values()];
        frames.clear();
        for (const fn of fns) fn(clock);
      }
    },
    restore() {
      for (const [k, d] of Object.entries(saved)) {
        if (d) Object.defineProperty(globalThis, k, d);
        else delete globalThis[k];
      }
    }
  };
}
function liveCounts(gl) {
  return Object.fromEntries(Object.entries(gl.state.live).map(([k, s]) => [k, s.size]));
}
async function withEnv(opts, fn) {
  const env = installEnv(opts);
  const origError = console.error, origWarn = console.warn, origLog = console.log;
  const logged = { error: [], warn: [] };
  console.error = (...a) => logged.error.push(a.map(String).join(' '));
  console.warn = (...a) => logged.warn.push(a.map(String).join(' '));
  console.log = () => {};
  try {
    await fn(env, logged);
  } finally {
    console.error = origError; console.warn = origWarn; console.log = origLog;
    env.restore();
  }
}
const psdRoute = extra => Object.assign({ body: PSD, headers: { 'Content-Length': String(PSD.byteLength) } }, extra);
const settingsFor = (modelId, extra) => JSON.stringify(Object.assign({
  format: 'anime25d-settings', version: 2, modelId, params: { mouthScale: 1.2, eyeOpenL: 0 }, layers: [], anchors: { mouth: { dy: 4 } }, preset: 'usume'
}, extra));

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

test('load: fetch, worker, GPU checks, upload, first frame; settings 404 is "none"; nothing runs while hidden', async () => {
  await withEnv({ routes: { [PSD_URL]: psdRoute() } }, async (env, logged) => {
    const ca = new CharacterAvatar(env.canvas);
    assert.deepEqual(env.canvas.contextAttrs, { ...CharacterAvatar.GL_ATTRIBUTES });
    assert.deepEqual([...env.win.listeners.values()].sort(), ['blur', 'mouseout', 'pointermove', 'resize']);
    // The instance's lost / restored handlers, plus the canvas's permanent context-loss guard.
    assert.deepEqual([...env.canvas.listeners.values()].sort(), ['webglcontextlost', 'webglcontextlost', 'webglcontextrestored']);
    const loads = [];
    ca.onLoad = r => loads.push(r);
    const p = ca.load({ id: 'abc', psdUrl: PSD_URL, settingsUrl: SETTINGS_URL, mergeNeck: false });
    assert.equal(env.overlayVisible(), true, 'overlay shown while loading');
    const res = await p;
    assert.equal(res.settings, 'none');
    assert.ok(Array.isArray(res.warnings));
    assert.deepEqual(loads, [res]);
    assert.equal(env.overlayVisible(), false);
    assert.deepEqual(env.overlayLog, ['show', 'hide']);
    // Worker: one, given the transfer-style message, terminated after its final message.
    assert.equal(env.workers.length, 1);
    assert.equal(env.workers[0].url, '/static/js/character-psd-worker.js');
    assert.equal(env.workers[0].sent.mergeNeck, false);
    assert.deepEqual(Object.keys(env.workers[0].sent.generic), ['eyeL', 'eyeR', 'mouth']);
    assert.equal(env.workers[0].terminated, true);
    assert.deepEqual(env.fetchLog.map(f => [f.url, f.init.cache]), [[PSD_URL, 'no-cache'], [SETTINGS_URL, 'no-cache']]);
    // Core, uploads, buffer size, first frame, layout.
    assert.equal(ca.isLoaded, true);
    assert.equal(ca.characterId, 'abc');
    assert.equal(ca.core.modelId, built.id);
    assert.equal(ca.core.layers.length, built.rig.layers.length);
    assert.ok(ca.core.layers.every(L => L.tex && L.vboPos && L.vboUV && L.ibo));
    assert.deepEqual([env.canvas.width, env.canvas.height], [512, 512]);
    assert.ok(env.gl.state.draws.length > 0, 'the first frame was drawn');
    const box = CharacterAvatar.computeLayout(512, 512, 1280, 800);
    assert.deepEqual(env.canvas.style, { width: box.width + 'px', height: box.height + 'px', left: box.left + 'px', top: box.top + 'px' });
    assert.equal(env.frames.size, 0, 'no render loop while hidden');
    assert.equal(ca.isVisible, false);
    assert.deepEqual(logged.error, []);
    ca.destroy();
  });
});

test('show/hide drive the loop; lip sync is held; moods map and hold 20 s; pointer follows', async () => {
  await withEnv({ routes: { [PSD_URL]: psdRoute() } }, async env => {
    const ca = new CharacterAvatar(env.canvas);
    await ca.load({ id: 'abc', psdUrl: PSD_URL });
    ca.show();
    assert.equal(env.canvas.classList.contains('hidden'), false);
    assert.equal(env.frames.size, 1);
    const t0 = ca.core.time;
    env.pump(30);
    assert.ok(ca.core.time > t0 + 400, 'the animation clock runs while shown');
    // Lip sync: one value, held (no timers), then the client's zero closes the mouth.
    ca.setLipSync(1, 'A');
    env.pump(60);
    assert.ok(ca.core.current.mouthOpen > 0.9, 'mouth open ' + ca.core.current.mouthOpen);
    ca.setLipSync(0.9, 'i');
    env.pump(30);
    assert.ok(ca.core.current.mouthForm > 0.4);
    ca.setLipSync(0);
    env.pump(30);
    assert.ok(ca.core.current.mouthOpen < 0.1);
    ca.setLipSync(NaN, 'x');   // tolerated: level 0, no vowel
    env.pump(2);
    // Moods (B7).
    assert.equal(ca.setMood('Exciting!'), 'smile');
    assert.equal(ca.core.activeMood, 'smile');
    env.pump(5);
    assert.equal(ca.setMood('a bit sceptical'), 'jito');
    assert.equal(ca.core.activeMood, 'jito');
    assert.equal(ca.setMood('curious'), 'neutral');
    assert.equal(ca.core.activeMood, null);
    assert.equal(ca.setMood('sleepy'), 'usume');
    const start = ca.core.time;
    let cleared = null;
    for (let i = 0; i < 1400 && cleared === null; i++) { env.pump(1); if (ca.core.activeMood === null) cleared = ca.core.time - start; }
    assert.ok(cleared !== null && cleared >= 20000 && cleared < 20100, 'mood held for ' + cleared + ' ms of animation time');
    // Pointer: window pointermove, converted around the canvas centre.
    env.win.fire('pointermove', { clientX: 100, clientY: 450 });
    env.pump(90);
    const leftX = ca.core.current.angleX;
    env.win.fire('pointermove', { clientX: 1180, clientY: 450 });
    env.pump(90);
    const rightX = ca.core.current.angleX;
    assert.ok(leftX < -0.2 && rightX > 0.2, 'angleX left ' + leftX + ', right ' + rightX);
    env.win.fire('mouseout', { relatedTarget: null });   // pointer left the window
    env.pump(1);
    // Resize re-lays out.
    globalThis.innerWidth = 640;
    env.win.fire('resize');
    assert.equal(env.canvas.style.width, CharacterAvatar.computeLayout(512, 512, 640, 800).width + 'px');
    // hide() stops the loop and the clock.
    ca.hide();
    assert.equal(env.canvas.classList.contains('hidden'), true);
    assert.equal(env.frames.size, 0);
    const th = ca.core.time;
    env.pump(10);
    assert.equal(ca.core.time, th);
    ca.hide();
    ca.show();
    ca.show();
    assert.equal(env.frames.size, 1, 'show() twice still runs one loop');
    ca.destroy();
  });
});

test('destroy: no listeners, no layer GL objects, no worker, no loop; idempotent; unusable afterwards', async () => {
  await withEnv({ routes: { [PSD_URL]: psdRoute() } }, async env => {
    const ca = new CharacterAvatar(env.canvas);
    const programs = liveCounts(env.gl).program;
    await ca.load({ id: 'abc', psdUrl: PSD_URL });
    ca.show();
    env.pump(3);
    assert.ok(liveCounts(env.gl).texture > ca.core.layers.length - 1);
    ca.destroy();
    ca.destroy();
    assert.equal(env.win.listeners.size, 0);
    // Only the canvas's permanent context-loss guard stays (it keeps the context restorable).
    assert.deepEqual([...env.canvas.listeners.values()], ['webglcontextlost']);
    const live = liveCounts(env.gl);
    // Only the shared renderer's own objects remain: the program and the iris mask.
    assert.equal(live.buffer, 0);
    assert.ok(live.texture <= 1 && live.framebuffer <= 1, JSON.stringify(live));
    assert.equal(live.program, programs);
    assert.equal(env.frames.size, 0);
    assert.ok(env.workers.every(w => w.terminated));
    assert.equal(env.canvas.classList.contains('hidden'), true);
    assert.deepEqual([env.canvas.width, env.canvas.height], [1, 1]);
    assert.equal(ca.isLoaded, false);
    assert.equal(ca.core, null);
    assert.equal(ca.setMood('happy'), null);
    ca.setLipSync(1, 'a');
    ca.show();
    assert.equal(env.frames.size, 0);
    assert.equal(ca.applySettings({}).reason, 'not-loaded');
    await assert.rejects(ca.load({ psdUrl: PSD_URL }), e => e.userMessage === CharacterAvatar.MESSAGES.generic);
    // A new instance on the same canvas reuses the renderer: no second program.
    const again = new CharacterAvatar(env.canvas);
    await again.load({ id: 'abc', psdUrl: PSD_URL });
    assert.equal(liveCounts(env.gl).program, programs);
    again.show();
    // Destroying an older instance after a newer one was made leaves the canvas to the newer one.
    const newer = new CharacterAvatar(env.canvas);
    again.destroy();
    assert.equal(env.canvas.classList.contains('hidden'), false);
    assert.deepEqual([env.canvas.width, env.canvas.height], [512, 512]);
    await newer.load({ id: 'abc', psdUrl: PSD_URL });
    newer.destroy();
    assert.equal(env.canvas.classList.contains('hidden'), true);
    assert.deepEqual([env.canvas.width, env.canvas.height], [1, 1]);
    assert.equal(liveCounts(env.gl).buffer, 0);
  });
});

test('B8 settings on load: applied (editor preset cleared), mismatch, invalid; live applySettings', async () => {
  const routes = { [PSD_URL]: psdRoute(), [SETTINGS_URL]: { body: settingsFor(built.id) } };
  await withEnv({ routes }, async env => {
    const ca = new CharacterAvatar(env.canvas);
    const r = await ca.load({ id: 'abc', psdUrl: PSD_URL, settingsUrl: SETTINGS_URL });
    assert.equal(r.settings, 'applied');
    assert.equal(ca.core.params.mouthScale, 1.2);
    assert.deepEqual(ca.core.anchorOffsets.mouth, { dy: 4 });
    assert.equal(ca.core.activePreset, null, 'an exported editor preset is cleared so blinking and lip sync work');
    env.routes[SETTINGS_URL] = { body: settingsFor('another-psd') };
    assert.equal((await ca.load({ id: 'abc', psdUrl: PSD_URL, settingsUrl: SETTINGS_URL })).settings, 'mismatch');
    env.routes[SETTINGS_URL] = { body: '{"format":"something else"}' };
    assert.equal((await ca.load({ id: 'abc', psdUrl: PSD_URL, settingsUrl: SETTINGS_URL })).settings, 'invalid');
    env.routes[SETTINGS_URL] = { body: 'not json' };
    assert.equal((await ca.load({ id: 'abc', psdUrl: PSD_URL, settingsUrl: SETTINGS_URL })).settings, 'invalid');
    env.routes[SETTINGS_URL] = { status: 500, body: 'boom' };
    assert.equal((await ca.load({ id: 'abc', psdUrl: PSD_URL, settingsUrl: SETTINGS_URL })).settings, 'none');
    // Live re-apply (B8 import).
    const bad = ca.applySettings(JSON.parse(settingsFor('another-psd')));
    assert.deepEqual([bad.ok, bad.reason], [false, 'model-mismatch']);
    const good = ca.applySettings(JSON.parse(settingsFor(built.id, { params: { mouthScale: 0.8 } })));
    assert.deepEqual([good.ok, good.reason], [true, null]);
    assert.equal(ca.core.params.mouthScale, 0.8);
    assert.equal(ca.core.activePreset, null);
    assert.equal(ca.applySettings('{oops').reason, 'format');
    ca.destroy();
  });
});

test('a newer load() cancels an older one: during the fetch and during the worker; destroy() too', async () => {
  const routes = { [PSD_URL]: psdRoute({ delayMs: 30 }), '/b.psd': psdRoute() };
  await withEnv({ routes, workerDelayMs: 20 }, async (env, logged) => {
    const ca = new CharacterAvatar(env.canvas);
    const errors = [];
    ca.onError = e => errors.push(e);
    // (1) During the fetch.
    const p1 = ca.load({ id: 'a', psdUrl: PSD_URL });
    const p2 = ca.load({ id: 'b', psdUrl: '/b.psd', mergeNeck: true });
    const [r1, r2] = await Promise.allSettled([p1, p2]);
    assert.equal(r1.status, 'rejected');
    assert.equal(r1.reason.name, 'AbortError');
    assert.equal(r1.reason.aborted, true);
    assert.equal(r1.reason.userMessage, '');
    assert.equal(r2.status, 'fulfilled');
    assert.equal(ca.characterId, 'b');
    assert.equal(env.workers.length, 1, 'the cancelled load never started a worker');
    assert.equal(env.workers[0].sent.mergeNeck, true);
    assert.equal(env.fetchLog[0].init.signal.aborted, true, 'the older fetch was aborted');
    assert.equal(liveCounts(env.gl).buffer, ca.core.layers.length * 3, 'only the newer load\'s layers are live');
    // (2) During the worker: the older worker is terminated; the overlay stays until the newer load ends.
    const p3 = ca.load({ id: 'c', psdUrl: '/b.psd' });
    while (env.workers.length < 2) await tick();
    const p4 = ca.load({ id: 'd', psdUrl: '/b.psd' });
    let overlayWhenOlderRejected = null;
    p3.catch(() => { overlayWhenOlderRejected = env.overlayVisible(); });
    const [r3, r4] = await Promise.allSettled([p3, p4]);
    assert.equal(r3.reason.name, 'AbortError');
    assert.equal(r4.status, 'fulfilled');
    assert.equal(overlayWhenOlderRejected, true);
    assert.equal(env.overlayVisible(), false);
    assert.equal(env.workers[1].terminated, true);
    assert.ok(env.workers.every(w => w.terminated));
    assert.equal(ca.characterId, 'd');
    // Exactly one character's layers are live (3 buffers each), not the cancelled one's too.
    assert.equal(liveCounts(env.gl).buffer, ca.core.layers.length * 3);
    // (3) destroy() while loading.
    const p5 = ca.load({ id: 'e', psdUrl: PSD_URL });
    ca.destroy();
    await assert.rejects(p5, e => e.name === 'AbortError');
    assert.equal(env.overlayVisible(), false);
    assert.equal(liveCounts(env.gl).buffer, 0);
    assert.ok(env.workers.every(w => w.terminated));
    assert.deepEqual(errors, [], 'onError is not called for cancelled loads');
    assert.deepEqual(logged.error, []);
  });
});

test('failures reject with English userMessage, call onError, leave nothing behind and keep the previous character', async () => {
  const corrupt = new Uint8Array(PSD.subarray(0, 400));   // valid header, broken body
  const routes = {
    [PSD_URL]: psdRoute(),
    '/corrupt.psd': { body: corrupt },
    '/notpsd.psd': { body: 'GIF89a this is not a PSD file at all.....' },
    '/huge.psd': () => ({ ok: true, status: 200, headers: { get: k => (k.toLowerCase() === 'content-length' ? String(200 * 1024 * 1024) : null) }, body: null, arrayBuffer: async () => new ArrayBuffer(8) }),
    '/huge-undeclared.psd': () => ({ ok: true, status: 200, headers: { get: () => null }, body: null, arrayBuffer: async () => new ArrayBuffer(CharacterAvatar.MAX_PSD_BYTES + 1) })
  };
  await withEnv({ routes }, async (env, logged) => {
    const ca = new CharacterAvatar(env.canvas);
    await ca.load({ id: 'good', psdUrl: PSD_URL });
    ca.show();
    const before = liveCounts(env.gl);
    const errors = [];
    ca.onError = e => errors.push(e.userMessage);
    const cases = [
      ['/missing.psd', CharacterAvatar.MESSAGES.notFound, 0],
      ['/huge.psd', CharacterAvatar.MESSAGES.tooBig, 0],
      ['/huge-undeclared.psd', CharacterAvatar.MESSAGES.tooBig, 0],
      ['/notpsd.psd', CharacterAvatar.MESSAGES.generic, 0],
      ['/corrupt.psd', CharacterAvatar.MESSAGES.generic, 1]
    ];
    for (const [url, message, workers] of cases) {
      const w0 = env.workers.length;
      const err = await ca.load({ id: url, psdUrl: url }).then(() => null, e => e);
      assert.ok(err, url + ' should fail');
      assert.equal(err.name, 'CharacterLoadError', url);
      assert.equal(err.userMessage, message, url);
      assert.match(err.userMessage, /^This character could not be loaded/);
      assert.equal(env.workers.length - w0, workers, url + ' workers');
      assert.ok(env.workers.every(w => w.terminated), url + ' worker terminated');
      assert.deepEqual(liveCounts(env.gl), before, url + ' leaves no GL objects');
      assert.equal(env.overlayVisible(), false, url + ' overlay hidden');
      assert.equal(ca.characterId, 'good', url + ' previous character kept');
      assert.equal(ca.isLoaded, true);
    }
    assert.deepEqual(errors, cases.map(c => c[1]));
    assert.equal(logged.error.length, cases.length, 'each original error goes to console.error');
    assert.match(logged.error.join('\n'), /PSD worker failed/);
    assert.equal(env.frames.size, 1, 'the previous character keeps animating');
    await assert.rejects(ca.load({}), e => e.userMessage === CharacterAvatar.MESSAGES.generic);
    ca.destroy();
  });
});

test('GPU limits (upstream 60-64), no WebGL, iris-mask fallback, and context loss / restore', async () => {
  // MAX_TEXTURE_SIZE below the PSD size: refused before any upload.
  await withEnv({ routes: { [PSD_URL]: psdRoute() }, glOpts: { maxTexture: 256 } }, async env => {
    const ca = new CharacterAvatar(env.canvas);
    const before = liveCounts(env.gl);
    await assert.rejects(ca.load({ psdUrl: PSD_URL }), e => e.userMessage === CharacterAvatar.MESSAGES.gpuLimit);
    assert.deepEqual(liveCounts(env.gl), before);
    assert.ok(env.workers.every(w => w.terminated));
    ca.destroy();
  });
  // No WebGL: the constructor does not throw; load() explains.
  await withEnv({ routes: { [PSD_URL]: psdRoute() }, noGl: true }, async env => {
    const ca = new CharacterAvatar(env.canvas);
    await assert.rejects(ca.load({ psdUrl: PSD_URL }), e => e.userMessage === CharacterAvatar.MESSAGES.webgl);
    assert.equal(env.workers.length, 0);
    ca.destroy();
    assert.equal(env.win.listeners.size, 0);
    assert.doesNotThrow(() => new CharacterAvatar(null).destroy());
  });
  // The iris mask cannot be allocated: draw without masks from then on.
  await withEnv({ routes: { [PSD_URL]: psdRoute() }, glOpts: { framebufferIncomplete: true } }, async (env, logged) => {
    const ca = new CharacterAvatar(env.canvas);
    await ca.load({ psdUrl: PSD_URL });
    assert.equal(ca._maskFailed, true);
    assert.match(logged.warn.join('\n'), /iris mask failed/);
    ca.show();
    env.pump(5);
    assert.deepEqual(logged.error, []);
    ca.destroy();
  });
  // Context loss and restore (upstream 1312-1319): pause drawing, then renderer.init() and re-upload.
  await withEnv({ routes: { [PSD_URL]: psdRoute() } }, async env => {
    const ca = new CharacterAvatar(env.canvas);
    await ca.load({ psdUrl: PSD_URL });
    ca.show();
    env.pump(2);
    let prevented = false;
    env.gl.loseContext();
    env.canvas.fire('webglcontextlost', { preventDefault: () => { prevented = true; } });
    assert.equal(prevented, true);
    const t = ca.core.time, d = env.gl.state.draws.length;
    env.pump(5);
    assert.equal(ca.core.time, t, 'no frames while the context is lost');
    assert.equal(env.gl.state.draws.length, d);
    env.gl.state.lost = false;
    env.canvas.fire('webglcontextrestored');
    assert.equal(liveCounts(env.gl).program, 1, 'renderer.init() built the program again');
    assert.equal(liveCounts(env.gl).buffer, ca.core.layers.length * 3, 'every layer uploaded again');
    env.pump(3);
    assert.ok(ca.core.time > t && env.gl.state.draws.length > d, 'drawing resumed');
    ca.destroy();
  });
});

test('context loss while no character is shown stays restorable; load() waits for the restore', async () => {
  await withEnv({ routes: { [PSD_URL]: psdRoute() } }, async (env, logged) => {
    const first = new CharacterAvatar(env.canvas);
    await first.load({ id: 'abc', psdUrl: PSD_URL });
    first.show();
    first.destroy();                        // Live2D is shown again: no instance listens
    const programs = liveCounts(env.gl).program;
    let prevented = false;
    env.gl.loseContext();
    env.canvas.fire('webglcontextlost', { preventDefault: () => { prevented = true; } });
    assert.equal(prevented, true, 'the permanent guard keeps the context restorable');
    assert.equal(liveCounts(env.gl).program, 0);

    // A load that starts while the context is still lost waits for the restore.
    const ca = new CharacterAvatar(env.canvas);
    const loading = ca.load({ id: 'abc', psdUrl: PSD_URL });
    await tick();
    assert.equal(env.fetchLog.filter(f => f.url === PSD_URL).length, 1, 'only the first load fetched so far');
    env.gl.state.lost = false;
    env.canvas.fire('webglcontextrestored');
    const result = await loading;
    assert.ok(Array.isArray(result.warnings));
    assert.equal(liveCounts(env.gl).program, programs, 'the program was built again after the restore');
    ca.show();
    const d = env.gl.state.draws.length;
    env.pump(2);
    assert.ok(env.gl.state.draws.length > d, 'drawing works on the restored context');
    assert.match(logged.warn.join('\n'), /waiting up to/);
    ca.destroy();
  });
  // Not restored in time: the load fails with the contextLost message and leaves nothing behind.
  await withEnv({ routes: { [PSD_URL]: psdRoute() } }, async env => {
    env.gl.loseContext();
    const ca = new CharacterAvatar(env.canvas);
    ca._contextWaitMs = 20;
    await assert.rejects(ca.load({ psdUrl: PSD_URL }), e => e.userMessage === CharacterAvatar.MESSAGES.contextLost);
    assert.equal(env.fetchLog.length, 0);
    assert.equal(env.overlayVisible(), false);
    // destroy() during the wait cancels it (AbortError, not a failure).
    const other = new CharacterAvatar(env.canvas);
    other._contextWaitMs = 5000;
    let errors = 0;
    other.onError = () => { errors++; };
    const pending = other.load({ psdUrl: PSD_URL });
    await tick();
    other.destroy();
    await assert.rejects(pending, e => e.name === 'AbortError');
    assert.equal(errors, 0);
    ca.destroy();
  });
});

test('the character on screen reports a context that is not restored, or cannot be redrawn, through onError', async () => {
  await withEnv({ routes: { [PSD_URL]: psdRoute() } }, async env => {
    const ca = new CharacterAvatar(env.canvas);
    await ca.load({ id: 'abc', psdUrl: PSD_URL });
    ca.show();
    const errors = [];
    ca.onError = err => errors.push(err);
    ca._restoreTimeoutMs = 30;
    env.gl.loseContext();
    env.canvas.fire('webglcontextlost', { preventDefault() {} });
    await new Promise(r => setTimeout(r, 60));
    assert.equal(errors.length, 1, 'not restored within the timeout');
    assert.equal(errors[0].userMessage, CharacterAvatar.MESSAGES.redraw);
    // A restore in time cancels the timer; a failed re-upload is reported once.
    env.gl.state.lost = false;
    env.canvas.fire('webglcontextrestored');
    assert.equal(errors.length, 1);
    env.gl.loseContext();
    env.canvas.fire('webglcontextlost', { preventDefault() {} });
    env.gl.state.lost = false;
    const createTexture = env.gl.createTexture;
    env.gl.createTexture = () => { throw new Error('out of memory'); };
    env.canvas.fire('webglcontextrestored');
    env.gl.createTexture = createTexture;
    await new Promise(r => setTimeout(r, 60));
    assert.equal(errors.length, 2, 'the failed restore is reported, and the timer was cleared');
    assert.equal(errors[1].userMessage, CharacterAvatar.MESSAGES.redraw);
    // After destroy() a pending timer does nothing.
    env.gl.loseContext();
    env.canvas.fire('webglcontextlost', { preventDefault() {} });
    ca.destroy();
    await new Promise(r => setTimeout(r, 60));
    assert.equal(errors.length, 2);
  });
});

test('a failed re-upload after a restore never deletes GL objects of the lost context', async () => {
  await withEnv({ routes: { [PSD_URL]: psdRoute() } }, async env => {
    const ca = new CharacterAvatar(env.canvas);
    await ca.load({ id: 'abc', psdUrl: PSD_URL });
    ca.show();
    ca.onError = () => {};
    env.gl.loseContext();
    env.canvas.fire('webglcontextlost', { preventDefault() {} });
    env.gl.state.lost = false;
    const firstNew = env.gl.createBuffer().n;   // every handle from here on belongs to the restored context
    let uploads = 0;
    const createTexture = env.gl.createTexture;
    env.gl.createTexture = () => { if (++uploads > 3) throw new Error('out of memory'); return createTexture(); };
    env.canvas.fire('webglcontextrestored');
    env.gl.createTexture = createTexture;
    const deleted = [];
    for (const name of ['deleteTexture', 'deleteBuffer']) {
      const orig = env.gl[name];
      env.gl[name] = h => { if (h) deleted.push(h.n); return orig(h); };
    }
    ca.destroy();
    assert.ok(deleted.length > 0, 'the layers uploaded before the failure were freed');
    assert.ok(deleted.every(n => n > firstNew), 'no handle of the lost context was deleted: ' + deleted.filter(n => n <= firstNew).length);
  });
});
