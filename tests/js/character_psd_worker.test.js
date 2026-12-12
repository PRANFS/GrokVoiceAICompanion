'use strict';
// Tests for static/js/character-psd-worker.js (Path B, B5 worker).
// Run: node --test tests/js/   (all JS tests, through tests/js/index.js), or this file directly
//
// 1. mergeNeckIntoTopwear() on hand-built layer objects shaped like ag-psd's
//    output in the worker's configuration ({left, top, right, bottom, opacity,
//    hidden, imageData:{width, height, data: Uint8ClampedArray}}).
// 2. processPsd() on a synthetic PSD written with the vendored ag-psd.
// 3. The real worker entry point, run in a vm context with importScripts
//    mapped to the vendored files.
// 4. The real See-Through fixture, skipped when it is absent.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const VENDOR = path.join(ROOT, 'static', 'vendor', 'anime25drig');
const WORKER_FILE = path.join(ROOT, 'static', 'js', 'character-psd-worker.js');
const FIXTURE = path.join(ROOT, 'tests', 'fixtures', 'local', 'character.psd');

const Worker = require(WORKER_FILE);
const Rigger = require(path.join(VENDOR, 'rigger.js'));
const RigRuntime = require(path.join(VENDOR, 'runtime.js'));
const GenericParts = require(path.join(VENDOR, 'genericparts.js'));
const agPsd = Worker.initAgPsd(require(path.join(VENDOR, 'ag-psd.min.js')));
const DEPS = { agPsd, Rigger, RigRuntime };
const { mergeNeckIntoTopwear } = Worker;

const RED = [255, 0, 0, 255];
const BLUE = [0, 0, 255, 255];
const GREEN = [0, 160, 0, 255];
const SKIN = [250, 220, 200, 255];
const CLEAR = [0, 0, 0, 0];

/** Image layer like ag-psd's; `fill` is an RGBA array or (canvasX, canvasY) => RGBA. */
function layer(name, left, top, w, h, fill, extra) {
  const data = new Uint8ClampedArray(w * h * 4);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) data.set(typeof fill === 'function' ? fill(left + x, top + y) : fill, (y * w + x) * 4);
  }
  return Object.assign({ name, left, top, right: left + w, bottom: top + h, opacity: 1, hidden: false,
    imageData: { width: w, height: h, data } }, extra || {});
}

/** RGBA of a layer at canvas pixel (x, y). */
function px(l, x, y) {
  const lx = x - l.left, ly = y - l.top, w = l.imageData.width;
  assert.ok(lx >= 0 && ly >= 0 && lx < w && ly < l.imageData.height, `(${x},${y}) is outside layer ${l.name}`);
  const i = (ly * w + lx) * 4;
  return Array.from(l.imageData.data.subarray(i, i + 4));
}

const inside = (x, y, x0, y0, x1, y1) => x >= x0 && x <= x1 && y >= y0 && y <= y1;
const roleOf = l => Rigger.baseName(Rigger.normName(l.name));
const visibleLayers = psd => Rigger._internals.imageLayersOf(psd);
const box = l => ({ left: l.left, top: l.top, right: l.right, bottom: l.bottom });

/** Reference straight-alpha source-over (unrounded). */
function over(top, bottom) {
  const sa = top[3] / 255, da = bottom[3] / 255, oa = sa + da * (1 - sa);
  if (oa === 0) return [0, 0, 0, 0];
  const c = k => (top[k] * sa + bottom[k] * da * (1 - sa)) / oa;
  return [c(0), c(1), c(2), oa * 255];
}
function assertClose(actual, expected, msg) {
  for (let k = 0; k < 4; k++) assert.ok(Math.abs(actual[k] - expected[k]) <= 1, `${msg}: got [${actual}], want ~[${expected.map(v => v.toFixed(2))}]`);
}

/**
 * 100x100 canvas, painter order neck, handwear, topwear, face (like the real
 * See-Through fixture, where handwear sits between neck and topwear).
 *   neck     x 20..49, y 10..49 red; x 40..49, y 40..49 is half transparent
 *   topwear  x 35..84, y 30..79 blue; holes and half-transparent patches in the overlap
 */
