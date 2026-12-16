'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../static/js/reading-progress.js'), 'utf8');
const key = (user = '7', book = '4') => `texere.readingProgress.v1.${user}.${book}`;
const progress = (chapterId = '22', ratio = 0.4) => JSON.stringify({ chapterId, ratio });

function element() {
  const handlers = new Map();
  return {
    dataset: {}, attributes: {}, hidden: true, textContent: '',
    addEventListener(type, fn) { handlers.set(type, [...(handlers.get(type) || []), fn]); },
    fire(type, values = {}) {
      const event = { type, isTrusted: true, target: this, ...values };
      for (const fn of handlers.get(type) || []) fn(event);
    },
    getAttribute(name) { return this.attributes[name] ?? null; },
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
    focus(options) { this.focusOptions = options; },
  };
}

function harness({ stored = {}, session = {}, user = '7', book = '4', current = '11',
  explicit = false, blocked = false, writeBlocked = false, sessionBlocked = false,
  chapters = [['11', '/books/4/chapters/1/'], ['22', '/books/4/chapters/2/']],
} = {}) {
  const state = new Map(Object.entries(stored)), intents = new Map(Object.entries(session));
  const root = element(), panel = element(), resume = element(), clear = element(), target = element(), status = element();
  Object.assign(root.dataset, { readingUser: user, readingBook: book, readingCurrent: current,
    readingExplicit: String(explicit) });
  Object.assign(panel.dataset, { clearedText: '已清除', unavailableText: '目前無法保存' });
  const links = chapters.map(([id, href]) => {
    const link = element(); link.dataset.readingChapter = id; link.attributes.href = href;
    link.querySelector = () => ({ textContent: '章名 ' + id });
    return link;
  });
  const prose = element();
  prose.contains = node => node === prose || node.parent === prose;
  let articleTop = 600, articleHeight = 2000;
  const window = element();
  window.scrollY = 0; window.innerHeight = 800; window.scrollCalls = [];
  window.scrollTo = options => { window.scrollCalls.push(options); window.scrollY = options.top; window.fire('scroll'); };
  const frames = [];
  window.requestAnimationFrame = fn => frames.push(fn);
  prose.getBoundingClientRect = () => ({ top: articleTop - window.scrollY, height: articleHeight });
  root.querySelector = selector => ({ '[data-reading-resume]': panel, '#reader-prose': prose })[selector];
  root.querySelectorAll = () => links;
  panel.querySelector = selector => ({ '[data-reading-resume-link]': resume, '[data-reading-resume-clear]': clear,
    '[data-reading-resume-target]': target, '[data-reading-resume-status]': status })[selector];
  const document = element(); document.querySelector = () => root;
  document.documentElement = element(); document.body = element();
  const timers = new Map(); let serial = 0;
  const localStorage = {
    getItem(name) { if (blocked) throw Error('blocked'); return state.get(name) ?? null; },
    setItem(name, value) { if (blocked || writeBlocked) throw Error('blocked'); state.set(name, value); },
    removeItem(name) { if (blocked || writeBlocked) throw Error('blocked'); state.delete(name); },
  };
  const sessionStorage = {
    getItem(name) { if (sessionBlocked) throw Error('blocked'); return intents.get(name) ?? null; },
    setItem(name, value) { if (sessionBlocked) throw Error('blocked'); intents.set(name, value); },
    removeItem(name) { if (sessionBlocked) throw Error('blocked'); intents.delete(name); },
  };
  vm.runInNewContext(source, { document, window, localStorage, sessionStorage,
    setTimeout(fn) { timers.set(++serial, fn); return serial; }, clearTimeout(id) { timers.delete(id); },
  });
  return { root, panel, resume, clear, target, status, prose, state, intents, window, document,
    tick() { for (const fn of timers.values()) fn(); timers.clear(); },
    frame() { frames.splice(0).forEach(fn => fn()); },
    read(y = 1200) { window.fire('wheel'); window.scrollY = y; window.fire('scroll'); },
    geometry(top, height) { articleTop = top; articleHeight = height; },
  };
}

test('opening the first chapter or a shared chapter never replaces or automatically follows saved progress', () => {
  for (const explicit of [false, true]) {
    const page = harness({ stored: { [key()]: progress() }, explicit });
    page.frame(); page.window.fire('scroll'); page.window.fire('pagehide'); page.tick();
    assert.equal(page.state.get(key()), progress());
    assert.equal(page.resume.attributes.href, '/books/4/chapters/2/');
    assert.equal(page.resume.hidden, false);
    assert.equal(page.target.textContent, '章名 22');
    assert.equal(page.window.scrollCalls.length, 0);
  }
});

