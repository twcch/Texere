'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function source(name) {
  return fs.readFileSync(path.join(__dirname, '../static/js', name + '.js'), 'utf8');
}

function element(dataset = {}) {
  const events = {};
  return {
    dataset, attributes: {}, hidden: true,
    setAttribute(key, value) { this.attributes[key] = value; },
    addEventListener(type, fn) { events[type] = fn; },
    fire(type, data = {}) { return events[type]?.({ target: this, ...data }); },
    closest() { return null; },
    focus(options) { this.focusOptions = options; },
  };
}

function reader({ native = false, denied = false, first = false, storage = new Map() } = {}) {
  const root = element({ readingBook: '4' });
  const button = element({ enter: '沉浸閱讀', exit: '退出沉浸' });
  const prose = element(), page = element(), hint = element(), label = element(), swipeHint = element();
  const window = element(), document = element(), clicks = [];
  const sessionStorage = {
    getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  };
  button.querySelector = () => label;
  root.querySelector = selector => ({
    '#reader-prose': prose, '[data-reader-focus]': button, '[data-reader-focus-hint]': hint,
    '[data-reader-swipe-hint]': swipeHint,
    '[data-reader-nav="next"]': { click: () => clicks.push('next') },
    '[data-reader-nav="prev"]': first ? null : { click: () => clicks.push('prev') },
  })[selector];
  page.classList = { toggle: (key, state) => { page[key] = state; } };
  page.requestFullscreen = async () => {
    if (denied) throw Error('disabled in this frame');
    document.fullscreenElement = page;
    document.fire('fullscreenchange');
  };
  document.exitFullscreen = async () => {
    document.fullscreenElement = null;
    document.fire('fullscreenchange');
  };
  Object.assign(document, { documentElement: page, fullscreenEnabled: native, querySelector: () => root });
  Object.assign(window, {
    innerWidth: 390, innerHeight: 800, scrollY: 800, scrollTo({ top }) { this.scrollY = top; },
    getSelection: () => ({ isCollapsed: !window.selection }),
    dispatchEvent(event) { this.fire(event.type); },
  });
  prose.getBoundingClientRect = () => ({
    top: (page['reader-focused'] ? 80 : 480) - window.scrollY, height: 2600,
  });
  vm.runInNewContext(source('reader-mode'), { document, window, sessionStorage, Event });
  const touch = (x, y = 200) => ({ clientX: x, clientY: y });
  const swipe = (start, end, y = 200, duration = 200) => {
    prose.fire('touchstart', { touches: [touch(start)], timeStamp: 0 });
    prose.fire('touchend', { touches: [], changedTouches: [touch(end, y)], timeStamp: duration });
  };
  return { window, document, prose, page, button, hint, label, swipe, clicks, touch };
}

test('native fullscreen and browser Escape preserve reading position and reset the button', async () => {
  const p = reader({ native: true });
  await p.button.fire('click');
  assert.equal(p.document.fullscreenElement, p.page);
  assert.equal(p.window.scrollY, 400);
  assert.equal(p.button.attributes['aria-pressed'], 'true');
  assert.equal(p.label.textContent, '退出沉浸');
  await p.document.exitFullscreen();
  assert.equal(p.button.attributes['aria-pressed'], 'false');
  assert.equal(p.window.scrollY, 800);
  assert.equal(p.page['reader-focused'], false);
});

test('focus mode still works if fullscreen is unavailable and persists only within this tab', async () => {
  const storage = new Map();
  const p = reader({ native: true, denied: true, storage });
  await p.button.fire('click');
  assert.equal(p.page['reader-focused'], true);
  const next = reader({ storage });
  assert.equal(next.page['reader-focused'], true);
  assert.equal(next.hint.hidden, false);
  next.window.fire('keydown', { key: 'Escape', preventDefault() {} });
  assert.equal(next.page['reader-focused'], false);
  assert.equal(next.button.focusOptions.preventScroll, true);
  assert.equal(storage.size, 0);
});