function mainScene() {
  const neck = layer('neck', 20, 10, 30, 40, (x, y) => inside(x, y, 40, 40, 49, 49) ? [255, 0, 0, 128] : RED);
  const topwear = layer('topwear', 35, 30, 50, 50, (x, y) => {
    if (inside(x, y, 36, 31, 38, 33)) return [0, 0, 255, 128];   // half-transparent over opaque neck
    if (inside(x, y, 44, 44, 46, 46)) return [0, 0, 255, 128];   // half-transparent over half-transparent neck
    if (inside(x, y, 36, 40, 38, 42)) return CLEAR;              // hole: the opaque neck shows through
    if (inside(x, y, 47, 47, 49, 49)) return CLEAR;              // hole: the half-transparent neck shows through
    return BLUE;
  }, { blendMode: 'normal', clipping: false, note: 'kept' });
  const handwear = layer('handwear', 0, 60, 20, 20, GREEN);
  const face = layer('face', 30, 0, 40, 30, SKIN);
  return { psd: { width: 100, height: 100, children: [neck, handwear, topwear, face] }, neck, topwear, handwear, face };
}

// ------------------------------------------------------------------ 1. merge

test('neck merge: one topwear remains, no neck, box is the union, topwear keeps its place and metadata', () => {
  const { psd, topwear, handwear, face } = mainScene();
  const { psd: out, merged } = mergeNeckIntoTopwear(psd, Rigger);
  assert.equal(merged, true);
  assert.notEqual(out, psd);

  const leaves = visibleLayers(out);
  assert.deepEqual(leaves.map(l => l.name), ['handwear', 'topwear', 'face']);
  assert.equal(leaves.filter(l => roleOf(l) === 'neck').length, 0);
  assert.equal(leaves.filter(l => roleOf(l) === 'topwear').length, 1);
  assert.equal(out.children[0], handwear, 'untouched layers are shared, not copied');
  assert.equal(out.children[2], face);
  assert.equal(out.width, 100);
  assert.equal(out.height, 100);

  const m = out.children[1];
  assert.notEqual(m, topwear);
  assert.deepEqual(box(m), { left: 20, top: 10, right: 85, bottom: 80 }, 'union of x 20..49/35..84 and y 10..49/30..79');
  assert.equal(m.imageData.width, 65);
  assert.equal(m.imageData.height, 70);
  assert.ok(m.imageData.data instanceof Uint8ClampedArray);
  assert.equal(m.imageData.data.length, 65 * 70 * 4);
  assert.equal(m.name, 'topwear');
  assert.equal(m.blendMode, 'normal');
  assert.equal(m.clipping, false);
  assert.equal(m.note, 'kept');
  assert.equal(m.hidden, false);
  assert.equal(m.opacity, 1);
  assert.doesNotThrow(() => Rigger.validatePsd(out));
});

test('neck merge: pixel colours follow "topwear over neck" with straight alpha', () => {
  const { psd } = mainScene();
  const m = mergeNeckIntoTopwear(psd, Rigger).psd.children[1];
  assert.deepEqual(px(m, 22, 12), RED, 'only in the neck');
  assert.deepEqual(px(m, 80, 75), BLUE, 'only in the topwear');
  assert.deepEqual(px(m, 22, 75), CLEAR, 'in the union box but in neither layer');
  assert.deepEqual(px(m, 45, 35), BLUE, 'overlap, topwear opaque');
  assert.deepEqual(px(m, 37, 41), RED, 'overlap, topwear transparent');
  // 50 % blue over opaque red: alpha stays 255, colour is the weighted mix.
  assert.deepEqual(px(m, 37, 32), [127, 0, 128, 255], 'semi-transparent topwear over opaque neck');
  assertClose(px(m, 37, 32), over([0, 0, 255, 128], RED), 'semi over opaque (reference)');
  // 50 % blue over 50 % red: alpha 0.502 + 0.502*0.498 = 0.752 -> 192.
  assert.deepEqual(px(m, 45, 45), [85, 0, 170, 192], 'semi-transparent topwear over semi-transparent neck');
  assertClose(px(m, 45, 45), over([0, 0, 255, 128], [255, 0, 0, 128]), 'semi over semi (reference)');
  assert.deepEqual(px(m, 48, 48), [255, 0, 0, 128], 'half-transparent neck under a transparent topwear pixel');
  assert.deepEqual(px(m, 42, 42), BLUE, 'opaque topwear over half-transparent neck');
});

