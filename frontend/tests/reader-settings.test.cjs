'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function element(dataset = {}) {
  const listeners = new Map();
  return {
    dataset, hidden: true, disabled: false, attributes: {}, value: '', textContent: '', focused: false,
    style: { setProperty(name, value) { this[name] = value; } },
    addEventListener(event, listener) { listeners.set(event, listener); },
    fire(event, data = {}) { listeners.get(event)?.(data); },
    setAttribute(name, value) { this.attributes[name] = value; },
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null; },
    focus() { this.focused = true; },
  };
}

function link(href) {
  if (href === null) return null;
  const node = element();
  node.attributes.href = href;
  return node;
}

function harness({ stored = {}, blocked = false, empty = false,
  prevHref = '/books/1/read/1/?from=mine', nextHref = '/books/1/read/3/?from=mine' } = {}) {
  const state = new Map(Object.entries(stored));
  const root = element(), controls = element(), panel = element(), toggle = element(), reset = element();
  const prev = link(prevHref), next = link(nextHref), hint = element();
  const output = element(), decrease = element({ readerFontStep: '-1' }), increase = element({ readerFontStep: '1' });
  const font = element({ readerPreference: 'font' }), line = element({ readerPreference: 'line' });
  const width = element({ readerPreference: 'width' });
  const tone = element({ readerPreference: 'tone' });
  const jump = element(), chapterSelect = element(), go = element();
  chapterSelect.options = [
    { value: '/books/1/read/1/?from=mine' }, { value: '/books/1/read/2/?from=mine' },
    { value: '/books/1/read/3/?from=mine' },
  ];
  chapterSelect.value = chapterSelect.options[1].value;
  const selectors = {
    '[data-reader-settings-controls]': empty ? null : controls,
    '[data-reader-settings-panel]': panel, '[data-reader-settings-reset]': reset,
    '[data-reader-chapter-jump]': jump,
    '[data-reader-nav="prev"]': prev, '[data-reader-nav="next"]': next, '[data-reader-keyboard-hint]': hint,
  };
  root.querySelector = selector => selectors[selector] || null;
  root.querySelectorAll = () => [font, line, width, tone];
  controls.querySelectorAll = () => [decrease, increase];
  controls.querySelector = selector => selector === '[data-reader-font-value]' ? output : toggle;
  jump.querySelector = selector => selector === '[data-reader-jump-select]' ? chapterSelect : go;
  const localStorage = {
    getItem(key) { if (blocked) throw new Error('blocked'); return state.get(key) ?? null; },
    setItem(key, value) { if (blocked) throw new Error('blocked'); state.set(key, value); },
  };
  const events = new Map(), navigations = [];
  const window = {
    localStorage, location: { assign(target) { navigations.push(target); } },
    addEventListener(event, listener) { events.set(event, listener); },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/reader-settings.js'), 'utf8'), {
    document: { querySelector: () => root }, window,
  });
  return {
    root, controls, panel, toggle, reset, output, decrease, increase, font, line, width, tone,
    jump, chapterSelect, go, state, navigations, localStorage, prev, next, hint,
    fire(event, data = {}) { events.get(event)?.(data); },
    listens(event) { return events.has(event); },
  };
}

test('saved reading appearance restores with the existing shared font key and bounded values', () => {
  const page = harness({ stored: {
    'texere.readerFontSize': '20',
    'texere.readerSettings': JSON.stringify({ font: 'sans', line: 'spacious', width: 'focused' }),
  } });
  assert.equal(page.controls.hidden, false);
  assert.equal(page.output.textContent, '20 px');
  assert.equal(page.root.style['--reader-font-size'], '20px');
  assert.equal(page.root.style['--reader-typeface'], 'var(--font-body)');
  assert.equal(page.root.style['--reader-line-height'], '2.4');
  assert.equal(page.root.style['--reader-measure'], '34rem');
  assert.deepEqual([page.font.value, page.line.value, page.width.value], ['sans', 'spacious', 'focused']);
  page.increase.fire('click');
  assert.equal(page.increase.disabled, true);
  for (let i = 0; i < 8; i++) page.decrease.fire('click');
  assert.equal(page.root.style['--reader-font-size'], '16px');
  assert.equal(page.decrease.disabled, true);
  assert.equal(page.state.get('texere.readerFontSize'), '16');
});

