'use strict';
// Local file, not from upstream (listed in static/vendor/anime25drig/NOTICE.md).
//
// Node 22 treats a directory given to `node --test` as a module path, so
// `node --test tests/js/vendor/` runs this index.js instead of searching the
// folder for *.test.js files. This entry point runs the two upstream test
// scripts so that command works. The glob form runs the same files without it:
//   node --test "tests/js/vendor/*.test.js"
const { test } = require('node:test');

test('upstream tests/rigger.test.js', () => { require('./rigger.test.js'); });
test('upstream tests/runtime.test.js', () => { require('./runtime.test.js'); });
