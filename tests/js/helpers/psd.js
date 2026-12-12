'use strict';
// Shared Node helpers for the character rig tests and tests/js/inspect_fixture.js.
// Local code, not from upstream. Not a test file (no *.test.js name), so
// `node --test` never runs it on its own.
//
// rigFromPsdBytes() repeats the steps of upstream Anime2.5DRig lib/psd-worker.js
// (commit 7ddbd9943ea3152561b3dc8348fd752c850f3e95) with the vendored files:
// validate the header, fingerprint the raw bytes, a cheap structure pass,
// the full read, cleanPsdLayers, buildRig with the built-in generic parts.
// One difference: the second read keeps skipCompositeImageData:true, because the
// rig never uses the composite (upstream decodes it only for its PSD export).
const fs = require('node:fs');
const path = require('node:path');

const VENDOR = path.resolve(__dirname, '..', '..', '..', 'static', 'vendor', 'anime25drig');
const agPsd = require(path.join(VENDOR, 'ag-psd.min.js'));
const Rigger = require(path.join(VENDOR, 'rigger.js'));
const RigRuntime = require(path.join(VENDOR, 'runtime.js'));
const GenericParts = require(path.join(VENDOR, 'genericparts.js'));

// The fake canvas factory from upstream lib/psd-worker.js: every layer's pixels
// become plain {width, height, data: Uint8ClampedArray} objects.
agPsd.initializeCanvas(undefined, (width, height) => ({ width, height, data: new Uint8ClampedArray(width * height * 4) }));

const READ_OPTIONS = { useImageData: true, skipThumbnail: true, skipCompositeImageData: true };

/** Port of upstream app.js genericOpts(), built-in data only: {eyeL, eyeR, mouth}. */
function genericParts() {
  return { eyeL: GenericParts.get('eyeL'), eyeR: GenericParts.get('eyeR'), mouth: GenericParts.get('mouth') };
}

/** Node Buffer / Uint8Array -> a standalone ArrayBuffer with exactly those bytes. */
function toArrayBuffer(bytes) {
  if (bytes instanceof ArrayBuffer) return bytes;
  return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
}

/**
 * Parse PSD bytes and build the rig the way the companion's worker will.
 * opts.generic: true (default) synthesises missing closed eyes / mouth from
 * GenericParts; false builds without them.
 * Returns {rig, pre, id, psd}. Throws upstream's (Japanese) errors unchanged.
 */
function rigFromPsdBytes(bytes, opts) {
  const o = Object.assign({ generic: true }, opts);
  const buffer = toArrayBuffer(bytes);
  RigRuntime.validateHeader(buffer);
  const id = RigRuntime.fingerprint(buffer);
  Rigger.validatePsd(agPsd.readPsd(new Uint8Array(buffer), Object.assign({}, READ_OPTIONS, { skipLayerImageData: true })));
  const psd = agPsd.readPsd(new Uint8Array(buffer), READ_OPTIONS);
  const pre = Rigger.cleanPsdLayers(psd);
  const rig = Rigger.buildRig(psd, o.generic ? { generic: genericParts() } : {});
  return { rig, pre, id, psd };
}

function rigFromPsdFile(file, opts) {
  return rigFromPsdBytes(fs.readFileSync(file), opts);
}

/** Write an ag-psd document object to PSD bytes (Uint8Array), as upstream's psd test does. */
function writePsdBytes(psd) {
  const out = agPsd.writePsd(psd, { generateThumbnail: false });
  return new Uint8Array(out.buffer ? out.buffer.slice(out.byteOffset || 0, (out.byteOffset || 0) + out.byteLength) : out);
}

module.exports = { VENDOR, agPsd, Rigger, RigRuntime, GenericParts, genericParts, toArrayBuffer, rigFromPsdBytes, rigFromPsdFile, writePsdBytes };
