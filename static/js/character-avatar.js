/*!
 * Grok Voice AI Companion — character-avatar.js
 *
 * CharacterAvatar: plays a custom 2D character (Path B, work package B5, plus
 * the avatar side of B7 moods and B8 tuning import) on its own WebGL1 canvas,
 * beside the Live2D avatar.
 *
 * Built on Anime2.5DRig (https://github.com/852wa/Anime2.5DRig, commit
 * 7ddbd9943ea3152561b3dc8348fd752c850f3e95, MIT License, Copyright (c) 2026
 * hakoniwa; see static/vendor/anime25drig/NOTICE.md). The WebGL setup, the
 * size checks, the render loop, the iris-mask fallback and the context-loss
 * handling follow upstream lib/app.js (lines named below). The animation
 * itself is in character-rig-core.js; the PSD is parsed in
 * character-psd-worker.js.
 *
 * LOADING (classic scripts, in this order): static/vendor/anime25drig/rigger.js,
 * runtime.js, genericparts.js, renderer.js, static/js/character-rig-core.js,
 * then this file. The worker loads ag-psd itself. Defines window.CharacterAvatar.
 * In Node, require() returns the same class (for tests of the pure helpers).
 *
 * ---------------------------------------------------------------------------
 * PUBLIC API
 *
 *   new CharacterAvatar(canvas)
 *     canvas: the #character-canvas element (or its id). Creates the WebGL1
 *     context as upstream app.js:36 does and a RigRenderer for it. It never
 *     throws: if WebGL is unavailable, load() rejects with an English message.
 *     One live instance per canvas: destroy() the old one before making another.
 *     The RigRenderer (shader program and iris-mask texture) is shared by every
 *     instance on the same canvas, because RigRenderer cannot delete them.
 *
 *   async load({id, psdUrl, settingsUrl, mergeNeck}) -> {settings, warnings}
 *     Shows #loading-overlay, fetches psdUrl (refused over 128 MB), parses it in
 *     the worker, checks the GPU limits, uploads every layer, sizes the drawing
 *     buffer to the PSD, applies settingsUrl if it exists, draws the first frame
 *     and resolves. The previous character (if any) keeps playing until then.
 *       settings  'none'      no settingsUrl, 404, or the file could not be fetched
 *                 'applied'   rig-settings.json was applied
 *                 'mismatch'  it was made for a different PSD (B8 toast)
 *                 'invalid'   it is not a valid Anime2.5DRig settings file
 *       warnings  English text of the rig builder's warnings (may be empty)
 *     load() does not change visibility: call show() to see the character.
 *     Failure: rejects with an Error whose .userMessage is English (it starts
 *     with "This character could not be loaded"); the original error goes to
 *     console.error, onError(err) is called, and nothing from this load is left
 *     behind (no worker, no GL objects). The previous character keeps playing.
 *     Superseded: a newer load() or destroy() cancels a load still in flight; the
 *     older promise rejects with an Error whose name is 'AbortError' (.aborted
 *     true, .userMessage ''). Ignore it: it is not a failure, onError is not called.
 *
 *   applySettings(obj) -> {ok, reason, ...}
 *     Live re-apply of an imported settings object or JSON text (B8). Returns
 *     the core's result: reason null on success, 'model-mismatch' for another
 *     PSD, 'format' or 'invalid' for a bad file, 'not-loaded' before load().
 *
 *   setLipSync(value, vowel)   same contract as Live2DAvatar.setLipSync: value
 *                              0..1, vowel 'a'|'i'|'u'|'e'|'o'|null. The level is
 *                              held until the next call (the client's zeros
 *                              close the mouth).
 *   setMood(mood)              free-text mood from the server (B7). Returns the
 *                              expression used ('smile', 'surprise', 'usume',
 *                              'jito' or 'neutral'), or null when nothing is loaded.
 *                              Held 20 s of animation time, then neutral.
 *   show(); hide()             show: remove class "hidden", lay out, run the loop.
 *                              hide: add class "hidden", stop the loop.
 *   destroy()                  cancel any load, stop the loop, dispose every
 *                              layer's GL objects, remove every listener of the
 *                              instance (not the canvas's context-loss guard), hide
 *                              the canvas and shrink its drawing buffer to 1x1
 *                              (the last two only if no newer instance was made
 *                              for the canvas). Safe to call twice; the
 *                              instance is then unusable.
 *   onLoad(result); onError(err)   optional callbacks, like Live2DAvatar.
 *                              onError is also called (err.userMessage =
 *                              MESSAGES.redraw) when the character on screen cannot
 *                              be drawn again after a WebGL context loss: the
 *                              re-upload failed, or the context was not restored
 *                              within RESTORE_TIMEOUT_MS. The caller should show
 *                              the message and switch to another avatar.
 *
 *   WebGL context loss: every canvas gets one webglcontextlost listener that
 *   calls preventDefault() and is never removed (destroy() keeps it), so the
 *   browser can restore the context even while no instance exists. load() on a
 *   lost context waits up to CONTEXT_WAIT_MS for the restore before failing
 *   with MESSAGES.contextLost.
 *   isLoaded, isVisible, characterId, core (read-only; core is the
 *   CharacterRigCore instance, for diagnostics and tuning by eye).
 *
 * Static helpers (pure, tested in tests/js/character_avatar.test.js):
 *   CharacterAvatar.moodToPreset(text), computeLayout(psdW, psdH, winW, winH),
 *   pointerToRig(clientX, clientY, rect), genericOpts(GenericParts)
 *   and the constants WORKER_URL, MAX_PSD_BYTES, MOOD_HOLD_MS, RESTORE_TIMEOUT_MS,
 *   CONTEXT_WAIT_MS, GL_ATTRIBUTES, LAYOUT, MESSAGES.
 * ---------------------------------------------------------------------------
 */