test('neck merge: layer opacity is multiplied into alpha and the merged layer gets opacity 1', () => {
  const neck = layer('neck', 0, 0, 10, 10, RED);
  const topwear = layer('topwear', 5, 0, 10, 10, BLUE, { opacity: 128 / 255 });   // ag-psd stores byte/255
  const { psd: out, merged } = mergeNeckIntoTopwear({ width: 20, height: 20, children: [neck, topwear] }, Rigger);
  assert.equal(merged, true);
  const m = out.children[0];
  assert.equal(m.opacity, 1);
  assert.deepEqual(px(m, 2, 2), RED, 'neck is not faded by the topwear opacity');
  assert.deepEqual(px(m, 7, 2), [127, 0, 128, 255], 'topwear at 50 % opacity over the opaque neck');
  assert.deepEqual(px(m, 12, 2), [0, 0, 255, 128], 'topwear alone at 50 % opacity');
});

test('neck merge: does not modify the input psd or its layers', () => {
  const { psd, topwear } = mainScene();
  const before = structuredClone(psd);
  const children = psd.children;
  mergeNeckIntoTopwear(psd, Rigger);
  assert.deepEqual(psd, before);
  assert.equal(psd.children, children);
  assert.equal(psd.children[2], topwear);
});

test('neck merge: names are matched through Rigger.normName (aliases, numbered parts, several necks)', () => {
  const neck1 = layer('首', 0, 0, 20, 20, RED);                    // Japanese alias of neck
  const neck2 = layer('Neck 2', 10, 0, 20, 20, GREEN);             // numbered part -> neck_2
  const shirt = layer('Shirt', 25, 0, 20, 20, BLUE);               // alias of topwear
  const tie = layer('Necktie', 0, 30, 10, 10, SKIN);               // neckwear: must stay
  assert.deepEqual([neck1, neck2, shirt, tie].map(roleOf), ['neck', 'neck', 'topwear', 'neckwear']);
  const { psd: out, merged } = mergeNeckIntoTopwear({ width: 50, height: 50, children: [neck1, neck2, shirt, tie] }, Rigger);
  assert.equal(merged, true);
  assert.deepEqual(out.children.map(l => l.name), ['Shirt', 'Necktie']);
  const m = out.children[0];
  assert.deepEqual(box(m), { left: 0, top: 0, right: 45, bottom: 20 });
  assert.deepEqual(px(m, 5, 5), RED, 'only the first neck');
  assert.deepEqual(px(m, 15, 5), GREEN, 'second neck drawn over the first');
  assert.deepEqual(px(m, 27, 5), BLUE, 'topwear over both necks');
});

test('neck merge: works across groups and keeps untouched groups as they are', () => {
  const { neck, topwear, handwear, face } = mainScene();
  const body = { name: 'body', children: [neck, handwear] };
  const clothes = { name: 'clothes', children: [topwear] };
  const head = { name: 'head', children: [face] };
  const psd = { width: 100, height: 100, children: [body, clothes, head] };
  const { psd: out, merged } = mergeNeckIntoTopwear(psd, Rigger);
  assert.equal(merged, true);
  assert.deepEqual(out.children.map(g => g.name), ['body', 'clothes', 'head']);
  assert.notEqual(out.children[0], body);
  assert.deepEqual(out.children[0].children, [handwear]);
  assert.equal(out.children[1].children.length, 1);
  assert.equal(out.children[1].children[0].name, 'topwear');
  assert.deepEqual(box(out.children[1].children[0]), { left: 20, top: 10, right: 85, bottom: 80 });
  assert.equal(out.children[2], head, 'a group with nothing merged is shared');
  assert.deepEqual(body.children, [neck, handwear], 'input groups are not modified');
  assert.deepEqual(clothes.children, [topwear]);
});

