const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function fixture({width = 300, content = 900, reduce = false} = {}) {
  const events = new Map();
  const track = {clientWidth: width, scrollWidth: content, scrollLeft: 0,
    addEventListener: (name, handler) => events.set(name, handler),
    scrollBy: options => { track.lastMove = options; track.scrollLeft = Math.max(0, Math.min(content - width, track.scrollLeft + options.left)); events.get('scroll')(); }};
  const previous = {addEventListener: (_, handler) => { previous.click = handler; }};
  const next = {addEventListener: (_, handler) => { next.click = handler; }};
  const controls = {hidden: true, querySelector: selector => selector.includes('prev') ? previous : next};
  const section = {querySelector: selector => selector.includes('track') ? track : controls};
  const window = {matchMedia: () => ({matches: reduce}), addEventListener: (name, handler) => events.set(name, handler)};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/home-platform.js'), 'utf8'), {
    document: {querySelectorAll: () => [section]}, window,
  });
  return {track, previous, next, controls, events};
}

test('only overflowing shelves expose navigation and disable the reached edge', () => {
  const rail = fixture();
  assert.equal(rail.controls.hidden, false);
  assert.equal(rail.previous.disabled, true);
  rail.next.click();
  assert.equal(rail.track.scrollLeft, 300);
  assert.equal(rail.previous.disabled, false);
  rail.next.click();
  assert.equal(rail.next.disabled, true);
  rail.previous.click();
  assert.equal(rail.next.disabled, false);
});

test('resize hides buttons when all works become visible', () => {
  const rail = fixture();
  rail.track.clientWidth = 900;
  rail.events.get('resize')();
  assert.equal(rail.controls.hidden, true);
  assert.equal(rail.previous.disabled, true);
  assert.equal(rail.next.disabled, true);
});

test('reduced motion uses immediate scrolling', () => {
  const rail = fixture({reduce: true});
  rail.next.click();
  assert.deepEqual(JSON.parse(JSON.stringify(rail.track.lastMove)), {left: 300, behavior: 'auto'});
});

test('one-work rails stay readable without active controls', () => {
  const rail = fixture({content: 300});
  assert.equal(rail.controls.hidden, true);
  assert.equal(rail.next.disabled, true);
});