(function (root, factory) {
  const CharacterAvatar = factory(root);
  if (typeof module !== 'undefined' && module.exports) module.exports = CharacterAvatar;
  else root.CharacterAvatar = CharacterAvatar;
})(typeof globalThis !== 'undefined' ? globalThis : (typeof self !== 'undefined' ? self : this), function (root) {
'use strict';

const WORKER_URL = '/static/js/character-psd-worker.js';
/** RigRuntime.MAX_FILE_BYTES; also the character store's limit. */
const MAX_PSD_BYTES = 128 * 1024 * 1024;
/** Plan B7: a mood is held for 20 seconds, then the face returns to neutral. */
const MOOD_HOLD_MS = 20000;
/** Upstream app.js:36. alpha + premultipliedAlpha: the dynamic background shows through. */
const GL_ATTRIBUTES = Object.freeze({alpha: true, antialias: true, premultipliedAlpha: true, preserveDrawingBuffer: false});
/** Live2DAvatar.positionModel (live2d-avatar.js:225-237). */
const LAYOUT = Object.freeze({maxWidth: 0.8, maxHeight: 0.9, offsetY: 50});
/** A lost context not restored within this time is reported through onError (MESSAGES.redraw). */
const RESTORE_TIMEOUT_MS = 10000;
/** load() on a lost context waits this long for the browser to restore it. */
const CONTEXT_WAIT_MS = 5000;

const MESSAGES = Object.freeze({
  generic: 'This character could not be loaded.',
  webgl: 'This character could not be loaded: WebGL is not available in this browser.',
  notFound: 'This character could not be loaded: its layered image was not found.',
  tooBig: 'This character could not be loaded: its layered image is larger than 128 MB.',
  gpuLimit: 'This character could not be loaded: it is too large for this graphics card.',
  contextLost: 'This character could not be loaded: the graphics context was lost. Try again.',
  redraw: 'This character could not be redrawn after a graphics reset. Choose it again from the avatar menu.'
});

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);

// ---------------------------------------------------------------------------
// Pure helpers
// ---------------------------------------------------------------------------

/**
 * Plan B7 mapping from the topic analyser's free-text mood to an upstream
 * expression preset. Each pattern matches one lower-case word, so variants of
 * the listed moods work ("exciting", "excitement", "sceptical", "surprising").
 */
const MOOD_WORDS = [
  [/^happ(?:y|ier|iest|ily|iness)$/, 'smile'],
  [/^excit(?:e|ed|es|ing|ingly|ement|ements)$/, 'smile'],
  [/^playful(?:ly|ness)?$/, 'smile'],
  [/^romanc(?:e|es)$|^romantic(?:ally|ism)?$/, 'smile'],
  [/^surpris(?:e|ed|es|ing|ingly)$/, 'surprise'],
  [/^shock(?:ed|ing|ingly|s)?$/, 'surprise'],
  [/^calm(?:ed|er|est|ing|ly|ness)?$/, 'usume'],
  [/^relax(?:ed|es|ing|ation)?$/, 'usume'],
  [/^sleep(?:y|ier|iest|ily|iness)$/, 'usume'],
  [/^sad(?:der|dest|ly|ness)?$/, 'usume'],
  [/^annoy(?:ed|ing|ingly|ance|s)?$/, 'jito'],
  [/^s[ck]eptic(?:al|ally|ism|s)?$/, 'jito']
];
/** A mood word right after one of these is skipped ("not happy"). */
const NEGATIONS = new Set(['not', 'no', 'never', 'hardly', 'less', 'without']);

/**
 * Free-text mood -> 'smile' | 'surprise' | 'usume' | 'jito' | 'neutral'.
 * happy, excited, playful, romantic -> smile; surprised, shocked -> surprise;
 * calm, relaxed, sleepy, sad -> usume; annoyed, sceptical -> jito; anything
 * else -> neutral. The first mood word in the text decides.
 */
function moodToPreset(mood) {
  if (typeof mood !== 'string') return 'neutral';
  let text = mood.toLowerCase();
  if (typeof text.normalize === 'function') text = text.normalize('NFKD').replace(/[̀-ͯ]/g, '');
  const words = text.match(/[a-z]+/g) || [];
  for (let i = 0; i < words.length; i++) {
    if (i > 0 && NEGATIONS.has(words[i - 1])) continue;
    for (const [re, preset] of MOOD_WORDS) if (re.test(words[i])) return preset;
  }
  return 'neutral';
}

/**
 * CSS box for the canvas, matching Live2DAvatar.positionModel: the PSD scaled
 * to at most 80 % of the window width and 90 % of its height, centred
 * horizontally, its centre 50 px below the window centre. Returns
 * {scale, width, height, left, top} in CSS px, or null for bad input.
 */
function computeLayout(psdW, psdH, winW, winH) {
  if (!(psdW > 0) || !(psdH > 0) || !(winW > 0) || !(winH > 0)) return null;
  const scale = Math.min((winW * LAYOUT.maxWidth) / psdW, (winH * LAYOUT.maxHeight) / psdH);
  const width = psdW * scale, height = psdH * scale;
  return {scale, width, height, left: winW / 2 - width / 2, top: winH / 2 + LAYOUT.offsetY - height / 2};
}

/**
 * Pointer position -> the rig's -1..1 around the canvas centre, in screen axes
 * (x +1 = right edge, y +1 = bottom edge), as upstream app.js:938 computes it.
 * The core clamps to +-1.5. Returns null when there is no usable position.
 */
function pointerToRig(clientX, clientY, rect) {
  if (!rect || !(rect.width > 0) || !(rect.height > 0) || !Number.isFinite(clientX) || !Number.isFinite(clientY)) return null;
  return {x: ((clientX - rect.left) / rect.width) * 2 - 1, y: ((clientY - rect.top) / rect.height) * 2 - 1};
}

/**
 * Port of upstream app.js genericOpts() (239-244) with the built-in
 * GenericParts data only (upstream's optional eye_close.psd / mouth_close.psd
 * downloads are not used). Returns {generic: {eyeL, eyeR, mouth}} or {}.
 */
function genericOpts(GenericParts) {
  const GP = GenericParts === undefined ? root.GenericParts : GenericParts;
  const base = GP ? {eyeL: GP.get('eyeL'), eyeR: GP.get('eyeR'), mouth: GP.get('mouth')} : {};
  const g = Object.assign({}, base);
  return (g.eyeL || g.mouth) ? {generic: g} : {};
}

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

function loadError(userMessage, cause) {
  const err = new Error(cause && cause.message ? String(cause.message) : userMessage);
  err.name = 'CharacterLoadError';
  err.userMessage = userMessage;
  if (cause) err.cause = cause;
  return err;
}
function abortError() {
  const err = new Error('The character load was cancelled by a newer load() or destroy().');
  err.name = 'AbortError';
  err.aborted = true;
  err.userMessage = '';
  return err;
}
function isAbort(err) {
  return !!err && (err.name === 'AbortError' || err.aborted === true);
}
/** Tagged error: the English userMessage is chosen in toLoadError(). */
function tagged(kind, message) {
  const err = new Error(message);
  err.kind = kind;
  return err;
}
function toLoadError(err) {
  if (err && err.name === 'CharacterLoadError' && err.userMessage) return err;
  const kind = err && err.kind;
  const msg = kind === 'notFound' ? MESSAGES.notFound
    : kind === 'tooBig' ? MESSAGES.tooBig
    : kind === 'gpuLimit' ? MESSAGES.gpuLimit
    : kind === 'contextLost' ? MESSAGES.contextLost
    : kind === 'webgl' ? MESSAGES.webgl
    : MESSAGES.generic;
  return loadError(msg, err);
}

// ---------------------------------------------------------------------------
// Network
// ---------------------------------------------------------------------------

/** GET url as an ArrayBuffer, refusing more than `limit` bytes (declared or actual). */
async function fetchLimited(url, signal, limit) {
  const res = await root.fetch(url, {signal, cache: 'no-cache', credentials: 'same-origin'});
  if (!res.ok) {
    const err = tagged(res.status === 404 ? 'notFound' : 'http', 'HTTP ' + res.status + ' for ' + url);
    err.status = res.status;
    throw err;
  }
  const declared = Number(res.headers && res.headers.get ? res.headers.get('Content-Length') : NaN);
  const tooBig = size => tagged('tooBig', 'The PSD is ' + size + ' bytes; the limit is ' + limit + ' bytes.');
  if (Number.isFinite(declared) && declared > limit) {
    try { if (res.body && res.body.cancel) await res.body.cancel(); } catch (e) { /* ignore */ }
    throw tooBig(declared);
  }
  if (!res.body || typeof res.body.getReader !== 'function') {
    const buf = await res.arrayBuffer();
    if (buf.byteLength > limit) throw tooBig(buf.byteLength);
    return buf;
  }
  const reader = res.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const {done, value} = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      try { await reader.cancel(); } catch (e) { /* ignore */ }
      throw tooBig(total + '+');
    }
    chunks.push(value);
  }
  const out = new Uint8Array(total);
  let at = 0;
  for (const c of chunks) { out.set(c, at); at += c.byteLength; }
  return out.buffer;
}

