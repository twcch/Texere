'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/js/advertising.js'), 'utf8');

function element(attrs = {}) {
  const events = new Map();
  const classes = new Set();
  return {
    dataset: {}, attributes: { ...attrs }, hidden: false,
    styleState: { display: 'block', visibility: 'visible' },
    bounds: { width: 320, top: 100, bottom: 240, left: 0, right: 320 },
    classList: { add: name => classes.add(name), remove: name => classes.delete(name), contains: name => classes.has(name) },
    addEventListener(type, fn, options = {}) {
      events.set(type, [...(events.get(type) || []), { fn, once: options.once }]);
    },
    fire(type, event = {}) {
      const handlers = events.get(type) || [];
      for (const handler of handlers) handler.fn(event);
      events.set(type, handlers.filter(handler => !handler.once));
    },
    getAttribute(name) { return this.attributes[name] ?? null; },
    setAttribute(name, value) { this.attributes[name] = value; },
    hasAttribute(name) { return Object.hasOwn(this.attributes, name); },
    getBoundingClientRect() { return this.bounds; },
    getClientRects() { return this.hidden || this.styleState.display === 'none' ? [] : [this.bounds]; },
  };
}

function slot({ hidden = false, width = 320, top = 100, preview = false, visibility = 'visible', status } = {}) {
  const root = element();
  const unit = preview ? null : element(status ? { 'data-ad-status': status } : {});
  root.styleState.display = hidden ? 'none' : 'block';
  root.styleState.visibility = visibility;
  root.bounds.top = top; root.bounds.bottom = top + 140;
  root.querySelector = selector => { assert.equal(selector, '[data-ad-unit]'); return unit; };
  if (unit) { unit.bounds.width = width; unit.bounds.top = top; unit.bounds.bottom = top + 90; }
  return { root, unit };
}

function harness({ slots = [slot()], loading = false, observers = true,
  publisher = 'ca-pub-1234567890123456', push } = {}) {
  const window = element();
  window.innerWidth = 1200; window.innerHeight = 800;
  window.getComputedStyle = node => node.styleState;
  const timers = new Map(); let timerID = 0;
  window.setTimeout = (fn, delay) => { assert.equal(delay, 15000); timers.set(++timerID, fn); return timerID; };
  window.clearTimeout = id => timers.delete(id);
  const requests = [];
  window.adsbygoogle = { push(config) {
    assert.equal(Object.keys(config).length, 0);
    // Match Google's first eligible, unfilled ins selection, including DOM order.
    const eligible = slots.find(item => item.unit && item.unit.classList.contains('adsbygoogle') && !item.unit.hasAttribute('data-adsbygoogle-status'));
    assert.ok(eligible, 'a push must have one eligible ins');
    requests.push(eligible);
    if (push) return push(eligible, requests.length);
    eligible.unit.setAttribute('data-adsbygoogle-status', 'done');
  } };
  const observersCreated = {};
  function observer(kind) {
    return class {
      constructor(callback, options) { this.callback = callback; this.options = options; this.targets = new Set(); observersCreated[kind] = this; }
      observe(node) { this.targets.add(node); }
      unobserve(node) { this.targets.delete(node); }
      disconnect() { this.disconnected = true; this.targets.clear(); }
      fire(entries = []) { this.callback(entries); }
    };
  }
  if (observers) {
    window.IntersectionObserver = observer('intersection');
    window.ResizeObserver = observer('resize');
    window.MutationObserver = observer('mutation');
  }
  const document = element();
  document.readyState = loading ? 'loading' : 'complete';
  document.currentScript = element({ 'data-ad-publisher': publisher });
  document.currentScript.nonce = 'request-csp-nonce';
  document.querySelectorAll = selector => {
    assert.notEqual(document.readyState, 'loading');
    assert.equal(selector, '[data-ad-slot]'); return slots.map(item => item.root);
  };
  document.createElement = tag => { assert.equal(tag, 'script'); return element(); };
  const loaders = [];
  document.head = { appendChild: loader => loaders.push(loader) };
  const context = vm.createContext({ document, window });
  vm.runInContext(source, context);
  return { slots, window, document, requests, loaders, timers, observers: observersCreated,
    ready() { document.readyState = 'interactive'; document.fire('DOMContentLoaded'); },
    load() { loaders[0].fire('load'); },
    again() { vm.runInContext(source, context); },
    expire() { for (const fn of [...timers.values()]) fn(); },
  };
}

