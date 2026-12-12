'use strict';
// Tests for static/js/character-rig-core.js (plan B5 "Done when"), on a synthetic
// See-Through-style PSD. Run: node --test tests/js/   (all JS tests, through
// tests/js/index.js), or node --test tests/js/character_rig_core.test.js
// The neck-merge test belongs to the PSD worker's tests, not here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const Core = require('../../static/js/character-rig-core.js');
const { RigRuntime, VENDOR } = require('./helpers/psd.js');
const { syntheticRig, mulberry32 } = require('./helpers/synthetic.js');
const { RigRenderer } = require(path.join(VENDOR, 'renderer.js'));

const FPS = 60;
const DT = 1 / FPS;
const START = 10000;   // ms; any clock works
const built = syntheticRig();

function makeCore(opts) {
  return Core.create(built.rig, Object.assign({ modelId: built.id, random: mulberry32(1) }, opts));
}
/** Run `frames` steps; inputsAt(now, i) gives the inputs; onFrame(e, now, i) is called after each step. */
function run(core, frames, inputsAt, onFrame, start) {
  let now = start === undefined ? START : start;
  let e = null;
  for (let i = 0; i < frames; i++) {
    e = core.step(now, DT, inputsAt ? inputsAt(now, i) : {});
    if (onFrame) onFrame(e, now, i);
    now += DT * 1000;
  }
  return { e, now };
}
/** Alpha of the drawn item(s) with role `bn` (and side), 0 when the layer is not drawn. */
function alphaOf(frame, bn, side) {
  let a = 0;
  for (const it of frame.items) if (it.L.bn === bn && (side === undefined || it.L.side === side)) a = Math.max(a, it.alpha);
  return a;
}
function allFinite(arr) {
  for (let i = 0; i < arr.length; i++) if (!Number.isFinite(arr[i])) return false;
  return true;
}

test('synthetic rig: anchors, generic parts and roles', () => {
  const { rig } = built;
  assert.deepEqual(Core.detect(rig), { face: true, eyeL: true, eyeR: true, eyes: true, mouth: true, ok: true });
  assert.deepEqual(rig.synth, { eye: true, mouth: true });
  const roles = rig.layers.map(p => Core.roleOf(p) + (p.side ? ':' + p.side : ''));
  for (const r of ['back hair', 'topwear', 'neck', 'face', 'eyewhite:L', 'eyewhite:R', 'irides:L', 'irides:R',
    'eyelash:L', 'eyelash:R', 'eye_close:L', 'eye_close:R', 'eyebrow:L', 'eyebrow:R', 'mouth_open', 'mouth_close',
    'front hair', 'earwear']) assert.ok(roles.includes(r), 'missing role ' + r + ' in ' + roles.join(', '));
  assert.deepEqual(rig.warnings.map(Core.translateWarning), [
    'Added generic closed eyes for the missing eye_close layers.',
    'No mouth_close layer: added a generic closed mouth.'
  ]);
});

test('buildGeometry: mesh, UVs, indices, strand and bang weights per layer', () => {
  const core = makeCore();
  assert.deepEqual(core.canvas, { w: 512, h: 512 });
  assert.equal(core.layers.length, built.rig.layers.length);
  for (const L of core.layers) {
    const nv = L.base.length / 2;
    assert.equal(L.id, L.z + ':' + L.name);
    assert.ok(L.cur instanceof Float32Array && L.uv instanceof Float32Array && L.idx instanceof Uint16Array, L.id);
    assert.equal(L.cur.length, L.base.length);
    assert.equal(L.uv.length, L.base.length);
    assert.ok(nv >= 9 && L.idx.length > 0 && L.idx.length % 6 === 0, L.id);
    assert.ok(Math.max(...L.idx) < nv, L.id + ' index in range');
    assert.ok(L.uv.every(u => u >= 0 && u <= 1), L.id + ' uv range');
    assert.deepEqual([L.base[0], L.base[1]], [L.x, L.y]);
    assert.deepEqual([L.base[L.base.length - 2], L.base[L.base.length - 1]], [L.x + L.w, L.y + L.h]);
    const m = core.mesh(L);
    assert.equal(m.positions, L.cur);
    assert.equal(m.uvs, L.uv);
    assert.equal(m.indices, L.idx);
    assert.equal(m.img.width, L.w);
    assert.equal(m.img.height, L.h);
    assert.equal(m.img.data.length, L.w * L.h * 4);
    assert.equal(L.img, undefined, 'the image lives in mesh(L), as upstream deletes L.img');
    if (L.strands && L.strands.length) {
      assert.equal(L.sw.length, nv * L.strands.length, L.id + ' strand weights');
      assert.equal(L.su.length, nv);
      assert.equal(L.spr.length, L.strands.length);
    }
  }
  const front = core.layers.find(L => L.bn === 'front hair');
  assert.ok(front.bw && front.bw.length === (front.base.length / 2) * 3, 'front hair gets bang block weights');
  assert.equal(core.layers.find(L => L.bn === 'back hair').bw, null);
});