// ---------------------------------------------------------------------------
// One RigRenderer per WebGL context
// ---------------------------------------------------------------------------

// RigRenderer has no way to delete its shader program or its iris-mask
// texture, so every CharacterAvatar on the same canvas shares one renderer
// instead of leaking a set per character switch.
const renderers = new WeakMap();
// The newest CharacterAvatar made for each canvas. destroy() hides and shrinks
// the canvas only if it is still the owner, so destroying an old instance
// after a new one was made cannot blank the new one.
const owners = new WeakMap();
// Canvases with the permanent webglcontextlost guard. Only a context whose
// webglcontextlost default was prevented can be restored, and the canvas keeps
// its context for the life of the page, so the guard must outlive every
// instance: otherwise a loss while no character is shown (Live2D on screen)
// leaves a context that never comes back and every later load fails.
const guarded = new WeakSet();
function guardContext(canvas) {
  if (guarded.has(canvas) || typeof canvas.addEventListener !== 'function') return;
  guarded.add(canvas);
  canvas.addEventListener('webglcontextlost', ev => {
    if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
  });
}
function rendererFor(gl) {
  let r = renderers.get(gl);
  if (r) {
    // The context was lost and restored while no avatar was listening: the
    // program is gone (CURRENT_PROGRAM resets to null), so build it again.
    if (!gl.isContextLost() && !gl.getParameter(gl.CURRENT_PROGRAM)) r.init();
    return r;
  }
  if (!root.RigRenderer) throw tagged('setup', 'RigRenderer is missing: load static/vendor/anime25drig/renderer.js before character-avatar.js');
  r = root.RigRenderer.create(gl);
  renderers.set(gl, r);
  return r;
}