test('malformed and unsupported storage falls back without applying arbitrary CSS values', () => {
  for (const settings of ['{broken', 'null', '[]', JSON.stringify({ font: 'url(secret)', line: 99, width: '__proto__' })]) {
    const page = harness({ stored: { 'texere.readerFontSize': '9999', 'texere.readerSettings': settings } });
    assert.equal(page.root.style['--reader-font-size'], '18px');
    assert.equal(page.root.style['--reader-line-height'], '2.1');
    assert.equal(page.root.style['--reader-measure'], '42rem');
    assert.equal(page.font.value, 'serif');
  }
});

test('preferences and reset persist only appearance, leaving reading progress untouched', () => {
  const page = harness({ stored: { 'texere.reading.anonymous.1': 'existing-progress' } });
  page.font.value = 'sans'; page.font.fire('change');
  page.line.value = 'compact'; page.line.fire('change');
  page.width.value = 'wide'; page.width.fire('change');
  page.tone.value = 'night'; page.tone.fire('change');
  assert.deepEqual(JSON.parse(page.state.get('texere.readerSettings')), { font: 'sans', line: 'compact', width: 'wide', tone: 'night' });
  page.increase.fire('click');
  page.reset.fire('click');
  assert.equal(page.output.textContent, '18 px');
  assert.deepEqual(JSON.parse(page.state.get('texere.readerSettings')), { font: 'serif', line: 'comfortable', width: 'standard', tone: 'default' });
  assert.equal(page.root.dataset.readerTone, 'default');
  assert.equal(page.state.get('texere.reading.anonymous.1'), 'existing-progress');
  assert.equal(page.state.size, 3);
});

test('paper tones and local typefaces restore, sync across tabs and reject invalid values', () => {
  const page = harness({ stored: { 'texere.readerSettings': JSON.stringify({ tone: 'honey', font: 'rounded' }) } });
  assert.equal(page.root.dataset.readerTone, 'honey');
  assert.equal(page.root.style['--reader-typeface'], 'var(--font-playful)');
  page.fire('storage', { key: 'texere.readerSettings', newValue: JSON.stringify({ tone: 'sage', font: 'kai' }) });
  assert.equal(page.tone.value, 'sage');
  assert.match(page.root.style['--reader-typeface'], /BiauKai/);
  page.fire('storage', { key: 'texere.readerSettings', newValue: JSON.stringify({ tone: ['night'], font: 'url(secret)' }) });
  assert.equal(page.root.dataset.readerTone, 'default');
  assert.equal(page.font.value, 'serif');
});

test('inline settings opens accessibly and Escape returns focus to its trigger', () => {
  const page = harness();
  page.toggle.fire('click');
  assert.equal(page.panel.hidden, false);
  assert.equal(page.toggle.attributes['aria-expanded'], 'true');
  page.panel.fire('keydown', { key: 'Escape' });
  assert.equal(page.panel.hidden, true);
  assert.equal(page.toggle.attributes['aria-expanded'], 'false');
  assert.equal(page.toggle.focused, true);
});

test('storage changes and browser back navigation refresh appearance without navigation or writing', () => {
  const page = harness();
  page.fire('storage', { key: 'texere.readerFontSize', newValue: '22', storageArea: page.localStorage });
  assert.equal(page.output.textContent, '22 px');
  page.fire('storage', { key: 'texere.readerSettings', newValue: JSON.stringify({ font: 'sans' }) });
  assert.equal(page.font.value, 'sans');
  page.fire('storage', { key: 'texere.readerFontSize', newValue: '16', storageArea: {} });
  assert.equal(page.output.textContent, '22 px');
  assert.equal(page.state.size, 0);
  page.state.set('texere.readerFontSize', '20');
  page.state.set('texere.readerSettings', JSON.stringify({ width: 'focused' }));
  page.fire('pageshow', { persisted: true });
  assert.equal(page.output.textContent, '20 px');
  assert.equal(page.width.value, 'focused');
  page.fire('storage', { key: null, newValue: null });
  assert.equal(page.output.textContent, '18 px');
  assert.equal(page.width.value, 'standard');
  assert.deepEqual(page.navigations, []);
});