test('600 frames at 60 fps leave no NaN in any vertex position', () => {
  const core = makeCore();
  const vowels = ['a', 'i', 'u', 'e', 'o', null];
  let checked = 0;
  run(core, 600, (now, i) => ({
    pointer: i % 200 < 150 ? { x: Math.cos(i / 30), y: Math.sin(i / 45) } : null,
    speech: { level: (i % 40) < 25 ? 0.2 + 0.8 * Math.abs(Math.sin(i / 7)) : 0, vowel: vowels[i % 6], at: now }
  }), (e, now, i) => {
    if (i === 200) core.setPreset('surprise');
    if (i === 260) core.setPreset('winkL');
    if (i === 320) core.setPreset(null);
    for (const k of Object.keys(e)) assert.ok(Number.isFinite(e[k]), 'frame ' + i + ' parameter ' + k);
    const f = core.frame(e);
    for (const L of core.layers) assert.ok(allFinite(L.cur), 'frame ' + i + ' layer ' + L.id);
    for (const it of f.items) assert.ok(it.alpha >= 0.004 && it.alpha <= 1, 'frame ' + i + ' alpha ' + it.L.id);
    checked++;
  });
  assert.equal(checked, 600);
  // Robustness: huge, zero and missing dt are clamped as upstream tick() does.
  let now = 99999;
  for (const dt of [0, 5, NaN, undefined, 0.05]) {
    const e = core.step(now, dt, {});
    core.frame(e);
    for (const L of core.layers) assert.ok(allFinite(L.cur));
    now += 16;
  }
});

test('speech level 1 opens the mouth above 0.9; level 0 closes it below 0.1 within 300 ms', () => {
  const core = makeCore();
  run(core, 30, now => ({ speech: { level: 1, vowel: 'a', at: now } }));
  let f = core.frame();
  assert.ok(alphaOf(f, 'mouth_open') > 0.9, 'open-mouth alpha ' + alphaOf(f, 'mouth_open'));
  assert.ok(core.lastFrame.mouthOpen > 0.9);
  let closedAt = null;
  run(core, 18, now => ({ speech: { level: 0, vowel: null, at: now } }), (e, now, i) => {
    f = core.frame(e);
    if (closedAt === null && alphaOf(f, 'mouth_open') < 0.1) closedAt = (i + 1) * DT * 1000;
  }, START + 30 * DT * 1000);
  assert.ok(closedAt !== null && closedAt <= 300, 'closed after ' + closedAt + ' ms');
  assert.ok(alphaOf(f, 'mouth_close') > 0.9, 'the closed mouth shows again');
});

test('speech is held until the next value; only a lost zero falls back to LIP_SYNC.staleMs', () => {
  // websocket-client.js sends one level per playback buffer, at its start, and
  // explicit zeros when playback stops. The level must hold for the whole buffer.
  assert.equal(Core.LIP_SYNC.staleMs, 5000);
  const b = makeCore();
  b.step(START, DT, {});
  b.setSpeech(1, 'a');
  let minAlpha = 1;
  const held = run(b, Math.round(2.9 * FPS), null, (e, now) => {   // 2.9 s: longer than the longest recorded buffer
    if (now - START >= 150) minAlpha = Math.min(minAlpha, alphaOf(b.frame(e), 'mouth_open'));
  }, START + DT * 1000);
  assert.ok(minAlpha > 0.9, 'open for the whole 2.9 s buffer, min alpha ' + minAlpha);
  // The client's zero at the end of playback closes it within 300 ms.
  b.setSpeech(0, null);
  let closedAt = null;
  const closed = run(b, 18, null, (e, now, i) => {
    if (closedAt === null && alphaOf(b.frame(e), 'mouth_open') < 0.1) closedAt = (i + 1) * DT * 1000;
  }, held.now);
  assert.ok(closedAt !== null && closedAt <= 300, 'closed ' + closedAt + ' ms after the zero');
  // Safety net for a lost zero: explicit inputs stamped once stay open up to staleMs, then close.
  const a = makeCore();
  const at = { speech: { level: 1, vowel: 'a', at: START } };
  const r = run(a, Math.round(4.5 * FPS), () => at);
  assert.ok(alphaOf(a.frame(), 'mouth_open') > 0.9, 'still open 4.5 s after the stamp');
  run(a, FPS, () => at, null, r.now);
  assert.ok(alphaOf(a.frame(), 'mouth_open') < 0.1, 'closed once the stamp is older than staleMs');
  // A missing timestamp is stale, and so is one far ahead of `now` (another clock).
  b.step(closed.now, DT, { speech: { level: 1, vowel: 'a' } });
  assert.ok(b.lastFrame.mouthOpen < 0.1);
  const c = makeCore();
  run(c, FPS, now => ({ speech: { level: 1, vowel: 'a', at: now + 10000 } }));
  assert.ok(c.lastFrame.mouthOpen < 0.01, 'a stamp 10 s in the future does not hold the mouth open');
  // Speech set before the first step counts from the first step.
  const d = makeCore();
  d.setSpeech(1, 'a');
  run(d, 30, null, null, 5e6);
  assert.ok(alphaOf(d.frame(), 'mouth_open') > 0.9);
});