// ---------------------------------------------------------------------------
// CharacterAvatar
// ---------------------------------------------------------------------------

class CharacterAvatar {
  constructor(canvas) {
    const doc = root.document;
    this.canvas = typeof canvas === 'string' ? (doc ? doc.getElementById(canvas) : null) : (canvas || null);
    this.gl = null;
    this.renderer = null;
    this.onLoad = null;
    this.onError = null;

    this._core = null;
    this._characterId = null;
    this._ticket = 0;
    this._pending = null;          // the load in flight: {ticket, controller, worker, rejectWorker, core, generation of its upload}
    this._raf = 0;
    this._lastNow = 0;
    this._simTime = 0;             // animation clock (ms): advances only while frames are drawn
    this._visible = !!(this.canvas && this.canvas.classList && !this.canvas.classList.contains('hidden'));
    this._destroyed = false;
    this._contextLost = false;
    this._generation = 0;          // counts context restores
    this._maskFailed = false;
    this._drawErrorLogged = false;
    this._overlayShown = false;
    this._pointerClient = null;    // {x, y} client coordinates, or null
    this._listeners = [];
    this._initError = null;
    this._restoreTimer = 0;
    this._restoreTimeoutMs = RESTORE_TIMEOUT_MS;   // instance copies so tests can shorten them
    this._contextWaitMs = CONTEXT_WAIT_MS;
    this._tick = this._tick.bind(this);

    if (!this.canvas || typeof this.canvas.getContext !== 'function') {
      this._initError = loadError(MESSAGES.generic, new Error('CharacterAvatar needs a <canvas> element'));
      return;
    }
    owners.set(this.canvas, this);
    guardContext(this.canvas);   // never removed: see `guarded`
    try {
      this.gl = this.canvas.getContext('webgl', GL_ATTRIBUTES);
    } catch (err) {
      this.gl = null;
    }
    if (!this.gl) {
      this._initError = loadError(MESSAGES.webgl, new Error('WebGL1 is not available for this canvas'));
      return;
    }
    if (!this.gl.isContextLost()) {
      try {
        this.renderer = rendererFor(this.gl);
      } catch (err) {
        this._initError = loadError(MESSAGES.webgl, err);
      }
    }

    // Upstream app.js:1312-1319: keep the context restorable, then rebuild.
    this._listen(this.canvas, 'webglcontextlost', ev => this._onContextLost(ev));
    this._listen(this.canvas, 'webglcontextrestored', () => this._onContextRestored());
    // Layout follows the window, like Live2DAvatar.handleResize.
    this._listen(root, 'resize', () => this._applyLayout());
    // Pointer on the window (plan B5), converted per frame around the canvas centre.
    this._listen(root, 'pointermove', ev => { this._pointerClient = {x: ev.clientX, y: ev.clientY}; }, {passive: true});
    this._listen(root, 'mouseout', ev => { if (!ev.relatedTarget) this._pointerClient = null; });
    this._listen(root, 'blur', () => { this._pointerClient = null; });
  }

  // ----- public state -----

  get isLoaded() { return !this._destroyed && !!this._core; }
  get isVisible() { return !this._destroyed && this._visible; }
  get characterId() { return this._core ? this._characterId : null; }
  /** The CharacterRigCore instance (diagnostics and tuning by eye); null before load. */
  get core() { return this._destroyed ? null : this._core; }

  // ----- loading -----