test('meaningful scrolling saves only stable chapter ID and a bounded position, and flushes on pagehide', () => {
  const page = harness();
  page.window.scrollY = 1200; page.window.fire('scroll'); page.tick();
  assert.equal(page.state.size, 0);
  page.read(); page.window.fire('pagehide');
  assert.deepEqual(JSON.parse(page.state.get(key())), { chapterId: '11', ratio: 0.4 });
  page.read(9000); page.tick();
  assert.deepEqual(JSON.parse(page.state.get(key())), { chapterId: '11', ratio: 1 });
});

test('reading intent above the article and unrelated keys or editable fields do not create progress', () => {
  const page = harness();
  page.geometry(1200, 2000);
  page.window.fire('keydown', { key: 'a' }); page.window.fire('scroll'); page.tick();
  page.window.fire('keydown', { key: 'ArrowDown', target: { closest: () => ({}) } });
  page.window.fire('scroll'); page.tick();
  page.window.fire('wheel'); page.window.fire('scroll'); page.tick();
  assert.equal(page.state.size, 0);
  page.window.scrollY = 1400; page.window.fire('keydown', { key: 'PageDown' });
  page.window.fire('scroll'); page.tick();
  assert.equal(JSON.parse(page.state.get(key())).chapterId, '11');
});

test('the current table of contents resolves stable IDs after chapter ordering changes', () => {
  const page = harness({ stored: { [key()]: progress() },
    chapters: [['22', '/books/4/chapters/1/?from=mine'], ['11', '/books/4/chapters/2/?from=mine']] });
  assert.equal(page.resume.attributes.href, '/books/4/chapters/1/?from=mine');
});

test('deleted chapters and malformed, oversized or out-of-range records cannot create a resume link', () => {
  const invalid = ['{', 'null', '[]', progress('99'), progress('022'), progress('9007199254740992'),
    progress('22', -0.1), progress('22', 1.1), progress('22', '0.4'),
    JSON.stringify({ chapterId: '22', ratio: 0.4, url: 'https://evil.test' }), ' '.repeat(161)];
  for (const value of invalid) {
    const page = harness({ stored: { [key()]: value } });
    assert.equal(page.resume.hidden, true, value);
    assert.equal(page.resume.getAttribute('href'), null);
    page.read(); page.tick();
    assert.equal(JSON.parse(page.state.get(key())).chapterId, '11');
  }
});

test('member and anonymous progress remain separate and other books are untouched', () => {
  const stored = { [key('anonymous')]: progress('11', 0.2), [key('8')]: progress(), [key('7', '5')]: progress() };
  const page = harness({ stored });
  assert.equal(page.resume.hidden, true);
  page.read(); page.tick();
  for (const [name, value] of Object.entries(stored)) assert.equal(page.state.get(name), value);
  const guest = harness({ stored, user: 'anonymous' });
  assert.equal(guest.target.textContent, '章名 11');
});

test('continuing in the current chapter scrolls only after a click and preserves the saved ratio', () => {
  const page = harness({ stored: { [key()]: progress('11') } });
  let prevented = false;
  page.resume.fire('click', { button: 0, preventDefault() { prevented = true; } });
  page.tick();
  assert.equal(prevented, true);
  assert.equal(page.window.scrollCalls[0].top, 1200);
  assert.equal(page.prose.focusOptions.preventScroll, true);
  assert.equal(page.state.get(key()), progress('11'));
});

test('a cross-chapter click carries a one-time intent and cancels pending writes from the original page', () => {
  const start = harness({ stored: { [key()]: progress() } });
  start.read(1300);
  start.resume.fire('click', { button: 0 });
  start.window.fire('pagehide'); start.tick();
  assert.equal(start.state.get(key()), progress());
  assert.equal(start.intents.get(key() + '.resume'), '22');
  const destination = harness({ current: '22', explicit: true, stored: Object.fromEntries(start.state),
    session: Object.fromEntries(start.intents) });
  destination.frame();
  assert.equal(destination.window.scrollCalls[0].top, 1200);
  assert.equal(destination.intents.size, 0);
  const shared = harness({ current: '22', explicit: true, stored: Object.fromEntries(start.state) });
  shared.frame();
  assert.equal(shared.window.scrollCalls.length, 0);
});