test('one nonced async official loader is created and visible slots wait for its load event', () => {
  const page = harness();
  assert.equal(page.loaders.length, 1);
  assert.equal(page.loaders[0].id, 'adsense-loader');
  assert.equal(page.loaders[0].nonce, 'request-csp-nonce');
  assert.equal(page.loaders[0].async, true);
  assert.equal(page.loaders[0].crossOrigin, 'anonymous');
  assert.equal(page.loaders[0].src, 'https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-1234567890123456');
  assert.equal(page.requests.length, 0);
  page.load();
  assert.equal(page.requests.length, 1);
  assert.equal(page.timers.size, 0);
  page.window.fire('resize'); page.window.fire('pageshow'); page.load(); page.again();
  assert.equal(page.requests.length, 1);
  assert.equal(page.loaders.length, 1);
});

test('DOM readiness, no placements, and CSS previews produce no premature Google requests', () => {
  const page = harness({ loading: true });
  assert.equal(page.loaders.length, 0);
  page.ready(); assert.equal(page.loaders.length, 1);
  assert.equal(page.requests.length, 0);
  assert.equal(harness({ slots: [] }).loaders.length, 0);
  assert.equal(harness({ slots: [slot({ preview: true })] }).loaders.length, 0);
});

test('hidden, zero-width, offscreen and invisible units never enter the eligible Google class', () => {
  const hidden = slot({ hidden: true });
  const zero = slot({ width: 0 });
  const later = slot({ top: 1200 });
  const invisible = slot({ visibility: 'hidden' });
  const shown = slot();
  const page = harness({ slots: [hidden, zero, later, invisible, shown] });
  page.load();
  assert.deepEqual(page.requests, [shown]);
  for (const item of [hidden, zero, later, invisible]) assert.equal(item.unit.classList.contains('adsbygoogle'), false);
  page.observers.intersection.fire([{ target: hidden.root, isIntersecting: true }]);
  assert.equal(page.requests.length, 1);
});

test('an IntersectionObserver activates an offscreen unit only when it really enters the viewport', () => {
  const later = slot({ top: 1200 });
  const page = harness({ slots: [later] }); page.load();
  page.observers.intersection.fire([{ target: later.root, isIntersecting: false }]);
  assert.equal(page.requests.length, 0);
  later.root.bounds.top = 700; later.root.bounds.bottom = 840;
  page.observers.intersection.fire([{ target: later.root, isIntersecting: true }]);
  page.observers.intersection.fire([{ target: later.root, isIntersecting: true }]);
  assert.equal(page.requests.length, 1);
  assert.equal(page.observers.intersection.targets.has(later.root), false);
});

test('a device-hidden unit initializes once after a resize makes it visible and gives it positive width', () => {
  const item = slot({ hidden: true, width: 0 });
  const page = harness({ slots: [item] }); page.load();
  item.root.styleState.display = 'block'; page.observers.resize.fire();
  assert.equal(page.requests.length, 0);
  item.unit.bounds.width = 260; page.observers.resize.fire();
  assert.equal(page.requests.length, 1);
  item.root.styleState.display = 'none'; page.window.fire('resize');
  item.root.styleState.display = 'block'; page.window.fire('resize');
  assert.equal(page.requests.length, 1);
});

test('a fixed width unit stays collapsed in a narrow container and initializes once after its parent fits', () => {
  const item = slot();
  item.unit.setAttribute('style', 'display:inline-block;width:728px;height:90px');
  item.unit.bounds.width = 728;
  const parent = element(); parent.clientWidth = 760;
  parent.styleState.paddingLeft = '16px'; parent.styleState.paddingRight = '16px';
  item.root.styleState.paddingLeft = '8px'; item.root.styleState.paddingRight = '8px';
  item.root.parentElement = parent;
  const page = harness({ slots: [item] });
  assert.equal(item.root.classList.contains('ad-slot--size-unavailable'), true);
  assert.equal(item.root.hidden, false, 'size mismatch must remain recoverable');
  assert.equal(page.observers.resize.targets.has(parent), true);
  page.load(); page.window.fire('resize');
  assert.equal(page.requests.length, 0);
  assert.equal(item.unit.classList.contains('adsbygoogle'), false);
  parent.clientWidth = 800; page.observers.resize.fire();
  assert.equal(item.root.classList.contains('ad-slot--size-unavailable'), false);
  assert.equal(page.requests.length, 1);
  parent.clientWidth = 360; page.window.fire('resize');
  assert.equal(item.root.classList.contains('ad-slot--size-unavailable'), true);
  parent.clientWidth = 800; page.window.fire('resize');
  assert.equal(item.root.classList.contains('ad-slot--size-unavailable'), false);
  assert.equal(page.requests.length, 1);
  assert.equal(item.unit.getAttribute('style'), 'display:inline-block;width:728px;height:90px');
});