test('neck merge: the union box is clipped to the canvas', () => {
  const neck = layer('neck', -10, 50, 20, 20, RED);       // x -10..9, y 50..69 on a 60x60 canvas
  const topwear = layer('topwear', 5, 40, 20, 10, BLUE);  // x 5..24, y 40..49
  const { psd: out } = mergeNeckIntoTopwear({ width: 60, height: 60, children: [neck, topwear] }, Rigger);
  const m = out.children[0];
  assert.deepEqual(box(m), { left: 0, top: 40, right: 25, bottom: 60 });
  assert.deepEqual(px(m, 0, 59), RED);
  assert.deepEqual(px(m, 24, 40), BLUE);
});

test('neck merge: no-op (same psd object, merged false) when either layer is missing or hidden', () => {
  const cases = {
    'no neck': () => [layer('topwear', 0, 0, 10, 10, BLUE), layer('face', 0, 0, 5, 5, SKIN)],
    'no topwear': () => [layer('neck', 0, 0, 10, 10, RED), layer('face', 0, 0, 5, 5, SKIN)],
    'neither': () => [layer('face', 0, 0, 5, 5, SKIN)],
    'neck hidden': () => [layer('neck', 0, 0, 10, 10, RED, { hidden: true }), layer('topwear', 0, 0, 10, 10, BLUE)],
    'topwear in a hidden group': () => [layer('neck', 0, 0, 10, 10, RED),
      { name: 'clothes', hidden: true, children: [layer('topwear', 0, 0, 10, 10, BLUE)] }],
    'no layers': () => []
  };
  for (const [label, make] of Object.entries(cases)) {
    const psd = { width: 20, height: 20, children: make() };
    const before = structuredClone(psd);
    const res = mergeNeckIntoTopwear(psd, Rigger);
    assert.equal(res.merged, false, label);
    assert.equal(res.psd, psd, label);
    assert.deepEqual(psd, before, label);
  }
  assert.deepEqual(mergeNeckIntoTopwear(null, Rigger), { psd: null, merged: false });
});

test('neck merge: uses the vendored rigger.js when no Rigger is passed', () => {
  const { psd } = mainScene();
  const res = mergeNeckIntoTopwear(psd);
  assert.equal(res.merged, true);
  assert.deepEqual(box(res.psd.children[1]), { left: 20, top: 10, right: 85, bottom: 80 });
});

// --------------------------------------------------------- 2. whole pipeline

/** Bytes of a 300x300 PSD with See-Through layer names (bottom first), written with the vendored ag-psd. */
function syntheticPsdBytes() {
  const solid = (name, left, top, w, h, rgb) => layer(name, left, top, w, h, [rgb[0], rgb[1], rgb[2], 255]);
  const children = [
    solid('back hair', 60, 10, 180, 200, [60, 40, 40]),
    solid('neck', 130, 150, 40, 70, [240, 200, 180]),
    solid('topwear', 70, 200, 160, 100, [40, 60, 160]),
    solid('face', 80, 30, 140, 130, [250, 220, 200]),
    solid('eyewhite', 100, 75, 100, 12, [255, 255, 255]),
    solid('irides', 108, 76, 84, 10, [30, 90, 200]),
    solid('mouth', 130, 125, 40, 16, [180, 60, 60]),
    solid('front hair', 70, 20, 160, 50, [70, 50, 50])
  ];
  // See-Through puts both eyes in one layer: cut the middle out so there are two blobs.
  for (const L of children) {
    if (L.name !== 'eyewhite' && L.name !== 'irides') continue;
    const { width: w, height: h, data: d } = L.imageData;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (x > w * 0.35 && x < w * 0.65) d[(y * w + x) * 4 + 3] = 0;
  }
  return agPsd.writePsd({ width: 300, height: 300, children }, { generateThumbnail: false });
}
const GENERIC = () => ({ eyeL: GenericParts.get('eyeL'), eyeR: GenericParts.get('eyeR'), mouth: GenericParts.get('mouth') });
const partsWithRole = (rig, r) => rig.layers.filter(p => Rigger.baseName(p.name.replace(/_(l|r)$/, '')) === r);
const partBox = p => ({ x0: p.x, y0: p.y, x1: p.x + p.w, y1: p.y + p.h });