// Every response.output_audio.delta of the A0 recording (tests/fixtures/xai/realtime_events.json,
// grok-voice-3.0): [arrival time in s, audio_duration_ms]. 32 buffers, 61 to 2874 ms, median 489 ms.
const RECORDED_BUFFERS = [[7.386, 489], [7.386, 61], [7.59, 856], [7.793, 672], [7.797, 703], [7.885, 581], [7.885, 61],
  [7.885, 84], [7.953, 489], [7.959, 917], [7.959, 336], [7.959, 61], [7.959, 105], [11.494, 489], [11.681, 703],
  [11.681, 214], [11.869, 672], [11.869, 61], [11.869, 89], [12.371, 489], [12.501, 917], [12.561, 397], [12.561, 581],
  [12.632, 978], [12.75, 1682], [12.75, 244], [12.832, 1896], [12.879, 1039], [12.888, 886], [13.017, 2874],
  [13.017, 91], [13.017, 69]];

test('recorded Grok Voice 3.0 buffer timeline: the mouth stays open while audio plays and closes in silence', () => {
  // websocket-client.js playNextAudio(): a buffer starts when it arrives or when the
  // previous one ends; onVolumeChange(level) once at its start; zeros at +0, +100 and
  // +200 ms when the queue runs dry. app.js: lipSyncValue = 0.1*prev + 0.9*volume,
  // then activeAvatar.setLipSync(lipSyncValue, vowel), which calls core.setSpeech().
  const calls = [], playing = [];
  let end = 0;
  RECORDED_BUFFERS.forEach(([t, dur], i) => {
    const start = Math.max(t * 1000, end);
    calls.push({ t: start, v: 0.8, vowel: 'a' });
    playing.push([start, start + dur]);
    end = start + dur;
    const next = RECORDED_BUFFERS[i + 1];
    if (!next || next[0] * 1000 > end) for (const k of [0, 100, 200]) calls.push({ t: end + k, v: 0, vowel: null });
  });
  calls.sort((x, y) => x.t - y.t);
  const core = makeCore({ auto: { blink: false } });
  let lip = 0, ci = 0, audioFrames = 0, openFrames = 0, quietFrames = 0, quietOpen = 0;
  for (let now = RECORDED_BUFFERS[0][0] * 1000 - 500; now < end + 1000; now += DT * 1000) {
    while (ci < calls.length && calls[ci].t <= now) { lip = lip * 0.1 + calls[ci].v * 0.9; core.setSpeech(lip, calls[ci].vowel); ci++; }
    const a = alphaOf(core.frame(core.step(now, DT, {})), 'mouth_open');
    if (playing.some(([s, en]) => now >= s + 100 && now < en)) { audioFrames++; if (a > 0.5) openFrames++; }
    if (!playing.some(([s, en]) => now >= s && now < en + 300)) { quietFrames++; if (a >= 0.1) quietOpen++; }
  }
  assert.ok(audioFrames > 900 && quietFrames > 50, audioFrames + ' audio frames, ' + quietFrames + ' quiet frames');
  assert.ok(openFrames / audioFrames > 0.98, 'open in ' + openFrames + ' of ' + audioFrames + ' frames while audio plays');
  assert.equal(quietOpen, 0, 'open in silence');
});

test('vowels shape the mouth: i/e widen, o/u round and shrink, a unchanged', () => {
  const expected = { a: [0, 1], i: [0.45, 1], e: [0.30, 1], o: [-0.25, 0.92], u: [-0.40, 0.92], A: [0, 1] };
  for (const [vowel, [form, scale]] of Object.entries(expected)) {
    const core = makeCore();
    const { e } = run(core, 60, now => ({ speech: { level: 1, vowel, at: now } }));
    assert.ok(Math.abs(e.mouthForm - form) < 0.01, vowel + ' mouthForm ' + e.mouthForm);
    assert.ok(Math.abs(e.mouthScale - scale) < 0.01, vowel + ' mouthScale ' + e.mouthScale);
    const after = run(core, 60, now => ({ speech: { level: 0, vowel: null, at: now } }), null, START + 1000).e;
    assert.ok(Math.abs(after.mouthForm) < 0.01 && Math.abs(after.mouthScale - 1) < 0.01, vowel + ' returns to rest');
  }
  // Below the 0.08 gate nothing moves; the opening is (level - 0.08) / 0.6.
  const quiet = makeCore();
  assert.ok(run(quiet, 60, now => ({ speech: { level: 0.07, vowel: 'i', at: now } })).e.mouthForm < 0.001);
  const half = makeCore();
  assert.ok(Math.abs(run(half, 120, now => ({ speech: { level: 0.38, vowel: 'a', at: now } })).e.mouthOpen - 0.5) < 0.01);
});