test('blocked storage still permits local appearance controls and reset', () => {
  const page = harness({ blocked: true });
  page.increase.fire('click');
  page.line.value = 'spacious'; page.line.fire('change');
  assert.equal(page.output.textContent, '20 px');
  assert.equal(page.root.style['--reader-line-height'], '2.4');
  page.reset.fire('click');
  assert.equal(page.output.textContent, '18 px');
});

test('chapter selection requires explicit navigation and only uses provided local chapter URLs', () => {
  const page = harness();
  assert.equal(page.jump.hidden, false);
  assert.equal(page.go.disabled, true);
  page.chapterSelect.value = '/books/1/read/3/?from=mine';
  page.chapterSelect.fire('change');
  assert.equal(page.go.disabled, false);
  assert.deepEqual(page.navigations, []);
  page.go.fire('click');
  assert.deepEqual(page.navigations, ['/books/1/read/3/?from=mine']);
  for (const invalid of ['/books/1/read/99/', '//outside.test/', 'javascript:alert(1)']) {
    page.chapterSelect.value = invalid;
    page.chapterSelect.fire('change');
    page.go.fire('click');
    assert.equal(page.go.disabled, true);
  }
  assert.equal(page.navigations.length, 1);
});

test('empty works leave settings and navigation enhancements hidden', () => {
  const page = harness({ empty: true });
  assert.equal(page.jump.hidden, true);
  assert.equal(page.state.size, 0);
});

function keydown(overrides) {
  return { key: 'ArrowRight', target: {}, preventDefault() { this.prevented = true; }, ...overrides };
}

test('arrow keys follow the rendered previous and next chapter links', () => {
  const page = harness();
  assert.equal(page.hint.hidden, false);
  const next = keydown();
  page.fire('keydown', next);
  assert.equal(next.prevented, true);
  const prev = keydown({ key: 'ArrowLeft' });
  page.fire('keydown', prev);
  assert.equal(prev.prevented, true);
  assert.deepEqual(page.navigations, ['/books/1/read/3/?from=mine', '/books/1/read/1/?from=mine']);
  assert.equal(page.state.size, 0, 'keyboard navigation writes nothing to storage');
});

test('arrow keys are ignored while typing, composing, holding modifiers or inside dialogs', () => {
  const page = harness();
  const formControl = { closest: selector => selector.includes('select') ? {} : null };
  const dialog = { closest: selector => selector.includes('[role="dialog"]') ? {} : null };
  for (const event of [
    keydown({ shiftKey: true }), keydown({ ctrlKey: true }), keydown({ metaKey: true }), keydown({ altKey: true }),
    keydown({ isComposing: true }), keydown({ defaultPrevented: true }),
    keydown({ key: 'Enter' }), keydown({ key: 'ArrowDown' }), keydown({ key: 'Right' }),
    keydown({ target: formControl }), keydown({ key: 'ArrowLeft', target: dialog }),
  ]) {
    page.fire('keydown', event);
    assert.notEqual(event.prevented, true, JSON.stringify(event));
  }
  assert.deepEqual(page.navigations, []);
  const plain = keydown({ target: { closest: () => null } });
  page.fire('keydown', plain);
  assert.deepEqual(page.navigations, ['/books/1/read/3/?from=mine']);
});

test('first, last and single chapters leave missing or unsafe links alone', () => {
  const first = harness({ prevHref: null });
  assert.equal(first.hint.hidden, false);
  const back = keydown({ key: 'ArrowLeft' });
  first.fire('keydown', back);
  assert.notEqual(back.prevented, true);
  first.fire('keydown', keydown());
  assert.deepEqual(first.navigations, ['/books/1/read/3/?from=mine']);

  const last = harness({ nextHref: null });
  last.fire('keydown', keydown());
  last.fire('keydown', keydown({ key: 'ArrowLeft' }));
  assert.deepEqual(last.navigations, ['/books/1/read/1/?from=mine']);

  const unsafe = harness({ prevHref: 'javascript:alert(1)', nextHref: '//outside.test/' });
  unsafe.fire('keydown', keydown());
  unsafe.fire('keydown', keydown({ key: 'ArrowLeft' }));
  assert.deepEqual(unsafe.navigations, []);

  const single = harness({ prevHref: null, nextHref: null });
  assert.equal(single.hint.hidden, true);
  assert.equal(single.listens('keydown'), false);
  assert.equal(single.jump.hidden, false, 'chapter jump is unaffected');
});