test('pipeline: mergeNeck false gives exactly the rig of upstream psd-worker.js steps', () => {
  const bytes = syntheticPsdBytes();
  // Upstream lib/psd-worker.js at 7ddbd99, step by step (it also decodes the composite image).
  const options = { useImageData: true, skipThumbnail: true, skipCompositeImageData: true };
  RigRuntime.validateHeader(bytes);
  Rigger.validatePsd(agPsd.readPsd(new Uint8Array(bytes), { ...options, skipLayerImageData: true }));
  const upPsd = agPsd.readPsd(new Uint8Array(bytes), { ...options, skipCompositeImageData: false });
  const upPre = Rigger.cleanPsdLayers(upPsd);
  const upRig = Rigger.buildRig(upPsd, { generic: GENERIC() });

  for (const mergeNeck of [false, undefined, 'true', 1]) {
    const stages = [];
    const res = Worker.processPsd(bytes, { mergeNeck, generic: GENERIC() }, DEPS, s => stages.push(s));
    assert.equal(res.neckMerged, false, `mergeNeck=${mergeNeck}`);
    assert.deepEqual(stages, ['header', 'structure', 'decode', 'clean', 'rig']);
    assert.deepEqual(res.rig, upRig, `mergeNeck=${mergeNeck}: rig differs from upstream`);
    assert.deepEqual(res.pre, upPre);
    assert.equal(res.id, RigRuntime.fingerprint(bytes));
  }
  assert.equal(partsWithRole(upRig, 'neck').length, 1);
  assert.equal(upRig.synth.eye && upRig.synth.mouth, true);
});

test('pipeline: mergeNeck true removes the neck part and one topwear part covers both', () => {
  const bytes = syntheticPsdBytes();
  const plain = Worker.processPsd(bytes, { mergeNeck: false, generic: GENERIC() }, DEPS).rig;
  const stages = [];
  const res = Worker.processPsd(bytes, { mergeNeck: true, generic: GENERIC() }, DEPS, s => stages.push(s));
  assert.equal(res.neckMerged, true);
  assert.deepEqual(stages, ['header', 'structure', 'decode', 'clean', 'neck', 'rig']);
  const rig = res.rig;
  assert.equal(partsWithRole(rig, 'neck').length, 0);
  assert.equal(partsWithRole(rig, 'topwear').length, 1);
  assert.equal(rig.layers.length, plain.layers.length - 1);
  rig.layers.forEach((p, i) => assert.equal(p.z, i));

  const a = partBox(partsWithRole(plain, 'neck')[0]), b = partBox(partsWithRole(plain, 'topwear')[0]);
  const top = partsWithRole(rig, 'topwear')[0];
  assert.deepEqual(partBox(top), { x0: Math.min(a.x0, b.x0), y0: Math.min(a.y0, b.y0), x1: Math.max(a.x1, b.x1), y1: Math.max(a.y1, b.y1) });
  // Neck-only pixel (150, 160) keeps the neck colour inside the merged part.
  const i = ((160 - top.y) * top.w + (150 - top.x)) * 4;
  assert.deepEqual(Array.from(top.img.data.subarray(i, i + 4)), [240, 200, 180, 255]);
  // Without a neck layer the rig uses its face-based neck anchors (rigger.js fallback).
  const f = rig.anchors.face;
  assert.deepEqual(rig.anchors.neckPivot, { cx: f.cx, cy: f.y1 + 20 });
  assert.equal(rig.anchors.neckTop, f.y1);
  // The rest of the rig is unaffected.
  assert.deepEqual(rig.anchors.eyeL, plain.anchors.eyeL);
  assert.deepEqual(rig.anchors.mouth, plain.anchors.mouth);
  assert.deepEqual(rig.synth, plain.synth);
});

