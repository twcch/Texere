'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../static/js/theme.js'), 'utf8');

function element() {
  const handlers = new Map();
  return {
    dataset: {}, attributes: {}, hidden: true, value: '',
    addEventListener(type, fn) { handlers.set(type, [...(handlers.get(type) || []), fn]); },
    fire(type, event = {}) { for (const fn of handlers.get(type) || []) fn(event); },
    setAttribute(name, value) { this.attributes[name] = value; },
  };
}

function harness({ stored, dark = false, ready = false, blocked = false, writeBlocked = false,
  noMedia = false, legacyMedia = false } = {}) {
  const state = new Map(stored === undefined ? [] : [['theme', stored]]);
  const writes = [];
  const storage = {
    getItem(key) { return state.get(key) ?? null; },
    setItem(key, value) {
      if (writeBlocked) throw new Error('write blocked');
      writes.push([key, value]); state.set(key, value);
    },
  };
  const window = element();
  Object.defineProperty(window, 'localStorage', { get() {
    if (blocked) throw new Error('storage blocked');
    return storage;
  } });
  const system = element(); system.matches = dark;
  if (legacyMedia) {
    system.addListener = fn => { system.change = fn; };
    delete system.addEventListener;
  }
  if (!noMedia) window.matchMedia = query => {
    assert.equal(query, '(prefers-color-scheme: dark)'); return system;
  };
  const document = element();
  document.readyState = ready ? 'complete' : 'loading';
  document.documentElement = element();
  const select = element(), secondSelect = element(), control = element(), meta = element(), adminToggle = element();
  document.querySelector = selector => selector === 'meta[name="theme-color"]' ? meta : null;
  document.querySelectorAll = selector => {
    if (document.readyState === 'loading') throw new Error('body is not available before DOMContentLoaded');
    return { '[data-theme-select]': [select, secondSelect], '[data-theme-control]': [control],
      '.theme-toggle': [adminToggle] }[selector] || [];
  };
  vm.runInNewContext(source, { document, window });
  return {
    state, writes, select, secondSelect, control, meta, adminToggle, root: document.documentElement,
    ready() { document.readyState = 'interactive'; document.fire('DOMContentLoaded'); },
    choose(value) { select.value = value; select.fire('change'); },
    systemDark(value) { system.matches = value; legacyMedia ? system.change() : system.fire('change'); },
    storage(key, newValue, storageArea = storage) { window.fire('storage', { key, newValue, storageArea }); },
    pageshow(persisted) { window.fire('pageshow', { persisted }); },
  };
}

test('saved theme is applied before body parsing without rewriting the stored preference', () => {
  for (const theme of ['light', 'dark']) {
    const page = harness({ stored: theme, dark: theme === 'light' });
    assert.equal(page.root.dataset.theme, theme);
    assert.equal(page.root.dataset.colorScheme, theme);
    assert.equal(page.control.hidden, true);
    assert.equal(page.meta.attributes.content, theme === 'dark' ? '#171d1a' : '#254d42');
    assert.deepEqual(page.writes, []);
    page.ready();
    assert.equal(page.select.value, theme);
    assert.equal(page.control.hidden, false);
  }
});

test('automatic mode follows system changes while explicit choices stay fixed', () => {
  const page = harness({ dark: true, ready: true });
  assert.equal(page.root.dataset.theme, 'auto');
  assert.equal(page.root.dataset.colorScheme, 'dark');
  page.systemDark(false);
  assert.equal(page.root.dataset.colorScheme, 'light');
  page.choose('light'); page.systemDark(true);
  assert.equal(page.root.dataset.colorScheme, 'light');
  page.choose('dark'); page.systemDark(false);
  assert.equal(page.root.dataset.colorScheme, 'dark');
  page.choose('auto');
  assert.equal(page.root.dataset.colorScheme, 'light');
  page.systemDark(true);
  assert.equal(page.root.dataset.colorScheme, 'dark');
  assert.equal(page.state.get('theme'), 'auto');
});

test('native select changes all visible controls and shares Django admin storage key', () => {
  const page = harness({ ready: true });
  page.choose('dark');
  assert.equal(page.secondSelect.value, 'dark');
  assert.equal(page.meta.attributes.content, '#171d1a');
  assert.deepEqual(page.writes, [['theme', 'dark']]);
  const nextPage = harness({ stored: page.state.get('theme'), ready: true });
  assert.equal(nextPage.select.value, 'dark');
  assert.equal(nextPage.root.dataset.colorScheme, 'dark');
});