  async load(options) {
    const o = options && typeof options === 'object' ? options : {};
    if (this._destroyed) throw loadError(MESSAGES.generic, new Error('This CharacterAvatar was destroyed'));
    this._cancelPending();
    const pending = {
      ticket: ++this._ticket,
      controller: typeof root.AbortController === 'function' ? new root.AbortController() : null,
      worker: null, rejectWorker: null, core: null, generation: -1
    };
    this._pending = pending;
    const signal = pending.controller ? pending.controller.signal : undefined;
    this._showOverlay(true);
    try {
      if (this._initError) throw this._initError;
      if (typeof o.psdUrl !== 'string' || !o.psdUrl) throw new Error('load() needs a psdUrl');
      const Core = root.CharacterRigCore, RT = root.RigRuntime;
      if (!Core || !RT) throw new Error('CharacterRigCore or RigRuntime is missing: check the <script> order in index.html');
      if (typeof root.Worker !== 'function') throw new Error('Web Workers are not available');
      // A context lost meanwhile (for example a GPU reset while Live2D was shown)
      // is normally restored by the browser within a moment: wait for it.
      if (this.gl.isContextLost()) {
        await this._waitForContext(signal);
        this._checkCurrent(pending);
      }
      if (!this.renderer) this.renderer = rendererFor(this.gl);

      // 1. The PSD bytes (upstream: RigRuntime.MAX_FILE_BYTES, validateHeader).
      const buffer = await fetchLimited(o.psdUrl, signal, MAX_PSD_BYTES);
      this._checkCurrent(pending);
      RT.validateHeader(buffer);

      // 2. Parse and rig it in the worker (the buffer is transferred).
      const parsed = await this._parse(pending, buffer, o.mergeNeck === true);
      this._checkCurrent(pending);
      const warnings = this._warnings(parsed.rig);

      // 3. GPU limits (upstream app.js:60-64), the core, the uploads.
      this._checkGpuLimits(parsed.rig);
      const core = Core.create(parsed.rig, {modelId: typeof parsed.id === 'string' ? parsed.id : ''});
      pending.core = core;
      this._upload(core);
      pending.generation = this._generation;

      // 4. Saved tuning (B8), if any.
      let settings = 'none';
      if (typeof o.settingsUrl === 'string' && o.settingsUrl) settings = await this._loadSettings(core, o.settingsUrl, signal);
      this._checkCurrent(pending);
      if (this.gl.isContextLost()) throw tagged('contextLost', 'The WebGL context was lost during loading');
      if (pending.generation !== this._generation) {   // restored meanwhile: old handles are void
        this._forgetHandles(core);
        this._upload(core);
      }

      // 5. Swap in the new character and draw its first frame.
      this._commit(core);
      pending.core = null;
      this._characterId = o.id === undefined ? null : o.id;
      this._pending = null;
      this._showOverlay(false);
      const result = {settings, warnings};
      console.log('[CharacterAvatar] Loaded character', this._characterId, '(' + core.canvas.w + 'x' + core.canvas.h + ', ' + core.layers.length + ' layers, settings ' + settings + ')');
      this._startLoop();
      if (typeof this.onLoad === 'function') {
        try { this.onLoad(result); } catch (err) { console.error('[CharacterAvatar] onLoad callback failed:', err); }
      }
      return result;
    } catch (err) {
      if (pending.core) { this._disposeCore(pending.core); pending.core = null; }
      this._endWorker(pending);
      const current = this._pending === pending;
      if (current) { this._pending = null; this._showOverlay(false); }
      // Cancelled by a newer load() or destroy(): not a failure. (An abort we did
      // not ask for, while this load is still current, counts as a failure.)
      if (!current || this._destroyed) throw abortError();
      const e = toLoadError(err);
      console.error('[CharacterAvatar] Could not load character ' + (o.id || '') + ':', err);
      if (typeof this.onError === 'function') {
        try { this.onError(e); } catch (cbErr) { console.error('[CharacterAvatar] onError callback failed:', cbErr); }
      }
      throw e;
    }
  }

  /** Run the PSD worker (protocol in character-psd-worker.js) and resolve with its final message. */
  _parse(pending, buffer, mergeNeck) {
    return new Promise((resolve, reject) => {
      let worker;
      try {
        worker = new root.Worker(WORKER_URL);
      } catch (err) {
        reject(err);
        return;
      }
      pending.worker = worker;
      const finish = () => {
        worker.onmessage = null;
        worker.onerror = null;
        worker.onmessageerror = null;
        worker.terminate();
        if (pending.worker === worker) { pending.worker = null; pending.rejectWorker = null; }
      };
      pending.rejectWorker = err => { finish(); reject(err); };
      worker.onmessage = ev => {
        const d = ev && ev.data;
        if (!d || typeof d !== 'object' || !('ok' in d)) return;   // progress messages
        finish();
        if (d.ok === true && d.rig) resolve(d);
        else reject(new Error('The PSD worker failed at stage "' + (d.stage || '?') + '": ' + (d.error || 'unknown error')));
      };
      worker.onerror = ev => {
        if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
        finish();
        reject(new Error('The PSD worker stopped: ' + ((ev && ev.message) || 'unknown error (possibly out of memory)')));
      };
      worker.onmessageerror = () => {
        finish();
        reject(new Error('The PSD worker sent a message that could not be read'));
      };
      try {
        worker.postMessage({buffer, mergeNeck: mergeNeck === true, generic: genericOpts().generic || null}, [buffer]);
      } catch (err) {
        finish();
        reject(err);
      }
    });
  }