test('new-tab clicks and mismatched resume intents cannot trigger later automatic restoration', () => {
  const page = harness({ stored: { [key()]: progress() } });
  page.resume.fire('click', { button: 0, ctrlKey: true });
  assert.equal(page.intents.size, 0);
  const mismatch = harness({ stored: { [key()]: progress() }, explicit: true,
    session: { [key() + '.resume']: '22' } });
  mismatch.frame();
  assert.equal(mismatch.window.scrollCalls.length, 0);
  assert.equal(mismatch.intents.size, 0);
});

test('clearing this book cancels pending writes and requires fresh reading before saving again', () => {
  const page = harness({ stored: { [key()]: progress(), [key('8')]: progress() } });
  page.read(); page.clear.fire('click'); page.tick(); page.window.fire('scroll'); page.window.fire('pagehide');
  assert.equal(page.state.has(key()), false);
  assert.equal(page.state.has(key('8')), true);
  assert.equal(page.resume.hidden, true);
  assert.equal(page.clear.hidden, true);
  assert.equal(page.status.textContent, '已清除');
  page.read(1300); page.tick();
  assert.equal(JSON.parse(page.state.get(key())).chapterId, '11');
});

test('storage failures leave reading functional and display the configured explanation', () => {
  for (const options of [{ blocked: true }, { writeBlocked: true }]) {
    const page = harness(options);
    page.read(); page.tick();
    assert.equal(page.status.textContent, '目前無法保存');
    assert.equal(page.state.size, 0);
  }
  const page = harness({ stored: { [key()]: progress() }, sessionBlocked: true });
  page.resume.fire('click', { button: 0 });
  assert.equal(page.resume.attributes.href, '/books/4/chapters/2/');
});

test('a clear in another tab cancels pending writes and browser back restores recording ability', () => {
  const page = harness({ stored: { [key()]: progress() } });
  page.read(); page.state.delete(key()); page.window.fire('storage', { key: key() }); page.tick();
  assert.equal(page.state.has(key()), false);
  page.state.set(key(), progress()); page.window.fire('storage', { key: key() });
  page.resume.fire('click', { button: 0 }); page.window.fire('pageshow', { persisted: true });
  page.read(); page.tick();
  assert.equal(JSON.parse(page.state.get(key())).chapterId, '11');
});

test('hidden-tab transitions flush a position only after actual reading', () => {
  const page = harness();
  page.document.hidden = true; page.document.fire('visibilitychange');
  assert.equal(page.state.size, 0);
  page.read(); page.document.fire('visibilitychange');
  assert.equal(JSON.parse(page.state.get(key())).ratio, 0.4);
});

test('dragging or clicking the native scrollbar records a position only after actual scrolling', () => {
  for (const [type, target] of [['pointerdown', 'documentElement'], ['mousedown', 'body']]) {
    const page = harness({ stored: { [key()]: progress() } });
    page.window.fire(type, { button: 0, target: page.document[target] });
    page.tick(); page.window.fire('pagehide');
    assert.equal(page.state.get(key()), progress());
    page.window.scrollY = 1200; page.window.fire('scroll'); page.window.fire('pagehide');
    assert.deepEqual(JSON.parse(page.state.get(key())), { chapterId: '11', ratio: 0.4 });
  }
});

test('dragging prose can record reading but controls, secondary buttons and synthetic gestures cannot arm it', () => {
  const page = harness();
  page.window.fire('pointerdown', { button: 0, target: { parent: page.prose } });
  page.window.scrollY = 1200; page.window.fire('scroll'); page.tick();
  assert.equal(JSON.parse(page.state.get(key())).ratio, 0.4);
  for (const options of [
    { button: 2 }, { button: 0, isPrimary: false }, { button: 0, isTrusted: false },
    { button: 0, target: { closest: () => ({}) } }, { button: 0, target: element() },
  ]) {
    const ignored = harness({ stored: { [key()]: progress() } });
    ignored.window.fire('pointerdown', { target: ignored.document.documentElement, ...options });
    ignored.window.scrollY = 1200; ignored.window.fire('scroll'); ignored.tick();
    assert.equal(ignored.state.get(key()), progress());
  }
});
