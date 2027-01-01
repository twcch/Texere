'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/js/cover-glow.js'), 'utf8');

function fixture() {
  let frame;
  let measures = 0;
  const styles = new Map();
  const handlers = {};
  const events = {
    addEventListener(type, callback) { handlers[type] = callback; },
    removeEventListener(type) { delete handlers[type]; },
  };
  const media = {...events, matches: true};
  const link = {
    ...events,
    style: {setProperty: (key, value) => styles.set(key, value), removeProperty: key => styles.delete(key)},
    getBoundingClientRect() { measures++; return {left: 40, top: 50, width: 100, height: 150}; },
    closest() { return link; },
  };
  const window = {
    ...events,
    matchMedia: () => media,
    requestAnimationFrame(callback) { frame = callback; return 0; },
    cancelAnimationFrame() { frame = null; },
  };
  vm.runInNewContext(source, {window, document: {...events, querySelector: () => link}});
  const over = (pointerType = 'mouse') => handlers.pointerover({target: link, pointerType, clientX: 40, clientY: 50});
  return {media, handlers, styles, over, flush() { const next = frame; frame = null; next?.(); return measures; }};
}

test('cover tilt uses the last mouse position and measures the fixed link once per frame', () => {
  const view = fixture();
  view.over();
  view.handlers.pointermove({clientX: 65, clientY: 80});
  view.handlers.pointermove({clientX: 140, clientY: 200});
  assert.equal(view.flush(), 1);
  assert.equal(view.styles.get('--tilt-x'), '-4.0deg');
  assert.equal(view.styles.get('--tilt-y'), '6.0deg');
  assert.equal(view.styles.get('--foil-position'), '14%');
  view.handlers.pointerleave();
  assert.equal(view.styles.size, 0);
  assert.equal(view.handlers.pointermove, undefined);
});

test('touch, reduced motion and leaving before a frame keep the cover still', () => {
  const view = fixture();
  view.over('touch');
  assert.equal(view.flush(), 0);
  view.over();
  view.handlers.pointerleave();
  assert.equal(view.flush(), 0);
  view.over();
  assert.equal(view.flush(), 1);
  view.media.matches = false;
  view.handlers.change();
  view.over();
  assert.equal(view.flush(), 1);
  assert.equal(view.styles.size, 0);
});