  _warnings(rig) {
    const Core = root.CharacterRigCore;
    const list = Array.isArray(rig && rig.warnings) ? rig.warnings : [];
    const out = list.map(w => (Core && Core.translateWarning ? Core.translateWarning(String(w)) : String(w)));
    if (out.length) console.warn('[CharacterAvatar] Rig warnings:', out);
    return out;
  }

  _checkGpuLimits(rig) {
    const gl = this.gl;
    if (gl.isContextLost()) throw tagged('contextLost', 'The WebGL context is lost');
    const maxTexture = gl.getParameter(gl.MAX_TEXTURE_SIZE), maxViewport = gl.getParameter(gl.MAX_VIEWPORT_DIMS);
    const w = rig.canvas.w, h = rig.canvas.h;
    if (w > maxViewport[0] || h > maxViewport[1] || w > maxTexture || h > maxTexture) {
      throw tagged('gpuLimit', 'The PSD is ' + w + 'x' + h + ' px; this device draws at most ' + Math.min(maxViewport[0], maxTexture) + ' px per side.');
    }
    for (const p of rig.layers) {
      if (p.w > maxTexture || p.h > maxTexture) {
        throw tagged('gpuLimit', 'Layer "' + p.name + '" is ' + p.w + 'x' + p.h + ' px; the texture limit is ' + maxTexture + ' px.');
      }
    }
  }

  /** renderer.upload for every layer (upstream prepareLayers). On failure the caller disposes them all. */
  _upload(core) {
    // renderer.upload reports out-of-memory through gl.getError(): clear older
    // flags first so an earlier, unrelated error is not taken for one.
    for (let i = 0; i < 8 && this.gl.getError() !== this.gl.NO_ERROR; i++) { /* drain */ }
    for (const L of core.layers) {
      const m = core.mesh(L);
      const img = m.img;
      if (!img || !img.data) throw new Error('Layer "' + L.name + '" has no image');
      const data = img.data instanceof Uint8ClampedArray ? img.data
        : new Uint8ClampedArray(img.data.buffer, img.data.byteOffset, img.data.byteLength);
      const image = typeof root.ImageData === 'function' ? new root.ImageData(data, img.width, img.height)
        : {width: img.width, height: img.height, data};
      this.renderer.upload(L, {positions: m.positions, uvs: m.uvs, indices: m.indices, image});
    }
  }

  /**
   * After a context restore the layers' GL handles belong to the lost context:
   * drop them before uploading again, so a failed re-upload does not later
   * delete stale objects (which leaves INVALID_OPERATION in gl.getError()).
   */
  _forgetHandles(core) {
    for (const L of core.layers) L.tex = L.vboPos = L.vboUV = L.ibo = null;
  }

  async _loadSettings(core, url, signal) {
    let res, text;
    try {
      res = await root.fetch(url, {signal, cache: 'no-cache', credentials: 'same-origin'});
      if (res.status === 404) return 'none';
      if (!res.ok) {
        console.warn('[CharacterAvatar] Tuning settings: HTTP ' + res.status + '; loading without them.');
        return 'none';
      }
      text = await res.text();
    } catch (err) {
      if (isAbort(err)) throw err;
      console.warn('[CharacterAvatar] Tuning settings could not be fetched; loading without them.', err);
      return 'none';
    }
    const r = this._applySettingsTo(core, text);
    if (r.ok) return 'applied';
    console.warn('[CharacterAvatar] Tuning settings not applied (' + r.reason + '):', r.message);
    return r.reason === 'model-mismatch' ? 'mismatch' : 'invalid';
  }

  _applySettingsTo(core, value) {
    const r = core.applySettings(value);
    if (r && r.ok) {
      // An exported editor preset would suspend blinking and can hold the mouth
      // open; the companion keeps the tuned values and leaves expressions to setMood().
      if (core.activePreset) core.setPreset(null);
      if (r.missingLayers || r.unknownLayers) {
        console.warn('[CharacterAvatar] Tuning settings: ' + r.missingLayers + ' layer(s) not in the file, ' + r.unknownLayers + ' unknown layer record(s).');
      }
    }
    return r;
  }

  /** Make `core` the live character: size the buffer, draw its first frame, then free the old one. */
  _commit(core) {
    const old = this._core;
    const oldW = this.canvas.width, oldH = this.canvas.height;
    const oldMaskFailed = this._maskFailed;
    this.canvas.width = core.canvas.w;
    this.canvas.height = core.canvas.h;
    this._maskFailed = false;
    try {
      this._renderFrame(core, 0);
    } catch (err) {
      this.canvas.width = oldW;
      this.canvas.height = oldH;
      this._maskFailed = oldMaskFailed;
      throw err;
    }
    this._core = core;
    this._drawErrorLogged = false;
    if (old) this._disposeCore(old);
    this._applyLayout();
  }

