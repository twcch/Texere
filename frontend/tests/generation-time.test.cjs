'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const duration = require('../static/js/generation-time.js');
const messages = {eta: '{low}–{high} {source}', history: 'recent', baseline: 'rough'};

test('generation estimate follows model timing, target and add-on length', () => {
  assert.equal(duration(8000, 60, messages), '5–12 recent');
  assert.equal(duration(10200, 60, messages), '7–16 recent');
  assert.equal(duration(8000, 30, messages), '2–6 recent');
});
test('cold start and small rewrites show an explicit rough range', () => {
  assert.equal(duration(8000, undefined, messages), '3–8 rough');
  assert.equal(duration(200, null, messages), '1–2 rough');
});