test('a blink brings both eyes below 0.05 within 6 s (seeded RNG, simulated time)', () => {
  for (const seed of [1, 2, 3]) {
    const core = makeCore({ random: mulberry32(seed) });
    let closedAt = null, reopened = false, eyeAlpha = null, closeAlpha = null;
    run(core, 6 * FPS, null, (e, now, i) => {
      const f = core.frame(e);
      if (closedAt === null && e.eyeOpenL < 0.05 && e.eyeOpenR < 0.05) {
        closedAt = (i + 1) * DT * 1000;
        eyeAlpha = Math.max(alphaOf(f, 'eyewhite'), alphaOf(f, 'irides'), alphaOf(f, 'eyelash'));
        closeAlpha = Math.min(alphaOf(f, 'eye_close', 'L'), alphaOf(f, 'eye_close', 'R'));
      }
      if (closedAt !== null && e.eyeOpenL > 0.9 && e.eyeOpenR > 0.9) reopened = true;
    });
    assert.ok(closedAt !== null && closedAt <= 6000, 'seed ' + seed + ': eyes closed at ' + closedAt + ' ms');
    assert.ok(eyeAlpha < 0.05, 'seed ' + seed + ': open-eye layers alpha ' + eyeAlpha);
    assert.ok(closeAlpha > 0.95, 'seed ' + seed + ': closed-eye layers alpha ' + closeAlpha);
    assert.ok(reopened, 'seed ' + seed + ': the eyes open again');
  }
  // With blinking off the eyes stay open.
  const still = makeCore({ auto: { blink: false } });
  let minOpen = 1;
  run(still, 6 * FPS, null, e => { minOpen = Math.min(minOpen, e.eyeOpenL, e.eyeOpenR); });
  assert.ok(minOpen > 0.9, 'no blink when auto.blink is off: ' + minOpen);
});

test('pointer input moves angleX toward its sign', () => {
  const at = pointer => run(makeCore(), 90, () => ({ pointer })).e;
  const none = at(null), right = at({ x: 1, y: 0 }), left = at({ x: -1, y: 0 });
  assert.ok(right.angleX > 0 && left.angleX < 0, 'signs ' + right.angleX + ' ' + left.angleX);
  assert.ok(right.angleX > none.angleX && none.angleX > left.angleX);
  assert.ok(right.eyeX > none.eyeX && left.eyeX < none.eyeX, 'gaze follows too');
  const up = at({ x: 0, y: -1 });   // screen axes: y -1 is the top edge
  assert.ok(up.angleY > none.angleY, 'pointer above raises the head');
  // Without idle sway and random glances the gain is upstream's 0.9.
  const plain = makeCore({ auto: { idle: false, rand: false } });
  const e = run(plain, 120, () => ({ pointer: { x: 1, y: 0 } })).e;
  assert.ok(Math.abs(e.angleX - 0.9) < 0.01, 'angleX ' + e.angleX);
  // Off-screen values are clamped to 1.5 as upstream; non-finite ones mean "no pointer".
  assert.ok(Math.abs(run(makeCore({ auto: { idle: false, rand: false } }), 120, () => ({ pointer: { x: 9, y: 0 } })).e.angleX - 1) < 0.01);
  assert.ok(Math.abs(run(makeCore({ auto: { idle: false, rand: false } }), 120, () => ({ pointer: { x: NaN, y: 0 } })).e.angleX) < 0.001);
});

test('setPreset("smile") changes mouthForm; setPreset(null) restores neutral', () => {
  const core = makeCore({ auto: { blink: false } });   // the first blink (1.8 s) would land in the second run
  assert.equal(core.params.mouthForm, 0);
  assert.equal(core.setPreset('smile'), 'smile');
  assert.equal(core.params.mouthForm, 0.9);
  assert.equal(core.activePreset, 'smile');
  let e = run(core, 60).e;
  assert.ok(e.mouthForm > 0.85, 'evaluated mouthForm ' + e.mouthForm);
  assert.ok(e.eyeOpenL < 0.05 && e.eyeOpenR < 0.05, 'smile closes the eyes');
  assert.equal(core.setPreset('smile'), 'smile', 'setting the active preset again keeps it');
  assert.equal(core.setPreset('nonsense'), 'smile', 'unknown names are ignored');
  assert.equal(core.setPreset(null), null);
  assert.equal(core.params.mouthForm, 0);
  e = run(core, 60, null, null, START + 1000).e;
  assert.ok(Math.abs(e.mouthForm) < 0.05 && e.eyeOpenL > 0.9);
  // Upstream toggle semantics are kept under their own name.
  assert.equal(core.togglePreset('jito'), 'jito');
  assert.equal(core.params.mouthForm, -0.4);
  assert.equal(core.togglePreset('jito'), null);
  // Editing a parameter clears the preset, as moving an upstream slider does.
  core.setPreset('surprise');
  assert.equal(core.setParam('mouthForm', 0.333), true);
  assert.equal(core.params.mouthForm, 0.33, 'snapped to the slider step');
  assert.equal(core.activePreset, null);
  assert.equal(core.setParam('mouthForm', 7) && core.params.mouthForm, 1, 'clamped to the slider range');
  assert.equal(core.setParam('nope', 1), false);
});

/** Count full closures of both eyes (both below 0.05) over `ms` of simulated time. */
function eyeClosures(core, ms, start) {
  let n = 0, prev = 1;
  const r = run(core, Math.round(ms * FPS / 1000), null, e => {
    const v = Math.max(e.eyeOpenL, e.eyeOpenR);
    if (prev >= 0.05 && v < 0.05) n++;
    prev = v;
  }, start);
  return { n, now: r.now };
}

