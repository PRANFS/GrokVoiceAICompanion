'use strict';
// Synthetic See-Through-style character for the rig core tests. Local code, not
// from upstream; built like upstream tests/rigger.test.js (solid-colour layers in
// the ag-psd document shape), then written to real PSD bytes with the vendored
// ag-psd and read back through the same steps as the PSD worker.
const { writePsdBytes, rigFromPsdBytes } = require('./psd.js');

/**
 * One layer made of solid rectangles, in canvas coordinates. The layer's box is
 * the union of the rectangles, so one layer can hold both eyes the way
 * See-Through's single "eyewhite" / "irides" layers do.
 */
function rectsLayer(name, rects, rgb) {
  const left = Math.min(...rects.map(r => r[0])), top = Math.min(...rects.map(r => r[1]));
  const right = Math.max(...rects.map(r => r[0] + r[2])), bottom = Math.max(...rects.map(r => r[1] + r[3]));
  const width = right - left, height = bottom - top;
  const data = new Uint8ClampedArray(width * height * 4);
  for (const [x0, y0, w, h] of rects) {
    for (let y = y0 - top; y < y0 - top + h; y++) {
      for (let x = x0 - left; x < x0 - left + w; x++) {
        const i = (y * width + x) * 4;
        data[i] = rgb[0]; data[i + 1] = rgb[1]; data[i + 2] = rgb[2]; data[i + 3] = 255;
      }
    }
  }
  return { name, left, top, right, bottom, imageData: { width, height, data } };
}

/**
 * 512 x 512 character with See-Through V3 tag names, bottom-to-top painter
 * order. "mouth" is See-Through's raw name (Rigger renames it mouth_open). There
 * is no eye_close or mouth_close, so buildRig synthesises both from the
 * built-in generic parts, as it will for real See-Through output.
 */
function syntheticPsd() {
  return {
    width: 512,
    height: 512,
    children: [
      rectsLayer('back hair', [[120, 60, 272, 330]], [70, 50, 60]),
      rectsLayer('topwear', [[130, 330, 252, 182]], [40, 60, 160]),
      rectsLayer('neck', [[226, 290, 60, 60]], [240, 205, 185]),
      rectsLayer('face', [[156, 100, 200, 210]], [250, 222, 205]),
      rectsLayer('eyewhite', [[186, 190, 50, 22], [276, 190, 50, 22]], [255, 255, 255]),
      rectsLayer('irides', [[201, 191, 20, 20], [291, 191, 20, 20]], [40, 90, 200]),
      rectsLayer('eyelash', [[182, 184, 58, 8], [272, 184, 58, 8]], [30, 20, 20]),
      rectsLayer('eyebrow', [[186, 165, 50, 8], [276, 165, 50, 8]], [60, 40, 40]),
      rectsLayer('mouth', [[236, 260, 40, 14]], [180, 60, 60]),
      rectsLayer('front hair', [[150, 80, 212, 80]], [80, 60, 70]),
      rectsLayer('earwear', [[148, 250, 8, 40], [356, 250, 8, 40]], [230, 200, 60])
    ]
  };
}

/** {rig, pre, id, psd, bytes} for the synthetic character, through real PSD bytes. */
function syntheticRig(opts) {
  const bytes = writePsdBytes(syntheticPsd());
  return Object.assign({ bytes }, rigFromPsdBytes(bytes, opts));
}

/** Small seeded RNG (mulberry32) for deterministic blink and glance timers. */
function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

module.exports = { rectsLayer, syntheticPsd, syntheticRig, mulberry32 };
