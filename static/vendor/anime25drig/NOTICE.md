# Vendored: Anime2.5DRig

This folder holds unmodified files from **Anime2.5DRig** by hakoniwa (MIT).

| | |
|---|---|
| Source | https://github.com/852wa/Anime2.5DRig |
| Commit | `7ddbd9943ea3152561b3dc8348fd752c850f3e95` |
| Retrieved | 2026-12-10, from `https://raw.githubusercontent.com/852wa/Anime2.5DRig/7ddbd9943ea3152561b3dc8348fd752c850f3e95/<path>` |
| Verified | Each file's git blob SHA-1, `sha1("blob <size>\0" + bytes)`, matches the commit's tree from `https://api.github.com/repos/852wa/Anime2.5DRig/git/trees/7ddbd9943ea3152561b3dc8348fd752c850f3e95?recursive=1` |

## Files

The files are byte-for-byte identical to upstream. They have not been reformatted, minified, or edited, and they use LF line endings as upstream does.

| File here | Upstream path | Bytes | Git blob SHA-1 | SHA-256 |
|---|---|---:|---|---|
| `rigger.js` | `lib/rigger.js` | 35524 | `579d550897bad0c5d3d47b849464323e54d3c77e` | `52edffbafdda0ffde9a0e4ddbd1ef43aabadc3cb1767f4da84d39bda332c2b86` |
| `runtime.js` | `lib/runtime.js` | 9042 | `2f92839c125e0f5c304cea6ff7d4d021f21f977e` | `4723921832215e6a6d09285c3aeb7bf3617d04a01834278fc81fb42ccd19c7f0` |
| `renderer.js` | `lib/renderer.js` | 6935 | `f26a984ac191b2d84f604a4e2f982dfab61179e2` | `3e2b7db3a62f35b5ed8beedb777138cac53e449f35f8b1b48095a00ca7f18d2b` |
| `genericparts.js` | `lib/genericparts.js` | 43370 | `e0ba7e9b33b89bc5c8431abd567a796737bf12d0` | `a165e6271ca7e177d99beb658a5961a60780136785e3cd5580ed076ac752d166` |
| `ag-psd.min.js` | `lib/ag-psd.min.js` | 828929 | `0d348bac1c6f6043317cef9096d616b2951fea35` | `1df9691925fbd64bdc9f7e3e74a42733cc443ecee770df996f2349a7102c0fe6` |
| `LICENSE` | `LICENSE` | 1065 | `560026b612af27d4898ec9e22fb5a44b0f98615d` | `15183bfbec774052a5817a28eb03730c40ec941a642097b597f0c50092594adb` |

Two files in this folder are local and not from upstream:

- `NOTICE.md`: this file.
- `.gitattributes`: turns off end-of-line conversion for this folder (`* -text`), so a checkout with `core.autocrlf=true` cannot rewrite the vendored files to CRLF.

### Not vendored

Everything else at that commit was left out on purpose: `lib/app.js`, `lib/app.css`, `lib/psd-worker.js` (this project writes its own worker), `lib/devices.js`, `lib/face-features.js`, `lib/obs-sync.js`, `lib/recorder.js`, `lib/vendor/face_mesh/`, `index.html`, `obs_server.py`, `start_obs.bat`, `eye_close.psd` and `mouth_close.psd` (the built-in data in `genericparts.js` is used instead), and the sample PSDs `sample.psd` and `sample2.psd`. Upstream's README says the sample art belongs to its authors.

### Tests copied from upstream

| File | Upstream path | Upstream blob SHA-1 | Change |
|---|---|---|---|
| `tests/js/vendor/rigger.test.js` | `tests/rigger.test.js` | `8ef96087caba4f3a601224458ebf15d6c851fedd` | Only the `require` path: `../lib/rigger.js` became `../../../static/vendor/anime25drig/rigger.js`. |
| `tests/js/vendor/runtime.test.js` | `tests/runtime.test.js` | `c88a57c10eeae88db4fe478ecf947b5bd10da751` | Only the `require` path: `../lib/runtime.js` became `../../../static/vendor/anime25drig/runtime.js`. |
| `tests/js/vendor/index.js` | none (local file) | | Runs the two scripts above under `node:test`, because Node 22 runs a directory argument of `node --test` as a module (`index.js`) rather than searching it for test files. |