test('setMood: the preset look without its mouthOpen, blinking continues, holdMs, presets win', () => {
  // As editor presets, usume / surprise / winkL hold the mouth open in silence (upstream).
  // As moods the mouth stays closed in silence and lip sync still opens it.
  for (const name of ['usume', 'surprise', 'winkL']) {
    const preset = makeCore();
    preset.setPreset(name);
    assert.ok(alphaOf(preset.frame(run(preset, 3 * FPS).e), 'mouth_open') > 0.5, 'preset ' + name + ' opens the mouth (upstream)');
    const core = makeCore();
    assert.equal(core.setMood(name), name);
    assert.equal(core.activeMood, name);
    assert.equal(core.activePreset, null, 'a mood is not a preset');
    const silent = run(core, 3 * FPS);
    assert.ok(alphaOf(core.frame(silent.e), 'mouth_open') < 0.1, 'mood ' + name + ': mouth closed in silence');
    assert.equal(core.params.mouthOpen, 0, 'parameters are not changed');
    run(core, 30, now => ({ speech: { level: 1, vowel: 'a', at: now } }), null, silent.now);
    assert.ok(alphaOf(core.frame(), 'mouth_open') > 0.9, 'mood ' + name + ': lip sync opens the mouth');
  }
  // The look: the preset's eye, brow, mouthForm and irisScale values.
  const u = makeCore({ auto: { blink: false } });
  u.setMood('usume');
  let e = run(u, 60).e;
  assert.ok(Math.abs(e.eyeOpenL - 0.5) < 0.02 && Math.abs(e.brow - 0.35) < 0.02 && Math.abs(e.mouthForm - 0.8) < 0.02,
    'usume look: ' + [e.eyeOpenL, e.brow, e.mouthForm].join(' '));
  // Blinking continues during a mood; an active preset ('neutral' included) suspends it, as upstream.
  for (const name of ['usume', 'surprise', 'jito']) {
    const c = makeCore();
    c.setMood(name);
    assert.ok(eyeClosures(c, 10000).n >= 2, 'mood ' + name + ' still blinks');
  }
  const p = makeCore();
  p.setPreset('neutral');
  assert.equal(eyeClosures(p, 10000).n, 0, 'preset neutral suspends blinking (upstream)');
  // holdMs: cleared by the core clock, then the face returns to neutral.
  const h = makeCore({ auto: { blink: false } });
  assert.equal(h.setMood('smile', { holdMs: 20000 }), 'smile');
  let r = run(h, 19 * FPS);
  assert.equal(h.activeMood, 'smile', 'held for 19 s');
  assert.ok(r.e.mouthForm > 0.85 && r.e.eyeOpenL < 0.05, 'smile look');
  r = run(h, 2 * FPS, null, null, r.now);
  assert.equal(h.activeMood, null, 'cleared after 20 s');
  r = run(h, FPS, null, null, r.now);
  assert.ok(Math.abs(r.e.mouthForm) < 0.05 && r.e.eyeOpenL > 0.9, 'back to neutral');
  // Offsets on top of tuned parameters: clearing the mood restores the tuning.
  const t = makeCore({ auto: { blink: false } });
  t.setParam('irisScale', 0.9);
  t.setMood('surprise');
  r = run(t, 60);
  assert.ok(Math.abs(r.e.irisScale - 0.6) < 0.02, 'surprise shrinks the iris from 0.9: ' + r.e.irisScale);
  assert.equal(t.setMood(null), null);
  assert.ok(Math.abs(run(t, 60, null, null, r.now).e.irisScale - 0.9) < 0.02, 'tuning restored');
  // An explicit preset wins over the mood; names: unknown ignored, 'neutral' / null / '' clear.
  const q = makeCore({ auto: { blink: false } });
  q.setMood('smile');
  q.setPreset('jito');
  r = run(q, 60);
  assert.ok(Math.abs(r.e.mouthForm + 0.4) < 0.02, 'preset jito wins: ' + r.e.mouthForm);
  q.setPreset(null);
  assert.ok(run(q, 60, null, null, r.now).e.mouthForm > 0.85, 'the mood shows again');
  assert.equal(q.setMood('happy'), 'smile', 'unknown names are ignored');
  assert.equal(q.setMood('neutral'), null);
  q.setMood('jito');
  assert.equal(q.setMood(''), null);
});

test('a clock that jumps backwards does not stall blinks, glances, the mood hold or held speech', () => {
  const core = makeCore({ random: mulberry32(5), auto: { idle: false } });
  const first = eyeClosures(core, 20000, 5e6);
  // The avatar restarts its clock at 0 (upstream's simulation clock never goes back).
  const angles = [];
  let second = 0, prev = 1;
  run(core, 20 * FPS, null, (e, now, i) => {
    const v = Math.max(e.eyeOpenL, e.eyeOpenR);
    if (prev >= 0.05 && v < 0.05) second++;
    prev = v;
    if (i % FPS === 0) angles.push(Math.round(e.angleX * 100));
  }, 0);
  assert.ok(first.n >= 3, 'blinks before the jump: ' + first.n);
  assert.ok(second >= 3, 'blinks in the 20 s after the clock restarts: ' + second);
  assert.ok(new Set(angles).size >= 5, 'random glances continue: ' + angles.join(','));
  // The mood hold keeps its remaining time across the jump.
  const m = makeCore({ auto: { blink: false } });
  m.setMood('jito', { holdMs: 3000 });
  run(m, FPS, null, null, 5e6);                 // 1 s held
  let r = run(m, 1.5 * FPS, null, null, 0);    // clock restarts: 2.5 s held in all
  assert.equal(m.activeMood, 'jito');
  r = run(m, FPS, null, null, r.now);           // 3.5 s
  assert.equal(m.activeMood, null);
  // A level held through setSpeech() stays fresh across the jump.
  const s = makeCore();
  run(s, 10, null, null, 5e6);
  s.setSpeech(1, 'a');
  run(s, 30, null, null, 0);
  assert.ok(alphaOf(s.frame(), 'mouth_open') > 0.9);
});