test('swiping follows available chapter links, ignores scroll, edge gestures, selection and zoom', () => {
  const p = reader();
  p.swipe(300, 120); p.swipe(90, 200);
  p.swipe(290, 230, 300); p.swipe(15, 190); p.swipe(160, 130); p.swipe(230, 80, 200, 1100);
  p.window.selection = true; p.swipe(270, 140); p.window.selection = false;
  p.prose.fire('touchstart', { touches: [p.touch(220)], timeStamp: 0 });
  p.prose.fire('touchmove', { touches: [p.touch(200), p.touch(90)] });
  p.prose.fire('touchend', { touches: [], changedTouches: [p.touch(50)], timeStamp: 100 });
  assert.deepEqual(p.clicks, ['next', 'prev']);
  const first = reader({ first: true });
  first.swipe(80, 240);
  assert.deepEqual(first.clicks, []);
});

test('shelf preferences are shared, validated, keyboard-operable and work with storage blocked', () => {
  const key = 'texere.shelfLayout.v1', saved = new Map([[key, 'invalid']]);
  const window = element(), results = element(), controls = element();
  const buttons = ['grid', 'list', 'compact', 'shelf'].map(layout => element({ layout }));
  window.matchMedia = () => ({ matches: false });
  controls.querySelectorAll = () => buttons;
  const document = { querySelector: () => controls, getElementById: () => results };
  const localStorage = { getItem: name => saved.get(name), setItem: (name, value) => saved.set(name, value) };
  vm.runInNewContext(source('shelf-layout'), { window, document, localStorage });
  assert.equal(controls.hidden, false);
  assert.equal(results.dataset.layout, 'grid');
  buttons[2].fire('click');
  assert.equal(saved.get(key), 'compact');
  buttons[2].fire('keydown', { key: 'ArrowRight', preventDefault() {} });
  assert.equal(results.dataset.layout, 'shelf');
  assert.equal(saved.get(key), 'shelf');
  assert.equal(buttons[3].focusOptions.preventScroll, true);
  assert.deepEqual(buttons.map(b => b.attributes['aria-pressed']), ['false', 'false', 'false', 'true']);
  buttons[3].fire('keydown', { key: 'ArrowRight', preventDefault() {} });
  assert.equal(results.dataset.layout, 'grid');
  buttons[0].fire('keydown', { key: 'ArrowLeft', preventDefault() {} });
  assert.equal(results.dataset.layout, 'shelf');
  saved.set(key, 'list');
  window.fire('storage', { key });
  assert.deepEqual(buttons.map(b => b.attributes['aria-pressed']), ['false', 'true', 'false', 'false']);
  localStorage.setItem = () => { throw Error('storage blocked'); };
  buttons[0].fire('click');
  assert.equal(results.dataset.layout, 'grid');
});

test('author books default to a list and remember a layout independently of reader shelves', () => {
  const readerKey = 'texere.shelfLayout.v1', saved = new Map([[readerKey, 'compact']]);
  const window = element(), results = element({ shelfScope: 'author' }), controls = element();
  const buttons = ['grid', 'list', 'compact', 'shelf'].map(layout => element({ layout }));
  window.matchMedia = () => ({ matches: false });
  controls.querySelectorAll = () => buttons;
  const document = { querySelector: () => controls, getElementById: () => results };
  const localStorage = { getItem: name => saved.get(name), setItem: (name, value) => saved.set(name, value) };
  vm.runInNewContext(source('shelf-layout'), { window, document, localStorage });
  assert.equal(results.dataset.layout, 'list');
  buttons[0].fire('click');
  assert.equal(results.dataset.layout, 'grid');
  buttons[3].fire('click');
  assert.equal(saved.get('texere.authorShelfLayout.v1'), 'shelf');
  assert.equal(saved.get(readerKey), 'compact');
  results.dataset.layout = 'list';
  window.fire('pageshow', { persisted: true });
  assert.equal(results.dataset.layout, 'shelf');
  assert.deepEqual(buttons.map(b => b.attributes['aria-pressed']), ['false', 'false', 'false', 'true']);
});
