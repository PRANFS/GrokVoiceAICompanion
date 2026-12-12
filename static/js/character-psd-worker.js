/**
 * character-psd-worker.js — Web Worker that turns a See-Through PSD into an
 * Anime2.5DRig rig (Path B, work package B5).
 *
 * The steps follow upstream lib/psd-worker.js of Anime2.5DRig
 * (https://github.com/852wa/Anime2.5DRig, commit 7ddbd9943ea3152561b3dc8348fd752c850f3e95,
 * MIT License, Copyright (c) 2026 hakoniwa; see static/vendor/anime25drig/NOTICE.md):
 *   importScripts ag-psd, rigger, runtime -> fake canvas factory ->
 *   RigRuntime.validateHeader -> RigRuntime.fingerprint -> structure-only read +
 *   Rigger.validatePsd -> full read -> Rigger.cleanPsdLayers ->
 *   [optional neck merge, this file] -> Rigger.buildRig(psd, {generic}) ->
 *   post the rig with its ArrayBuffers transferred.
 *
 * Differences from upstream, none of which change the rig:
 *   - The scripts are loaded by absolute URL (/static/vendor/anime25drig/...),
 *     because app/main.py mounts static/ at /static and this file lives in
 *     /static/js/.
 *   - The full read keeps skipCompositeImageData: true. The rig never uses the
 *     composite image; upstream decodes it only for its own PSD export.
 *   - Only the rig is posted back (not the parsed psd), and only the rig's
 *     buffers are transferred.
 *   - Progress text is English, and results carry an `ok` flag.
 *
 * ---------------------------------------------------------------------------
 * MESSAGE PROTOCOL
 *
 * Main thread -> worker (one message per PSD):
 *   worker.postMessage({buffer, mergeNeck, generic}, [buffer])
 *     buffer     ArrayBuffer   The raw bytes of layers.psd. Transferring it
 *                              detaches it on the main side, so compute
 *                              RigRuntime.fingerprint(buffer) first if you need it,
 *                              or use the `id` in the reply.
 *     mergeNeck  boolean       Optional, default false. Only `true` turns the
 *                              merge on (character.json rig.merge_neck).
 *     generic    object|null   Optional. Upstream genericOpts().generic, i.e.
 *                              {eyeL, eyeR, mouth}, each {width, height, data:
 *                              Uint8ClampedArray} from GenericParts.get(). Pass it
 *                              by structured clone; never put its data in the
 *                              transfer list (GenericParts caches and reuses it).
 *                              The whole genericOpts() result ({generic: {...}})
 *                              is accepted too. Without it no closed eyes or
 *                              closed mouth are synthesised.
 *
 * Worker -> main thread, in order:
 *   0..n progress messages (they have no `ok` key):
 *     {progress: string, stage: 'header'|'structure'|'decode'|'clean'|'neck'|'rig'}
 *   then exactly one final message, either
 *     {ok: true, rig, id, pre, neckMerged}
 *       rig         Rigger.buildRig() result: {canvas:{w,h}, layers:[part],
 *                   anchors, warnings:[string], synth:{eye,mouth}}. Every
 *                   ArrayBuffer inside it (each part's img.data) is in the
 *                   transfer list.
 *       id          RigRuntime.fingerprint() of the raw file bytes; this is the
 *                   modelId that RigRuntime.settings() checks (B8).
 *       pre         Rigger.cleanPsdLayers() stats {noisy, layers}.
 *       neckMerged  true only if mergeNeck was true AND a visible neck and a
 *                   visible topwear were found and merged.
 *   or
 *     {ok: false, error: string, stage: string}
 *       error       The original message. Upstream errors are in Japanese, so
 *                   log this and show the user an English message instead.
 *       stage       Where it failed: 'load' (the vendored scripts did not load),
 *                   'input' (bad message), one of the progress stages above, or
 *                   'post' (posting the result failed).
 *
 * The worker keeps no state between messages, so it can be reused, but
 * upstream terminates it after the final message and that is the simplest
 * thing to do. Also handle worker.onerror (for example running out of memory),
 * as upstream does.
 *
 * Note for settings import (B8): the neck merge removes a layer, so layer ids
 * (`${z}:${name}`) differ from those of the upstream demo for the same PSD.
 * RigRuntime.settings() then reports layer records as missing or unknown;
 * params and anchors still apply.
 * ---------------------------------------------------------------------------
 *
 * NODE: require() returns the functions below (no worker is installed), so the
 * neck merge and the whole pipeline can be tested with `node --test`.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.CharacterPsdWorker = api;
  if (typeof importScripts === 'function') api.installWorker(root);
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  /** Absolute URL prefix of the vendored Anime2.5DRig files (app/main.py mounts static/ at /static). */
  const VENDOR_BASE = '/static/vendor/anime25drig/';
  /** Loaded in this order, as upstream does. */
  const VENDOR_SCRIPTS = ['ag-psd.min.js', 'rigger.js', 'runtime.js'];
  /** ag-psd options shared by both reads (upstream values). */
  const READ_OPTIONS = Object.freeze({ useImageData: true, skipThumbnail: true, skipCompositeImageData: true });

  /**
   * Initialise ag-psd exactly as upstream does: no canvas factory, and an image
   * data factory that returns plain {width, height, data} objects. With
   * useImageData and skipThumbnail every layer's pixels are then
   * `layer.imageData = {width, height, data: Uint8ClampedArray}` (straight RGBA).
   */
  function initAgPsd(agPsd) {
    agPsd.initializeCanvas(undefined, (width, height) => ({ width, height, data: new Uint8ClampedArray(width * height * 4) }));
    return agPsd;
  }

  // ---------------------------------------------------------------- neck merge

  function _layerOpacity(layer) {
    const o = layer.opacity;
    if (o == null || !Number.isFinite(o)) return 1;
    return Math.max(0, Math.min(1, o));
  }

  /**
   * Straight-alpha source-over of `src` onto `out` (a w*h RGBA buffer whose
   * top-left is canvas pixel (ox, oy)). Pixels of src outside the out box are
   * ignored. src.opacity is multiplied into its alpha.
   */
  function _compositeOver(out, ox, oy, w, h, src) {
    const img = src.imageData, sw = img.width, sh = img.height, sd = img.data;
    const sx = src.left | 0, sy = src.top | 0, op = _layerOpacity(src);
    if (op <= 0) return;
    const xa = Math.max(ox, sx), xb = Math.min(ox + w, sx + sw);
    const ya = Math.max(oy, sy), yb = Math.min(oy + h, sy + sh);
    for (let y = ya; y < yb; y++) {
      let si = ((y - sy) * sw + (xa - sx)) * 4;
      let di = ((y - oy) * w + (xa - ox)) * 4;
      for (let x = xa; x < xb; x++, si += 4, di += 4) {
        const sa = sd[si + 3] / 255 * op;
        if (sa <= 0) continue;
        if (sa >= 1) {
          out[di] = sd[si]; out[di + 1] = sd[si + 1]; out[di + 2] = sd[si + 2]; out[di + 3] = 255;
          continue;
        }
        const da = out[di + 3] / 255;
        const keep = da * (1 - sa);           // weight of what is already there
        const oa = sa + keep;                 // > 0 because sa > 0
        out[di] = (sd[si] * sa + out[di] * keep) / oa;
        out[di + 1] = (sd[si + 1] * sa + out[di + 1] * keep) / oa;
        out[di + 2] = (sd[si + 2] * sa + out[di + 2] * keep) / oa;
        out[di + 3] = oa * 255;               // Uint8ClampedArray rounds to nearest
      }
    }
  }

  /** Copy of `nodes` without the `removed` layers and with `target` replaced; unchanged subtrees keep their identity. */
  function _rebuildTree(nodes, removed, target, replacement) {
    let changed = false;
    const out = [];
    for (const node of nodes) {
      if (removed.has(node)) { changed = true; continue; }
      if (node === target) { out.push(replacement); changed = true; continue; }
      if (node && Array.isArray(node.children)) {
        const kids = _rebuildTree(node.children, removed, target, replacement);
        if (kids !== node.children) { out.push(Object.assign({}, node, { children: kids })); changed = true; continue; }
      }
      out.push(node);
    }
    return changed ? out : nodes;
  }

  function _defaultRigger() {
    if (typeof globalThis !== 'undefined' && globalThis.Rigger) return globalThis.Rigger;
    if (typeof require === 'function') return require('../vendor/anime25drig/rigger.js');
    throw new Error('rigger.js is not loaded');
  }

  /**
   * Merge the neck into the topwear ("Fix neck seam", character.json
   * rig.merge_neck). Pure: no DOM, no canvas, and the input psd and its layers
   * are not modified.
   *
   * Works on the psd as ag-psd returns it in this worker's configuration:
   * a tree `psd.children` of groups ({children}) and image layers
   * ({name, left, top, right, bottom, opacity, hidden, imageData:{width,
   * height, data: Uint8ClampedArray straight RGBA}}), in painter order with the
   * bottom layer first. Run it after Rigger.cleanPsdLayers and before
   * Rigger.buildRig.
   *
   * - Only the visible image layers that buildRig would use are considered
   *   (Rigger._internals.imageLayersOf: hidden layers and layers inside hidden
   *   groups are skipped).
   * - A layer is neck or topwear when Rigger.baseName(Rigger.normName(name))
   *   is 'neck' or 'topwear'. So '首' and 'Shirt' count, and numbered parts
   *   such as 'neck 2' count too, as they do in buildRig. Every neck layer is
   *   merged (bottom to top); the bottom-most topwear layer receives them.
   * - The new image covers the union of all their boxes, clipped to the
   *   canvas (pixels outside the canvas are never drawn). It is the straight-
   *   alpha source-over composite "topwear over neck", with each layer's
   *   opacity multiplied into its alpha; the merged layer's opacity is 1.
   * - The merged layer is a copy of the topwear layer (same name and other
   *   fields) at the topwear's place in the tree, with new left, top, right,
   *   bottom and imageData. The neck layers are removed from their groups.
   *
   * @param {object} psd     ag-psd result ({width, height, children}).
   * @param {object} [rigger] The Rigger API; defaults to the loaded rigger.js.
   * @returns {{psd: object, merged: boolean}} When nothing is merged (no visible
   *   neck or no visible topwear) `psd` is the input object itself and
   *   `merged` is false. Otherwise `psd` is a new object sharing every
   *   untouched layer and group with the input.
   */
  function mergeNeckIntoTopwear(psd, rigger) {
    const R = rigger || _defaultRigger();
    if (!psd || !Array.isArray(psd.children)) return { psd, merged: false };
    const role = layer => R.baseName(R.normName(layer.name));
    const necks = [];
    let topwear = null;
    for (const layer of R._internals.imageLayersOf(psd)) {
      const r = role(layer);
      if (r === 'neck') necks.push(layer);
      else if (r === 'topwear' && !topwear) topwear = layer;
    }
    if (!necks.length || !topwear) return { psd, merged: false };

    const sources = necks.concat([topwear]);   // composite order: necks first, topwear on top
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const l of sources) {
      const lx = l.left | 0, ly = l.top | 0;
      x0 = Math.min(x0, lx); y0 = Math.min(y0, ly);
      x1 = Math.max(x1, lx + l.imageData.width); y1 = Math.max(y1, ly + l.imageData.height);
    }
    if (Number.isInteger(psd.width) && psd.width > 0 && Number.isInteger(psd.height) && psd.height > 0) {
      x0 = Math.max(x0, 0); y0 = Math.max(y0, 0);
      x1 = Math.min(x1, psd.width); y1 = Math.min(y1, psd.height);
    }
    // Both layers entirely off the canvas gives an empty image, which buildRig skips like any empty layer.
    const w = Math.max(0, x1 - x0), h = Math.max(0, y1 - y0);

    const data = new Uint8ClampedArray(w * h * 4);
    for (const l of sources) _compositeOver(data, x0, y0, w, h, l);

    const merged = Object.assign({}, topwear, {
      left: x0, top: y0, right: x0 + w, bottom: y0 + h, opacity: 1,
      imageData: { width: w, height: h, data }
    });
    delete merged.canvas;
    const children = _rebuildTree(psd.children, new Set(necks), topwear, merged);
    return { psd: Object.assign({}, psd, { children }), merged: true };
  }

  // ------------------------------------------------------------------ pipeline

  function _defaultDeps() {
    const g = typeof globalThis !== 'undefined' ? globalThis : {};
    if (g.agPsd && g.Rigger && g.RigRuntime) return { agPsd: g.agPsd, Rigger: g.Rigger, RigRuntime: g.RigRuntime };
    if (typeof require === 'function') {
      return {
        agPsd: initAgPsd(require('../vendor/anime25drig/ag-psd.min.js')),
        Rigger: require('../vendor/anime25drig/rigger.js'),
        RigRuntime: require('../vendor/anime25drig/runtime.js')
      };
    }
    throw new Error('ag-psd, rigger.js and runtime.js are not loaded');
  }

  function _isArrayBuffer(v) { return Object.prototype.toString.call(v) === '[object ArrayBuffer]'; }

  /** Accept upstream genericOpts().generic ({eyeL, eyeR, mouth}) or the whole genericOpts() result. */
  function _genericParts(g) {
    if (!g || typeof g !== 'object') return undefined;
    if (!g.eyeL && !g.eyeR && !g.mouth && g.generic && typeof g.generic === 'object') return g.generic;
    return g;
  }

  /**
   * The worker's steps, callable in Node. Throws on failure (messages from the
   * vendored code are Japanese).
   *
   * @param {ArrayBuffer} buffer  Raw PSD bytes (not modified).
   * @param {{mergeNeck?: boolean, generic?: object}} [opts]
   * @param {{agPsd, Rigger, RigRuntime}} [deps] Defaults to the loaded globals
   *   (worker) or the vendored files (Node). agPsd must have been initialised
   *   with initAgPsd().
   * @param {(stage: string, text: string) => void} [onProgress]
   * @returns {{rig: object, id: string, pre: {noisy: number, layers: number}, neckMerged: boolean}}
   */
  function processPsd(buffer, opts, deps, onProgress) {
    opts = opts || {};
    const { agPsd, Rigger, RigRuntime } = deps || _defaultDeps();
    const progress = typeof onProgress === 'function' ? onProgress : () => {};

    progress('header', 'Checking the PSD file…');
    RigRuntime.validateHeader(buffer);
    progress('structure', 'Checking the layer structure…');
    const id = RigRuntime.fingerprint(buffer);
    Rigger.validatePsd(agPsd.readPsd(new Uint8Array(buffer), Object.assign({}, READ_OPTIONS, { skipLayerImageData: true })));
    progress('decode', 'Decoding layer images…');
    let psd = agPsd.readPsd(new Uint8Array(buffer), Object.assign({}, READ_OPTIONS));
    progress('clean', 'Removing noise…');
    const pre = Rigger.cleanPsdLayers(psd);
    let neckMerged = false;
    if (opts.mergeNeck === true) {
      progress('neck', 'Merging the neck into the top…');
      const m = mergeNeckIntoTopwear(psd, Rigger);
      psd = m.psd;
      neckMerged = m.merged;
    }
    progress('rig', 'Building parts and anchors…');
    const rig = Rigger.buildRig(psd, { generic: _genericParts(opts.generic) });
    return { rig, id, pre, neckMerged };
  }

  /** Every distinct ArrayBuffer behind a typed array found anywhere in `value` (upstream's collect()). */
  function collectTransfers(value) {
    const buffers = new Set(), seen = new WeakSet();
    (function visit(v) {
      if (!v || typeof v !== 'object') return;
      if (ArrayBuffer.isView(v)) { if (_isArrayBuffer(v.buffer)) buffers.add(v.buffer); return; }
      if (_isArrayBuffer(v)) { buffers.add(v); return; }
      if (seen.has(v)) return;
      seen.add(v);
      for (const x of Object.values(v)) visit(x);
    })(value);
    return Array.from(buffers);
  }

  /**
   * Handle one request message and reply through `post(message, transfer)`.
   * This is the worker's onmessage body; exported so Node tests can drive it.
   */
  function handleMessage(data, deps, post) {
    let stage = 'input';
    try {
      if (!data || !_isArrayBuffer(data.buffer)) {
        throw new Error('Expected a message {buffer: ArrayBuffer, mergeNeck: boolean, generic: object}');
      }
      const result = processPsd(data.buffer, { mergeNeck: data.mergeNeck === true, generic: data.generic }, deps,
        (s, text) => { stage = s; post({ progress: text, stage: s }); });
      stage = 'post';
      post({ ok: true, rig: result.rig, id: result.id, pre: result.pre, neckMerged: result.neckMerged },
        collectTransfers(result.rig));
    } catch (err) {
      post({ ok: false, stage, error: String((err && err.message) || err) });
    }
  }

  /** Worker entry: load the vendored scripts and install onmessage. Called automatically when importScripts exists. */
  function installWorker(scope) {
    let loadError = null, deps = null;
    try {
      importScripts(...VENDOR_SCRIPTS.map(f => VENDOR_BASE + f));
      deps = { agPsd: initAgPsd(scope.agPsd), Rigger: scope.Rigger, RigRuntime: scope.RigRuntime };
      if (!deps.Rigger || !deps.RigRuntime) throw new Error('rigger.js or runtime.js did not define its global');
    } catch (err) {
      loadError = String((err && err.message) || err);
    }
    const post = (msg, transfer) => scope.postMessage(msg, transfer || []);
    scope.onmessage = ev => {
      if (loadError) { post({ ok: false, stage: 'load', error: 'Could not load the PSD libraries: ' + loadError }); return; }
      handleMessage(ev.data, deps, post);
    };
  }

  return {
    VENDOR_BASE, VENDOR_SCRIPTS, READ_OPTIONS,
    initAgPsd, mergeNeckIntoTopwear, processPsd, collectTransfers, handleMessage, installWorker
  };
});