test('applySettings validates against the PSD fingerprint and applies anchors and parameters', () => {
  const core = makeCore();
  assert.equal(core.modelId, RigRuntime.fingerprint(built.bytes.buffer.slice(built.bytes.byteOffset, built.bytes.byteOffset + built.bytes.byteLength)));
  const base = core.baseAnchors.mouth;
  const layers = core.layers.map(L => ({ id: L.id, visible: true, opacity: 1, depth: L.depth }));
  const hidden = layers.find(r => r.id.endsWith(':earwear'));
  hidden.visible = false;
  const settings = {
    format: 'anime25d-settings', version: 2, app: 'Anime2.5DRig 2.0.0', modelId: built.id, modelName: 'synthetic',
    params: Object.assign({}, Core.DEFAULTS, { mouthForm: 0.5, physAmp: 1.5 }), preset: null,
    auto: { idle: true, blink: true, rand: true, talk: true, mouse: false, phys: true }, background: 'green',
    layers: layers.slice().reverse(), anchors: { mouth: { dx: 5, dy: -3 }, eyeLClose: { dy: 2 } }
  };
  const before = core.params;
  // Wrong PSD: the B8 mismatch toast case. Nothing changes.
  const mismatch = core.applySettings(Object.assign({}, settings, { modelId: 'ffff-0-0' }));
  assert.equal(mismatch.ok, false);
  assert.equal(mismatch.reason, 'model-mismatch');
  assert.deepEqual(core.params, before);
  assert.equal(core.anchors.mouth.cx, base.cx);
  assert.equal(core.applySettings({ format: 'something-else' }).reason, 'format');
  assert.equal(core.applySettings('{not json').reason, 'format');
  assert.equal(core.applySettings(null).reason, 'format');
  const invalid = core.applySettings(Object.assign({}, settings, { params: { mouthForm: 'wide' } }));
  assert.equal(invalid.reason, 'invalid');
  assert.ok(invalid.message.length > 0);
  assert.deepEqual(core.params, before);
  // Valid file.
  const ok = core.applySettings(JSON.stringify(settings));
  assert.deepEqual(ok, { ok: true, reason: null, missingLayers: 0, unknownLayers: 0, preset: null, background: 'green' });
  assert.equal(core.params.mouthForm, 0.5);
  assert.equal(core.current.physAmp, 1.5, 'applied at once, as upstream copies T into cur');
  assert.equal(core.anchors.mouth.cx, base.cx + 5);
  assert.equal(core.anchors.mouth.y0, base.y0 - 3);
  assert.equal(core.anchors.eyeL.closeY, core.baseAnchors.eyeL.closeY + 2);
  assert.deepEqual(core.anchorOffsets, { eyeLClose: { dy: 2 }, mouth: { dx: 5, dy: -3 } });
  assert.deepEqual(core.layers.map(L => L.id), layers.map(r => r.id).reverse(), 'saved layer order applied');
  assert.equal(core.frame(run(core, 2).e).items.some(it => it.L.bn === 'earwear'), false, 'hidden layer is not drawn');
  assert.equal(core.auto.mouse, true, 'auto toggles are not applied by default');
  assert.equal(core.auto.talk, false);
  // Opt-in auto toggles; a file for another PSD with anyModel; unknown layer ids.
  const other = makeCore();
  const loose = other.applySettings(Object.assign({}, settings, { modelId: 'x', layers: [{ id: '99:ghost', visible: true, opacity: 1, depth: 1 }] }), { anyModel: true, auto: true });
  assert.equal(loose.ok, true);
  assert.equal(loose.unknownLayers, 1);
  assert.equal(loose.missingLayers, other.layers.length);
  assert.equal(other.auto.mouse, false);
  // Anchor offsets can also be set directly.
  assert.deepEqual(other.setAnchorOffsets({ face: { dx: 1.234 } }), { face: { dx: 1.23 } });
  assert.equal(other.anchors.face.cx, other.baseAnchors.face.cx + 1.23);
});