test('pipeline: the whole genericOpts() result is accepted as generic', () => {
  const bytes = syntheticPsdBytes();
  const inner = Worker.processPsd(bytes, { generic: GENERIC() }, DEPS).rig;
  const outer = Worker.processPsd(bytes, { generic: { generic: GENERIC() } }, DEPS).rig;
  const none = Worker.processPsd(bytes, { generic: null }, DEPS).rig;
  assert.deepEqual(outer, inner);
  assert.deepEqual(none.synth, { eye: false, mouth: false });
});

test('pipeline: handleMessage protocol, transfers and errors', () => {
  const bytes = syntheticPsdBytes();
  const posted = [];
  Worker.handleMessage({ buffer: bytes, mergeNeck: true, generic: GENERIC() }, DEPS, (msg, transfer) => posted.push({ msg, transfer }));
  const progress = posted.slice(0, -1), last = posted[posted.length - 1];
  assert.deepEqual(progress.map(p => p.msg.stage), ['header', 'structure', 'decode', 'clean', 'neck', 'rig']);
  for (const p of progress) {
    assert.equal(typeof p.msg.progress, 'string');
    assert.equal('ok' in p.msg, false);
  }
  assert.deepEqual(Object.keys(last.msg).sort(), ['id', 'neckMerged', 'ok', 'pre', 'rig']);
  assert.equal(last.msg.ok, true);
  assert.equal(last.msg.neckMerged, true);
  assert.equal(last.msg.id, RigRuntime.fingerprint(bytes));
  assert.equal(new Set(last.transfer).size, last.transfer.length, 'no duplicate transferables');
  for (const p of last.msg.rig.layers) assert.ok(last.transfer.includes(p.img.data.buffer), `${p.name} buffer not transferred`);
  assert.ok(last.transfer.every(t => t instanceof ArrayBuffer));
  assert.deepEqual(last.transfer, Worker.collectTransfers(last.msg.rig));

  const reply = data => { const out = []; Worker.handleMessage(data, DEPS, m => out.push(m)); return out[out.length - 1]; };
  for (const bad of [undefined, {}, { buffer: new Uint8Array(bytes) }, { buffer: 'x' }]) {
    const r = reply(bad);
    assert.equal(r.ok, false);
    assert.equal(r.stage, 'input');
    assert.match(r.error, /ArrayBuffer/);
  }
  const short = reply({ buffer: new ArrayBuffer(10) });
  assert.deepEqual([short.ok, short.stage, typeof short.error], [false, 'header', 'string']);
  const notPsd = reply({ buffer: new ArrayBuffer(64) });
  assert.deepEqual([notPsd.ok, notPsd.stage], [false, 'header']);
});

// ------------------------------------------------ 3. the real worker entry

function runWorkerScript(importScripts) {
  const posted = [], imported = [];
  const ctx = { console, TextDecoder, TextEncoder, atob, btoa };
  ctx.self = ctx;
  ctx.postMessage = (msg, transfer) => posted.push({ msg, transfer });
  ctx.importScripts = (...urls) => importScripts(ctx, urls, imported);
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(WORKER_FILE, 'utf8'), ctx, { filename: 'character-psd-worker.js' });
  return { ctx, posted, imported };
}
function vendoredImportScripts(ctx, urls, imported) {
  for (const url of urls) {
    imported.push(url);
    assert.ok(url.startsWith('/static/vendor/anime25drig/'), url);
    const file = path.join(VENDOR, url.slice('/static/vendor/anime25drig/'.length));
    vm.runInContext(fs.readFileSync(file, 'utf8'), ctx, { filename: url });
  }
}