  // ----- per-frame -----

  /** One frame: step, deform, upload positions, draw (upstream tick + render, app.js:1276-1311). */
  _renderFrame(core, dt) {
    this._simTime += dt * 1000;
    const pointer = this._pointerClient && this.canvas.getBoundingClientRect
      ? pointerToRig(this._pointerClient.x, this._pointerClient.y, this.canvas.getBoundingClientRect())
      : null;
    const e = core.step(this._simTime, dt, {pointer});
    const frame = core.frame(e);
    for (const L of frame.updated) this.renderer.positions(L, L.cur);
    if (this._maskFailed) frame.masks = [];
    try {
      this.renderer.draw(frame);
    } catch (err) {
      // Upstream app.js:1289-1294: if the iris mask fails, draw without masks from now on.
      if (this._maskFailed) throw err;
      this._maskFailed = true;
      console.warn('[CharacterAvatar] Drawing with the iris mask failed; drawing without it from now on.', err);
      frame.masks = [];
      this.renderer.draw(frame);
    }
  }

  _tick(now) {
    this._raf = 0;
    if (!this._visible || this._destroyed) return;
    this._raf = root.requestAnimationFrame(this._tick);
    const dt = Math.max(0, Math.min(0.05, (now - this._lastNow) / 1000));
    this._lastNow = now;
    const core = this._core;
    if (!core || this._contextLost || !this.renderer) return;
    try {
      this._renderFrame(core, dt);
    } catch (err) {
      if (!this._drawErrorLogged) {
        this._drawErrorLogged = true;
        console.error('[CharacterAvatar] Drawing failed:', err);
      }
    }
  }

  _startLoop() {
    if (this._raf || !this._visible || this._destroyed || typeof root.requestAnimationFrame !== 'function') return;
    this._lastNow = root.performance && root.performance.now ? root.performance.now() : Date.now();
    this._raf = root.requestAnimationFrame(this._tick);
  }

  _stopLoop() {
    if (this._raf && typeof root.cancelAnimationFrame === 'function') root.cancelAnimationFrame(this._raf);
    this._raf = 0;
  }

  _applyLayout() {
    const core = this._core;
    if (!core || !this.canvas || this._destroyed) return;
    const box = computeLayout(core.canvas.w, core.canvas.h, root.innerWidth, root.innerHeight);
    if (!box) return;
    const s = this.canvas.style;
    s.width = box.width + 'px';
    s.height = box.height + 'px';
    s.left = box.left + 'px';
    s.top = box.top + 'px';
  }

  // ----- voice and mood -----

  setLipSync(value, vowel = null) {
    const core = this._core;
    if (this._destroyed || !core) return;
    let v = Number(value);
    if (!Number.isFinite(v)) v = 0;
    const vw = typeof vowel === 'string' && /^[aiueo]$/i.test(vowel) ? vowel.toLowerCase() : null;
    core.setSpeech(clamp(v, 0, 1), vw);
  }

  setMood(mood) {
    const core = this._core;
    if (this._destroyed || !core) return null;
    const preset = moodToPreset(mood);
    if (preset === 'neutral') core.setMood(null);
    else core.setMood(preset, {holdMs: MOOD_HOLD_MS});
    console.log('[CharacterAvatar] Mood "' + mood + '" -> ' + preset);
    return preset;
  }

  applySettings(obj) {
    const core = this._core;
    if (this._destroyed || !core) return {ok: false, reason: 'not-loaded', message: 'No character is loaded.'};
    try {
      return this._applySettingsTo(core, obj);
    } catch (err) {
      console.error('[CharacterAvatar] applySettings failed:', err);
      return {ok: false, reason: 'invalid', message: String((err && err.message) || err)};
    }
  }

  // ----- visibility and teardown -----

  show() {
    if (this._destroyed || !this.canvas) return;
    if (this.canvas.classList) this.canvas.classList.remove('hidden');
    this._visible = true;
    this._applyLayout();
    this._startLoop();
  }

  hide() {
    if (this._destroyed || !this.canvas) return;
    if (this.canvas.classList) this.canvas.classList.add('hidden');
    this._visible = false;
    this._stopLoop();
  }

  destroy() {
    if (this._destroyed) return;
    this._cancelPending();
    this._destroyed = true;
    this._visible = false;
    this._stopLoop();
    clearTimeout(this._restoreTimer);
    this._restoreTimer = 0;
    for (const [target, type, fn, opts] of this._listeners) target.removeEventListener(type, fn, opts);
    this._listeners = [];
    if (this._core) { this._disposeCore(this._core); this._core = null; }
    if (this._overlayShown) this._showOverlay(false);
    if (this.canvas && owners.get(this.canvas) === this) {
      owners.delete(this.canvas);
      if (this.canvas.classList) this.canvas.classList.add('hidden');
      if (this.gl) { this.canvas.width = 1; this.canvas.height = 1; }   // frees the drawing buffer
    }
    this._pointerClient = null;
  }

  // ----- internals -----

  _listen(target, type, fn, opts) {
    if (!target || typeof target.addEventListener !== 'function') return;
    target.addEventListener(type, fn, opts);
    this._listeners.push([target, type, fn, opts]);
  }