test('an initialized fixed width unit hides on smaller screens and reappears without another request or DOM replacement', () => {
  const item = slot();
  const originalUnit = item.unit;
  const style = 'display:inline-block;width:728px;height:90px';
  item.unit.setAttribute('style', style);
  item.unit.bounds.width = 728;
  const parent = element(); parent.clientWidth = 728;
  item.root.parentElement = parent;
  const page = harness({ slots: [item] }); page.load();
  assert.equal(page.requests.length, 1);
  assert.equal(item.root.classList.contains('ad-slot--size-unavailable'), false);

  parent.clientWidth = 390; page.window.innerWidth = 390; page.window.fire('resize');
  assert.equal(item.root.classList.contains('ad-slot--size-unavailable'), true);
  assert.equal(item.root.hidden, false, 'a filled unit must remain recoverable when its container grows');
  assert.equal(page.requests.length, 1);

  parent.clientWidth = 970; page.window.innerWidth = 970; page.observers.resize.fire();
  assert.equal(item.root.classList.contains('ad-slot--size-unavailable'), false);
  assert.equal(item.root.hidden, false);
  assert.equal(page.requests.length, 1);
  assert.equal(item.unit, originalUnit);
  assert.equal(item.unit.getAttribute('style'), style);
  assert.equal(item.unit.classList.contains('adsbygoogle'), true);
  assert.equal(item.unit.getAttribute('data-adsbygoogle-status'), 'done');
});

test('scroll and resize fallbacks preserve lazy single initialization without browser observers', () => {
  const item = slot({ top: 1200 });
  const page = harness({ slots: [item], observers: false }); page.load();
  assert.equal(page.requests.length, 0);
  item.root.bounds.top = 100; item.root.bounds.bottom = 240;
  page.window.fire('scroll'); page.window.fire('scroll'); page.window.fire('resize');
  assert.equal(page.requests.length, 1);
});

test('a loader error collapses unavailable placements and late events cannot retry them', () => {
  const page = harness();
  assert.doesNotThrow(() => page.loaders[0].fire('error'));
  assert.equal(page.slots[0].root.hidden, true);
  assert.equal(page.timers.size, 0);
  assert.equal(page.observers.intersection.disconnected, true);
  page.load(); page.window.fire('resize'); page.window.fire('pageshow');
  assert.equal(page.requests.length, 0);
});

test('a blocked loader has one finite timeout, collapses, and never creates another loader', () => {
  const page = harness(); page.expire();
  assert.equal(page.slots[0].root.hidden, true);
  assert.equal(page.timers.size, 0);
  page.load(); page.window.fire('resize'); page.again();
  assert.equal(page.requests.length, 0);
  assert.equal(page.loaders.length, 1);
});

test('a queue exception collapses only the failing unit and cannot make the next unit reuse it', () => {
  const first = slot(), second = slot();
  const page = harness({ slots: [first, second], push(item, n) {
    if (n === 1) throw new Error('TagError');
    item.unit.setAttribute('data-adsbygoogle-status', 'done');
  } });
  assert.doesNotThrow(() => page.load());
  assert.deepEqual(page.requests, [first, second]);
  assert.equal(first.root.hidden, true);
  assert.equal(first.unit.classList.contains('adsbygoogle'), false);
  assert.equal(second.root.hidden, false);
  page.window.fire('resize'); assert.equal(page.requests.length, 2);
});

test('unfilled status collapses the entire label and unit while filled and optimized units remain visible', () => {
  const unfilled = slot(), filled = slot(), optimized = slot();
  const page = harness({ slots: [unfilled, filled, optimized] }); page.load();
  unfilled.unit.setAttribute('data-ad-status', 'unfilled');
  filled.unit.setAttribute('data-ad-status', 'filled');
  optimized.unit.setAttribute('data-ad-status', 'unfill-optimized');
  page.observers.mutation.fire();
  assert.equal(unfilled.root.hidden, true);
  assert.equal(filled.root.hidden, false);
  assert.equal(optimized.root.hidden, false);
  page.window.fire('resize'); assert.equal(page.requests.length, 3);
  assert.equal(unfilled.root.hidden, true, 'resizing cannot restore an unfilled unit');
});

test('already processed units never request again and a preexisting unfilled result stays collapsed', () => {
  const done = slot(); done.unit.setAttribute('data-adsbygoogle-status', 'done');
  const unfilled = slot({ status: 'unfilled' });
  const page = harness({ slots: [done, unfilled] }); page.load();
  assert.equal(page.requests.length, 0);
  assert.equal(unfilled.root.hidden, true);
});

test('invalid publisher content cannot create an external URL or run a request', () => {
  const page = harness({ publisher: 'ca-pub-1234567890123456?injected=true' });
  assert.equal(page.loaders.length, 0);
  assert.equal(page.requests.length, 0);
  assert.equal(page.slots[0].root.hidden, true);
});