The tests need no fixtures and no other upstream files.

## Local changes

None. The vendored files are unmodified.

Prefer wrapping a vendored file to editing it. If one ever has to be edited, list it here with the date, the reason, and the new SHA-256, and keep the upstream SHA in the table above.

## Licence: Anime2.5DRig

MIT. The text below is the upstream `LICENSE` file, also kept in this folder as `LICENSE`.

```text
MIT License

Copyright (c) 2026 hakoniwa

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Licence: ag-psd (inside `ag-psd.min.js`)

`ag-psd.min.js` is a browserify standalone build of [ag-psd](https://github.com/Agamnentzar/ag-psd) by Agamnentzar, which sets the global `agPsd`. Despite its name it is not minified. The file has no licence header and no version string.

**Bundled version: ag-psd 31.0.2**, identified by comparing the bundle with the ag-psd sources on GitHub. The bundle contains the 31.0.2 changes (commit `387049670cb89b88fb8fe1b7c01aeacf98dd2e3b`, whose `package.json` says `31.0.2`): the `'totalMemoryLimit' in reader` check, the `Invalid layer size` and `Invalid realMask size` checks, and the ten-entry `colorModes` list. It does not contain the 31.0.3 change (it still throws `Invalid utf-16 BOM` in the engine-data parser) or anything from 32.0.0 or later.

ag-psd is MIT. The text below is ag-psd's `LICENSE` at that commit, from `https://raw.githubusercontent.com/Agamnentzar/ag-psd/387049670cb89b88fb8fe1b7c01aeacf98dd2e3b/LICENSE`.

```text
The MIT License (MIT)

Copyright (c) 2016 Agamnentzar

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.



Any image or brush files included in this repository are not covered by this
license and belong to their copyright holders.
```

### Third-party code inside the ag-psd bundle

The browserify build also contains the following code. Their notices are kept inline in `ag-psd.min.js` where the authors put them. The full licence texts below were fetched from each project's GitHub repository on 2026-12-10.

| Component | Version | Licence | Notice inside the bundle |
|---|---|---|---|
| [pako](https://github.com/nodeca/pako) (zlib port) | 2.1.0 (ag-psd's pinned dependency) | MIT; the files ported from zlib carry the zlib licence | The zlib licence comment ("(C) 1995-2013 Jean-loup Gailly and Mark Adler, (C) 2014-2017 Vitaly Puzrin and Andrey Tupitsin") at the top of each zlib module |
| [base64-js](https://github.com/beatgammit/base64-js) | 1.5.1 (ag-psd's pinned dependency) | MIT | none |
| [buffer](https://github.com/feross/buffer) (browserify's Node `Buffer` polyfill) | 5.x, not stated in the file | MIT | `The buffer module from node.js, for the browser. @author Feross Aboukhadijeh @license MIT` |
| [ieee754](https://github.com/feross/ieee754) (used by `buffer`) | not stated in the file | BSD-3-Clause | `ieee754. BSD-3-Clause License. Feross Aboukhadijeh` |
| ag-psd's JPEG decoder (`jpeg.ts`, "based on https://github.com/jpeg-js/jpeg-js") | part of ag-psd | Apache License 2.0, Copyright 2011 notmasteryet | The full Apache-2.0 notice comment with the licence URL, http://www.apache.org/licenses/LICENSE-2.0 |

#### pako (from `nodeca/pako` tag `2.1.0`)

```text
(The MIT License)

Copyright (C) 2014-2017 by Vitaly Puzrin and Andrei Tuputcyn

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

#### base64-js (from `beatgammit/base64-js` tag `v1.5.1`)

```text
The MIT License (MIT)

Copyright (c) 2014 Jameson Little

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

#### buffer (from `feross/buffer` tag `v5.7.1`)

```text
The MIT License (MIT)

Copyright (c) Feross Aboukhadijeh, and other contributors.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

#### ieee754 (from `feross/ieee754` tag `v1.2.1`)

```text
Copyright 2008 Fair Oaks Labs, Inc.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```