test('worker script: loads the vendored files by absolute URL and answers on onmessage', () => {
  const { ctx, posted, imported } = runWorkerScript(vendoredImportScripts);
  assert.deepEqual(imported, ['/static/vendor/anime25drig/ag-psd.min.js', '/static/vendor/anime25drig/rigger.js',
    '/static/vendor/anime25drig/runtime.js']);
  assert.equal(typeof ctx.onmessage, 'function');
  assert.equal(posted.length, 0);

  const bytes = syntheticPsdBytes();
  const id = RigRuntime.fingerprint(bytes);
  ctx.onmessage({ data: { buffer: bytes, mergeNeck: true, generic: GENERIC() } });
  const last = posted[posted.length - 1];
  assert.equal(last.msg.ok, true, last.msg.error);
  assert.equal(last.msg.id, id);
  assert.equal(last.msg.neckMerged, true);
  assert.equal(partsWithRole(last.msg.rig, 'neck').length, 0);
  assert.equal(last.msg.rig.synth.eye, true);
  assert.equal(last.transfer.length, last.msg.rig.layers.length);
  assert.ok(posted.slice(0, -1).every(p => typeof p.msg.progress === 'string' && !('ok' in p.msg)));

  posted.length = 0;
  ctx.onmessage({ data: { buffer: bytes } });
  assert.equal(posted[posted.length - 1].msg.ok, true);
  assert.equal(posted[posted.length - 1].msg.neckMerged, false);
  assert.equal(partsWithRole(posted[posted.length - 1].msg.rig, 'neck').length, 1);

  posted.length = 0;
  ctx.onmessage({ data: { buffer: new ArrayBuffer(8) } });
  assert.deepEqual([posted[posted.length - 1].msg.ok, posted[posted.length - 1].msg.stage], [false, 'header']);
});

test('worker script: a failed importScripts becomes an {ok:false, stage:"load"} reply', () => {
  const { ctx, posted } = runWorkerScript(() => { throw new Error('NetworkError: 404'); });
  ctx.onmessage({ data: { buffer: new ArrayBuffer(64) } });
  assert.equal(posted.length, 1);
  assert.equal(posted[0].msg.ok, false);
  assert.equal(posted[0].msg.stage, 'load');
  assert.match(posted[0].msg.error, /404/);
});

// ---------------------------------------------- 4. real See-Through fixture

test('fixture: neck merge on the real See-Through PSD', {
  skip: fs.existsSync(FIXTURE) ? false : 'tests/fixtures/local/character.psd is absent (made by B0); skipping'
}, () => {
  const file = fs.readFileSync(FIXTURE);
  const bytes = file.buffer.slice(file.byteOffset, file.byteOffset + file.byteLength);
  const plain = Worker.processPsd(bytes, { mergeNeck: false, generic: GENERIC() }, DEPS);
  const res = Worker.processPsd(bytes, { mergeNeck: true, generic: GENERIC() }, DEPS);
  assert.equal(res.id, plain.id);
  if (!partsWithRole(plain.rig, 'neck').length || !partsWithRole(plain.rig, 'topwear').length) {
    assert.equal(res.neckMerged, false, 'nothing to merge without both layers');
    return;
  }
  assert.equal(res.neckMerged, true);
  assert.equal(partsWithRole(res.rig, 'neck').length, 0);
  assert.equal(partsWithRole(res.rig, 'topwear').length, 1);
  assert.equal(res.rig.layers.length, plain.rig.layers.length - 1);
  // Source-over never lowers alpha, so the merged part contains both original parts.
  const m = partBox(partsWithRole(res.rig, 'topwear')[0]);
  for (const r of ['neck', 'topwear']) {
    const p = partBox(partsWithRole(plain.rig, r)[0]);
    assert.ok(m.x0 <= p.x0 && m.y0 <= p.y0 && m.x1 >= p.x1 && m.y1 >= p.y1, `${r} ${JSON.stringify(p)} not inside ${JSON.stringify(m)}`);
  }
});