test('frame() output drives the vendored renderer.js (mock WebGL)', () => {
  const gl = mockGl();
  const renderer = RigRenderer.create(gl);
  const core = makeCore();
  for (const L of core.layers) {
    const m = core.mesh(L);
    renderer.upload(L, { positions: m.positions, uvs: m.uvs, indices: m.indices, image: m.img });
    assert.ok(L.vboPos && L.tex && L.nIdx === L.idx.length, 'uploaded ' + L.id);
  }
  const e = run(core, 30, now => ({ speech: { level: 1, vowel: 'a', at: now } })).e;
  const f = core.frame(e);
  assert.equal(f.width, 512);
  assert.equal(f.height, 512);
  assert.deepEqual(f.background, [0, 0, 0, 0]);
  assert.deepEqual(f.masks.map(m => m.side), ['L', 'R']);
  assert.ok(f.masks.every(m => m.L.bn === 'eyewhite'));
  assert.deepEqual(f.items.filter(it => it.clip).map(it => it.L.bn + ':' + it.clip), ['irides:L', 'irides:R']);
  gl.calls.length = 0;
  for (const L of f.updated) renderer.positions(L, L.cur);
  const subData = gl.calls.filter(c => c[0] === 'bufferSubData');
  assert.equal(subData.length, f.updated.length);
  assert.ok(subData.every((c, i) => c[3] === f.updated[i].cur));
  renderer.draw(f);
  const draws = gl.calls.filter(c => c[0] === 'drawElements');
  assert.equal(draws.length, f.masks.length + f.items.length, 'one draw per mask and per item');
  assert.deepEqual(draws.map(c => c[2]), f.masks.map(m => m.L.nIdx).concat(f.items.map(it => it.L.nIdx)));
  // Mask failure: draw throws, and the documented retry without masks works.
  const broken = mockGl({ framebufferIncomplete: true });
  const r2 = RigRenderer.create(broken);
  for (const L of core.layers) { const m = core.mesh(L); r2.upload(L, { positions: m.positions, uvs: m.uvs, indices: m.indices, image: m.img }); }
  const f2 = core.frame(core.step(core.time + 16, DT, {}));
  assert.throws(() => r2.draw(f2));
  f2.masks = [];
  r2.draw(f2);
  for (const L of core.layers) { renderer.dispose(L); assert.equal(L.tex, null); }
});

test('same seed gives the same animation; the RNG drives glances and blinks', () => {
  const a = makeCore({ random: mulberry32(7) }), b = makeCore({ random: mulberry32(7) }), c = makeCore({ random: mulberry32(8) });
  let differs = false;
  run(a, 300, null, (e, now) => {
    const eb = b.step(now, DT, {}), ec = c.step(now, DT, {});
    assert.deepEqual(eb, e);
    if (Math.abs(ec.angleX - e.angleX) > 1e-6) differs = true;
    a.frame(e); b.frame(eb);
  });
  for (let i = 0; i < a.layers.length; i++) assert.deepEqual(Array.from(b.layers[i].cur), Array.from(a.layers[i].cur));
  assert.ok(differs, 'a different seed gives different glances');
});

test('static API: ranges, presets, companion defaults, errors', () => {
  assert.deepEqual(Object.keys(Core.RANGES), Object.keys(Core.PARAMS));
  for (const [k, [lo, hi]] of Object.entries(Core.RANGES)) assert.ok(Core.DEFAULTS[k] >= lo && Core.DEFAULTS[k] <= hi, k);
  for (const [name, p] of Object.entries(Core.PRESETS)) for (const [k, v] of Object.entries(p)) {
    assert.ok(v >= Core.RANGES[k][0] && v <= Core.RANGES[k][1], name + '.' + k);
  }
  assert.deepEqual(Core.PRESET_ORDER, RigRuntime.PRESETS);
  assert.deepEqual(Core.AUTO_DEFAULTS, { idle: true, blink: true, rand: true, talk: false, mouse: true, mic: false, phys: true, cam: false });
  assert.deepEqual(makeCore().auto, Core.AUTO_DEFAULTS);
  assert.equal(Core.SOURCE.commit, '7ddbd9943ea3152561b3dc8348fd752c850f3e95');
  assert.ok(Object.isFrozen(Core.RANGES) && Object.isFrozen(Core.RANGES.angleX));
  assert.equal(Core.translateWarning('空のレイヤー "nose" をスキップしました'), 'Skipped empty layer "nose".');
  assert.equal(Core.translateWarning('未知のレイヤー名 "cape" — 体に追従させます'), 'Unknown layer name "cape": it follows the body.');
  assert.equal(Core.translateWarning('face レイヤーがありません — キャンバス中央を顔とみなします'), 'No face layer: the centre of the canvas is used as the face.');
  assert.equal(Core.translateWarning('目のアンカーが不完全です（eyewhite/irides を確認）'), 'Eye anchors are incomplete (check the eyewhite and irides layers).');
  assert.equal(Core.translateWarning('mouth_open / mouth_close がありません'), 'No mouth_open or mouth_close layer.');
  assert.equal(Core.translateWarning('something new'), 'something new');
  assert.throws(() => Core.create(null), /invalid rig/);
  assert.throws(() => Core.create({ canvas: { w: 10, h: 10 }, layers: [], anchors: {} }), /invalid rig/);
  assert.equal(makeCore().setAuto('mic', true), false, 'devices are not part of the core');
  // The lip-sync constants can be tuned per instance.
  const tuned = makeCore({ lipSync: { gate: 0.5, vowels: { i: { form: 0.1 } } } });
  const e = run(tuned, 60, now => ({ speech: { level: 0.4, vowel: 'i', at: now } })).e;
  assert.ok(e.mouthOpen < 0.001, 'level below the tuned gate');
  assert.equal(Core.LIP_SYNC.gate, 0.08, 'defaults unchanged');
});