  _showOverlay(on) {
    this._overlayShown = !!on;
    const el = root.document && root.document.getElementById ? root.document.getElementById('loading-overlay') : null;
    if (el && el.classList) {
      if (on) el.classList.remove('hidden');
      else el.classList.add('hidden');
    }
  }

  _checkCurrent(pending) {
    if (this._destroyed || this._pending !== pending || pending.ticket !== this._ticket) throw abortError();
  }

  /** Cancel the load in flight: abort its fetches, stop its worker, free its GL objects. */
  _cancelPending() {
    const p = this._pending;
    if (!p) return;
    this._pending = null;
    if (p.controller) { try { p.controller.abort(); } catch (e) { /* ignore */ } }
    if (p.rejectWorker) p.rejectWorker(abortError());
    this._endWorker(p);
    if (p.core) { this._disposeCore(p.core); p.core = null; }
  }

  _endWorker(pending) {
    const w = pending.worker;
    if (!w) return;
    pending.worker = null;
    pending.rejectWorker = null;
    w.onmessage = null;
    w.onerror = null;
    w.onmessageerror = null;
    w.terminate();
  }

  _disposeCore(core) {
    if (!core || !this.renderer) return;
    for (const L of core.layers) this.renderer.dispose(L);
  }

  /** Resolve when the lost context is restored; reject (contextLost) after _contextWaitMs, or abort. */
  _waitForContext(signal) {
    return new Promise((resolve, reject) => {
      const canvas = this.canvas;
      let timer = 0;
      const finish = err => {
        clearTimeout(timer);
        canvas.removeEventListener('webglcontextrestored', onRestored);
        if (signal) signal.removeEventListener('abort', onAbort);
        if (err) reject(err); else resolve();
      };
      const onRestored = () => finish(null);
      const onAbort = () => finish(abortError());
      if (signal && signal.aborted) { reject(abortError()); return; }
      canvas.addEventListener('webglcontextrestored', onRestored);
      if (signal) signal.addEventListener('abort', onAbort);
      console.warn('[CharacterAvatar] The WebGL context is lost; waiting up to ' + this._contextWaitMs + ' ms for it to be restored.');
      timer = setTimeout(() => {
        finish(this.gl.isContextLost() ? tagged('contextLost', 'The WebGL context was not restored within ' + this._contextWaitMs + ' ms') : null);
      }, this._contextWaitMs);
    });
  }

  _onContextLost(ev) {
    if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
    this._contextLost = true;
    console.warn('[CharacterAvatar] WebGL context lost; waiting for it to be restored.');
    // A context that never comes back would leave a blank stage with no message.
    clearTimeout(this._restoreTimer);
    this._restoreTimer = setTimeout(() => this._onRestoreTimeout(), this._restoreTimeoutMs);
  }

  _onRestoreTimeout() {
    this._restoreTimer = 0;
    if (this._destroyed || !this._contextLost || !this._core) return;
    const err = new Error('The WebGL context was not restored within ' + this._restoreTimeoutMs + ' ms');
    console.error('[CharacterAvatar] ' + err.message + '.');
    this._reportError(loadError(MESSAGES.redraw, err));
  }

  _reportError(err) {
    if (typeof this.onError !== 'function') return;
    try { this.onError(err); } catch (cbErr) { console.error('[CharacterAvatar] onError callback failed:', cbErr); }
  }

  _onContextRestored() {
    if (this._destroyed) return;
    clearTimeout(this._restoreTimer);
    this._restoreTimer = 0;
    this._generation++;
    try {
      // Upstream app.js:1313-1318: renderer.init(), then upload every layer again.
      this.renderer = rendererFor(this.gl);
      this._maskFailed = false;
      if (this._core) {
        this._forgetHandles(this._core);
        this._upload(this._core);
      }
      this._contextLost = false;
      console.log('[CharacterAvatar] WebGL context restored.');
    } catch (err) {
      this._contextLost = true;
      console.error('[CharacterAvatar] Could not restore the character after a WebGL context loss:', err);
      this._reportError(loadError(MESSAGES.redraw, err));
    }
  }
}

CharacterAvatar.moodToPreset = moodToPreset;
CharacterAvatar.computeLayout = computeLayout;
CharacterAvatar.pointerToRig = pointerToRig;
CharacterAvatar.genericOpts = genericOpts;
CharacterAvatar.WORKER_URL = WORKER_URL;
CharacterAvatar.MAX_PSD_BYTES = MAX_PSD_BYTES;
CharacterAvatar.MOOD_HOLD_MS = MOOD_HOLD_MS;
CharacterAvatar.RESTORE_TIMEOUT_MS = RESTORE_TIMEOUT_MS;
CharacterAvatar.CONTEXT_WAIT_MS = CONTEXT_WAIT_MS;
CharacterAvatar.GL_ATTRIBUTES = GL_ATTRIBUTES;
CharacterAvatar.LAYOUT = LAYOUT;
CharacterAvatar.MESSAGES = MESSAGES;

return CharacterAvatar;
});
