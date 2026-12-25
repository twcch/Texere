'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function element(classes = []) {
  const names = new Set(classes), listeners = new Map();
  return {
    dataset: {}, attributes: {}, hidden: true, disabled: false, textContent: '',
    style: { setProperty(name, value) { this[name] = value; } },
    classList: {
      contains: name => names.has(name),
      toggle(name, on) { if (on) names.add(name); else names.delete(name); },
    },
    addEventListener: (event, fn) => listeners.set(event, fn),
    fire: event => listeners.get(event)?.(),
    setAttribute(name, value) { this.attributes[name] = value; },
  };
}

function harness({ mobile = false, reading = true, stored = {}, blocked = false } = {}) {
  const state = new Map(Object.entries(stored));
  const root = element(reading ? ['reading-shell'] : []), toc = element(), toggle = element();
  Object.assign(toggle.dataset, { labelOpen: '展開章節', labelClose: '收合章節' });
  const current = { offsetTop: 720 }, scroller = { clientHeight: 200, querySelector: () => current };
  toc.closest = () => root;
  toc.querySelector = selector => selector === '[data-toc-toggle]' ? toggle : scroller;
  const controls = element(), decrease = element(), increase = element();
  decrease.dataset.readingSize = '-1'; increase.dataset.readingSize = '1';
  controls.querySelectorAll = () => [decrease, increase];
  const media = { matches: mobile, addEventListener(event, fn) { this.change = fn; } };
  const document = {
    querySelectorAll: () => [toc],
    querySelector: selector => selector === '.reading-shell, .studio-book' ? root : controls,
  };
  const localStorage = {
    getItem(key) { if (blocked) throw new Error('blocked'); return state.get(key) ?? null; },
    setItem(key, value) { if (blocked) throw new Error('blocked'); state.set(key, value); },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/toc.js'), 'utf8'), {
    document, window: { matchMedia: () => media }, localStorage,
  });
  return { state, root, toc, toggle, scroller, media, controls, decrease, increase };
}

test('mobile contents start collapsed with an accessible name, open on demand and preserve desktop preference', () => {
  const page = harness({ mobile: true });
  assert.equal(page.toc.classList.contains('is-closed'), true);
  assert.equal(page.toggle.attributes['aria-label'], '展開章節');
  assert.equal(page.toggle.attributes['aria-expanded'], 'false');
  page.toggle.fire('click');
  assert.equal(page.toc.classList.contains('is-closed'), false);
  assert.equal(page.state.get('texere.tocClosed.mobile'), '0');
  assert.equal(page.state.has('texere.tocClosed'), false);
  page.media.matches = false;
  page.media.change();
  assert.equal(page.toc.classList.contains('is-closed'), false);
  assert.equal(page.scroller.scrollTop, 620);
});

test('saved desktop collapse restores after a viewport change without hiding workspace mobile contents twice', () => {
  const reader = harness({ mobile: true, stored: { 'texere.tocClosed': '1' } });
  reader.toggle.fire('click');
  reader.media.matches = false; reader.media.change();
  assert.equal(reader.toc.classList.contains('is-closed'), true);
  const workspace = harness({ mobile: true, reading: false, stored: { 'texere.tocClosed.mobile': '1' } });
  assert.equal(workspace.toc.classList.contains('is-closed'), false);
});

test('reading font size restores a safe allowed value and disables controls at each bound', () => {
  const page = harness({ stored: { 'texere.readerFontSize': '20' } });
  assert.equal(page.controls.hidden, false);
  assert.equal(page.root.style['--reader-font-size'], '20px');
  page.increase.fire('click');
  assert.equal(page.root.style['--reader-font-size'], '22px');
  assert.equal(page.increase.disabled, true);
  assert.equal(page.state.get('texere.readerFontSize'), '22');
  for (let i = 0; i < 8; i++) page.decrease.fire('click');
  assert.equal(page.root.style['--reader-font-size'], '16px');
  assert.equal(page.decrease.disabled, true);
  assert.equal(page.increase.disabled, false);
});

test('unavailable storage and unrecognized values do not prevent local reading controls', () => {
  for (const options of [{ blocked: true }, { stored: { 'texere.readerFontSize': '9999' } }]) {
    const page = harness(options);
    assert.equal(page.root.style['--reader-font-size'], '18px');
    page.increase.fire('click');
    assert.equal(page.root.style['--reader-font-size'], '20px');
    page.toggle.fire('click');
    assert.equal(page.toggle.attributes['aria-expanded'], 'false');
  }
});

test('a collapsed contents card on the workspace has no leftover heading gap around its expand button', () => {
  // 閱讀頁在 reader-platform.css 另有一份，工作台沒有載入；它的規則放在這兩支，不見時小卡片會多出標題的下方外距。
  const css = ['texere', 'workspace'].map(name =>
    fs.readFileSync(path.join(__dirname, '../static/css', name + '.css'), 'utf8')).join('\n');
  const closed = [...css.matchAll(/([^{}]*)\{([^{}]*)\}/g)]
    .filter(([, selector]) => /\.is-closed \.toc-head\s*$/.test(selector)).map(([, , body]) => body).join(';');
  assert.match(closed, /justify-content:\s*center/);
  assert.match(closed, /margin:\s*0/);
});