test('admin theme button preserves the native three-mode cycle and shares the selected preference', () => {
  for (const dark of [true, false]) {
    const page = harness({ dark, ready: true });
    const expected = dark ? ['light', 'dark', 'auto'] : ['dark', 'light', 'auto'];
    for (const theme of expected) {
      page.adminToggle.fire('click');
      assert.equal(page.root.dataset.theme, theme);
      assert.equal(page.select.value, theme);
      assert.equal(page.state.get('theme'), theme);
    }
  }
  const blocked = harness({ blocked: true, ready: true });
  for (const theme of ['dark', 'light', 'auto']) {
    blocked.adminToggle.fire('click');
    assert.equal(blocked.root.dataset.theme, theme);
  }
});

test('invalid and missing saved values fall back to system mode without altering storage', () => {
  for (const stored of [undefined, '', 'invalid', 'DARK', 'undefined']) {
    const page = harness({ stored, dark: true, ready: true });
    assert.equal(page.root.dataset.theme, 'auto');
    assert.equal(page.root.dataset.colorScheme, 'dark');
    assert.equal(page.select.value, 'auto');
    assert.deepEqual(page.writes, []);
  }
});

test('blocked storage reads or writes never disable the current page theme controls', () => {
  for (const options of [{ blocked: true }, { stored: 'light', writeBlocked: true }]) {
    const page = harness({ ...options, ready: true });
    assert.equal(page.control.hidden, false);
    page.choose('dark');
    assert.equal(page.root.dataset.colorScheme, 'dark');
    assert.equal(page.select.value, 'dark');
    assert.deepEqual(page.writes, []);
    page.choose('auto'); page.systemDark(true);
    assert.equal(page.root.dataset.colorScheme, 'dark');
  }
});

test('other tabs can change or remove a theme without causing storage feedback writes', () => {
  const page = harness({ stored: 'light', dark: true, ready: true });
  page.storage('theme', 'dark');
  assert.equal(page.select.value, 'dark');
  assert.equal(page.root.dataset.colorScheme, 'dark');
  page.storage('theme', 'light');
  assert.equal(page.root.dataset.colorScheme, 'light');
  page.storage('unrelated', 'dark');
  page.storage('theme', 'dark', {});
  assert.equal(page.root.dataset.theme, 'light');
  page.storage('theme', null);
  assert.equal(page.select.value, 'auto');
  assert.equal(page.root.dataset.colorScheme, 'dark');
  page.storage('theme', 'light'); page.storage(null, null);
  assert.equal(page.root.dataset.theme, 'auto');
  page.storage('theme', 'unexpected');
  assert.equal(page.root.dataset.theme, 'auto');
  assert.deepEqual(page.writes, []);
});

test('system changes before DOM readiness are reflected when the controls become available', () => {
  const page = harness();
  page.systemDark(true); page.ready();
  assert.equal(page.root.dataset.colorScheme, 'dark');
  assert.equal(page.select.value, 'auto');
  assert.equal(page.control.hidden, false);
});

test('history restoration reads the latest theme and keeps in-page preference when storage is blocked', () => {
  const page = harness({ stored: 'light', dark: true, ready: true });
  page.state.set('theme', 'dark');
  page.pageshow(false);
  assert.equal(page.root.dataset.theme, 'light');
  page.pageshow(true);
  assert.equal(page.root.dataset.theme, 'dark');
  assert.equal(page.select.value, 'dark');
  page.state.delete('theme');
  page.pageshow(true);
  assert.equal(page.root.dataset.theme, 'auto');
  assert.equal(page.root.dataset.colorScheme, 'dark');
  assert.deepEqual(page.writes, []);
  const blocked = harness({ blocked: true, ready: true });
  blocked.choose('dark'); blocked.pageshow(true);
  assert.equal(blocked.root.dataset.theme, 'dark');
  assert.equal(blocked.select.value, 'dark');
});

test('missing matchMedia and legacy media listeners retain usable theme switching', () => {
  const fallback = harness({ noMedia: true, ready: true });
  assert.equal(fallback.root.dataset.colorScheme, 'light');
  fallback.choose('dark');
  assert.equal(fallback.root.dataset.colorScheme, 'dark');
  const legacy = harness({ legacyMedia: true, ready: true });
  legacy.systemDark(true);
  assert.equal(legacy.root.dataset.colorScheme, 'dark');
});