/** Minimal WebGL1 stand-in: records calls, returns objects for handles. */
function mockGl(opts) {
  const o = opts || {};
  const calls = [];
  const consts = { NO_ERROR: 0, FRAMEBUFFER_COMPLETE: 36053 };
  let next = 1000;
  const handle = kind => ({ kind, n: next++ });
  const impl = {
    calls,
    createShader: () => handle('shader'), createProgram: () => handle('program'), createTexture: () => handle('texture'),
    createBuffer: () => handle('buffer'), createFramebuffer: () => handle('framebuffer'),
    getShaderParameter: () => true, getProgramParameter: () => true, getAttachedShaders: () => [],
    getShaderInfoLog: () => '', getProgramInfoLog: () => '', getAttribLocation: (p, n) => (n === 'aPos' ? 0 : 1),
    getUniformLocation: (p, n) => ({ uniform: n }), getError: () => 0,
    checkFramebufferStatus: () => (o.framebufferIncomplete ? 36054 : 36053)
  };
  return new Proxy(impl, {
    get(target, prop) {
      if (prop in target) {
        const v = target[prop];
        return typeof v === 'function' ? (...args) => { calls.push([prop, ...args]); return v(...args); } : v;
      }
      if (typeof prop === 'string' && /^[A-Z0-9_]+$/.test(prop)) {
        if (!(prop in consts)) consts[prop] = 0x8000 + Object.keys(consts).length;
        return consts[prop];
      }
      if (typeof prop === 'string') return (...args) => { calls.push([prop, ...args]); };
      return undefined;
    }
  });
}

test('checkSettings: the applySettings checks without a loaded character (B8 import)', () => {
  const settings = {
    format: 'anime25d-settings', version: 2, modelId: built.id, params: { mouthForm: 0.5 },
    layers: [{ id: '0:face', visible: true, opacity: 1, depth: 1 }], anchors: { mouth: { dy: 2 } }
  };
  assert.deepEqual(Core.checkSettings(settings, built.id), { ok: true, reason: null });
  assert.deepEqual(Core.checkSettings(JSON.stringify(settings), built.id), { ok: true, reason: null });
  // Same reason codes as core.applySettings for every kind of bad file.
  const core = makeCore();
  const cases = [
    [Object.assign({}, settings, { modelId: 'ffff-0-0' }), 'model-mismatch'],
    [{ name: 'not-settings', version: '1.0.0' }, 'format'],
    [{}, 'format'],
    [[settings], 'format'],
    [null, 'format'],
    ['{not json', 'format'],
    [Object.assign({}, settings, { version: 3 }), 'format'],
    [Object.assign({}, settings, { params: { mouthForm: 'wide' } }), 'invalid'],
    [Object.assign({}, settings, { layers: [{ id: '0:face', visible: 'yes', opacity: 1, depth: 1 }] }), 'invalid'],
    [Object.assign({}, settings, { layers: 'none' }), 'invalid'],
    [Object.assign({}, settings, { auto: { blink: 1 } }), 'invalid'],
    [Object.assign({}, settings, { anchors: { mouth: { dy: 'up' } } }), 'invalid']
  ];
  for (const [value, reason] of cases) {
    const r = Core.checkSettings(value, built.id);
    assert.equal(r.ok, false, JSON.stringify(value));
    assert.equal(r.reason, reason, JSON.stringify(value));
    assert.ok(typeof r.message === 'string' && r.message.length > 0);
    assert.equal(core.applySettings(value).reason, reason, 'same reason as applySettings: ' + JSON.stringify(value));
  }
  // anyModel: the shape check alone (what the creator runs before it has the fingerprint).
  assert.equal(Core.checkSettings(Object.assign({}, settings, { modelId: 'other' }), '', { anyModel: true }).ok, true);
  assert.equal(Core.checkSettings({ format: 'x' }, '', { anyModel: true }).reason, 'format');
});

test('createFingerprint over chunks equals RigRuntime.fingerprint of the whole file', () => {
  const bytes = new Uint8Array(built.bytes);
  const whole = RigRuntime.fingerprint(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength));
  assert.equal(whole, built.id);
  assert.equal(Core.createFingerprint().update(bytes).digest(), whole);
  const random = mulberry32(7);
  for (let round = 0; round < 3; round++) {
    const fp = Core.createFingerprint();
    for (let at = 0; at < bytes.length;) {
      const size = 1 + Math.floor(random() * 70000);
      fp.update(bytes.subarray(at, at + size));
      at += size;
    }
    assert.equal(fp.digest(), whole);
  }
  // ArrayBuffer and DataView chunks work too; no bytes is the empty-file fingerprint.
  const half = Math.floor(bytes.length / 2);
  const copy = bytes.slice();
  assert.equal(Core.createFingerprint().update(copy.buffer.slice(0, half)).update(new DataView(copy.buffer, half)).digest(), whole);
  assert.equal(Core.createFingerprint().digest(), RigRuntime.fingerprint(new ArrayBuffer(0)));
});
