'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const http = require('../static/js/http.js');
const source = fs.readFileSync(path.join(__dirname, '../static/js/reading-progress.js'), 'utf8');
const key = 'texere.readingProgress.v1.7.4';
const storedPosition = (chapterId = '22', ratio = 0.4) => JSON.stringify({ chapterId, ratio });
const snapshot = (chapterId = '22', ratio = 0.4, url = '/books/4/chapters/2/') => ({
  progress: chapterId ? { chapterId, ratio, url, updatedAt: '2026-10-05T12:00:00Z' } : null,
  chapterIds: ['11', '22'],
});

function element() {
  const listeners = new Map();
  return {
    dataset: {}, attributes: {}, hidden: true, textContent: '',
    addEventListener(type, listener) { listeners.set(type, [...(listeners.get(type) || []), listener]); },
    fire(type, values = {}) {
      const event = { type, isTrusted: true, target: this, ...values };
      for (const listener of listeners.get(type) || []) listener(event);
    },
    getAttribute(name) { return this.attributes[name] ?? null; },
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
    focus(options) { this.focusOptions = options; },
  };
}

function page({ stored = {}, user = '7', current = '11', resumeRequested = false,
  storageBlocked = false, csrf = 'hidden-form-token', withHttp = true, returnURL = '' } = {}) {
  const state = new Map(Object.entries(stored)), requests = [], timers = new Map(), frames = [];
  const root = element(), panel = element(), prose = element(), resume = element(), clear = element();
  const target = element(), status = element(), sync = element(), token = { value: csrf };
  const retry = element(), choice = element(), device = element(), account = element();
  const finish = element();
  finish.dataset.done = '已記入閱讀日曆';
  finish.textContent = '標記本章讀完';
  const devicePosition = element(), accountPosition = element();
  choice.dataset.empty = '無閱讀紀錄';
  choice.querySelector = selector => ({ '[data-reading-device]': device, '[data-reading-account]': account,
    '[data-device-position]': devicePosition, '[data-account-position]': accountPosition })[selector];
  Object.assign(root.dataset, { readingUser: user, readingBook: '4', readingCurrent: current,
    readingSyncUrl: '/api/reading/books/4/progress/',
    readingResumeRequested: String(resumeRequested), readingReturnUrl: returnURL });
  Object.assign(panel.dataset, { clearedText: '本機已清除', unavailableText: '本機無法保存',
    syncLoadingText: '讀取中', syncSavingText: '同步中', syncSavedText: '已同步',
    syncClearedText: '會員已清除', syncFailedText: '同步失敗仍能閱讀', syncLocalText: '本機尚未同步' });
  const links = ['11', '22'].map((chapterId, index) => {
    const link = element();
    link.dataset.readingChapter = chapterId;
    link.attributes.href = `/books/4/chapters/${index + 1}/` + (returnURL ? `?return_to=${encodeURIComponent(returnURL)}` : '');
    link.querySelector = selector => ({ textContent: selector === '.toc-no' ? `第 ${index + 1} 章` : `章名 ${chapterId}` });
    return link;
  });
  root.querySelector = selector => ({ '[data-reading-resume]': panel, '#reader-prose': prose,
    '[data-reading-finish]': finish,
    '[name="csrfmiddlewaretoken"]': token })[selector];
  root.querySelectorAll = () => links;
  panel.querySelector = selector => ({ '[data-reading-resume-link]': resume, '[data-reading-resume-clear]': clear,
    '[data-reading-resume-target]': target, '[data-reading-resume-status]': status,
    '[data-reading-sync-status]': sync, '[data-reading-retry]': retry, '[data-reading-choice]': choice })[selector];
  const document = element();
  document.querySelector = () => root;
  document.documentElement = element(); document.body = element();
  Object.defineProperty(document, 'cookie', { get() { throw Error('CSRF cookie must not be read'); } });
  const window = element();
  window.scrollY = 0; window.innerHeight = 800; window.scrollCalls = [];
  window.scrollTo = options => { window.scrollCalls.push(options); window.scrollY = options.top; window.fire('scroll'); };
  window.requestAnimationFrame = callback => frames.push(callback);
  prose.contains = node => node === prose;
  prose.getBoundingClientRect = () => ({ top: 600 - window.scrollY, height: 2000 });
  if (withHttp) window.Texere = { http: { ...http, createClient(options) {
    return http.createClient({ ...options, fetch(url, init) {
      return new Promise((resolve, reject) => requests.push({ url, init, resolve, reject }));
    } });
  } } };
  const localStorage = {
    getItem(name) { if (storageBlocked) throw Error('blocked'); return state.get(name) ?? null; },
    setItem(name, value) { if (storageBlocked) throw Error('blocked'); state.set(name, value); },
    removeItem(name) { if (storageBlocked) throw Error('blocked'); state.delete(name); },
  };
  const sessionStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
  let serial = 0;
  vm.runInNewContext(source, { document, window, localStorage, sessionStorage,
    setTimeout(callback) { timers.set(++serial, callback); return serial; }, clearTimeout(id) { timers.delete(id); } });
  return { state, root, panel, prose, resume, clear, target, status, sync, token, window, requests,
    retry, choice, device, account, devicePosition, accountPosition, finish,
    tick() { for (const callback of timers.values()) callback(); timers.clear(); },
    frame() { frames.splice(0).forEach(callback => callback()); },
    read(y = 1200) { window.fire('wheel'); window.scrollY = y; window.fire('scroll'); },
    async reply(index = 0, data = snapshot(), code = 200) {
      requests[index].resolve({ ok: code >= 200 && code < 300, status: code, json: () => Promise.resolve(data) });
      await settle();
    },
  };
}

async function settle() { for (let index = 0; index < 15; index++) await Promise.resolve(); }

test('a short chapter can explicitly save its end, with no duplicate PUTs or premature success', async () => {
  const p = page(); await p.reply();
  assert.equal(p.finish.hidden, false);
  p.finish.fire('click'); p.finish.fire('click');
  assert.equal(p.requests.length, 2);
  assert.equal(p.requests[1].init.body, storedPosition('11', 1));
  assert.equal(p.requests[1].init.headers['X-Reading-Version'], snapshot().progress.updatedAt);
  assert.equal(p.finish.textContent, '同步中');
  await p.reply(1, snapshot('11', 1));
  assert.equal(p.finish.textContent, '已記入閱讀日曆');
  p.clear.fire('click');
  assert.equal(p.finish.textContent, '標記本章讀完');
  assert.equal(page({ user: 'anonymous' }).finish.hidden, true);
});

test('a failed sync retries the latest job once online and a failed GET can be retried manually', async () => {
  const p = page();
  p.requests[0].reject(Error('offline')); await settle();
  assert.equal(p.retry.hidden, false);
  p.retry.fire('click');
  assert.equal(p.requests[1].init.method, 'GET');
  await p.reply(1, snapshot(null));
  p.read(); p.tick();
  p.requests[2].reject(Error('offline')); await settle();
  assert.equal(p.retry.hidden, false);
  p.window.fire('online'); p.window.fire('online');
  assert.equal(p.requests.length, 4);
  assert.equal(p.requests[3].init.method, 'PUT');
  assert.equal(p.requests[3].init.headers['X-Reading-Version'], 'empty');
  assert.equal(p.requests[3].init.body, p.requests[2].init.body);
  await p.reply(3, snapshot('11'));
  assert.equal(p.retry.hidden, true);
  assert.equal(JSON.parse(p.state.get(key + '.sync')).dirty, false);
});

test('the account choice resolves a dirty local position without sending a write', async () => {
  const p = page({ stored: { [key]: storedPosition('11'), [key + '.sync']: JSON.stringify({ dirty: true, cleared: false }) } });
  await p.reply(0, snapshot('22', 0.85));
  assert.equal(p.choice.hidden, false);
  p.finish.fire('click');
  assert.equal(p.requests.length, 1);
  assert.match(p.devicePosition.textContent, /章名 11 · 40%/);
  assert.match(p.accountPosition.textContent, /章名 22 · 85%/);
  p.read(950); p.tick();
  assert.equal(p.state.get(key), storedPosition('11'));
  p.account.fire('click');
  assert.equal(p.requests.length, 1);
  assert.equal(p.choice.hidden, true);
  assert.equal(p.state.get(key), storedPosition('22', 0.85));
  assert.equal(p.resume.attributes.href, '/books/4/chapters/2/');
  assert.equal(JSON.parse(p.state.get(key + '.sync')).dirty, false);
});

test('a newer server version blocks autosave until the reader chooses the most recent local scroll', async () => {
  const p = page(); await p.reply();
  p.read(900); p.tick();
  assert.equal(p.requests[1].init.headers['X-Reading-Version'], snapshot().progress.updatedAt);
  p.read(1200);
  await p.reply(1, { error: { code: 'reading_progress_conflict' } }, 409);
  assert.equal(p.requests[2].init.method, 'GET');
  const current = snapshot('22', 0.9);
  current.progress.updatedAt = '2026-10-05T13:00:00Z';
  await p.reply(2, current);
  p.tick();
  assert.equal(p.choice.hidden, false);
  assert.equal(p.requests.length, 3);
  p.device.fire('click');
  assert.equal(p.requests[3].init.headers['X-Reading-Version'], current.progress.updatedAt);
  assert.equal(p.requests[3].init.body, storedPosition('11'));
  await p.reply(3, snapshot('11'));
  assert.equal(p.choice.hidden, true);
  assert.equal(p.sync.textContent, '已同步');
});

test('account clear and local clear are both selectable conflicts, revoked access never retries', async () => {
  const cleared = page({ stored: { [key + '.sync']: JSON.stringify({ dirty: true, cleared: true }) } });
  await cleared.reply();
  assert.equal(cleared.devicePosition.textContent, '無閱讀紀錄');
  cleared.device.fire('click');
  assert.equal(cleared.requests[1].init.method, 'DELETE');
  await cleared.reply(1, {}, 403);
  cleared.window.fire('online');
  assert.equal(cleared.retry.hidden, true);
  assert.equal(cleared.requests.length, 2);
  const local = page({ stored: { [key]: storedPosition(), [key + '.sync']: JSON.stringify({ dirty: true, cleared: false }) } });
  await local.reply(0, snapshot(null));
  assert.equal(local.accountPosition.textContent, '無閱讀紀錄');
  local.account.fire('click');
  assert.equal(local.state.has(key), false);
  assert.equal(local.resume.hidden, true);
});

test('opening a member page reads server state without writing or moving a shared URL', async () => {
  const p = page();
  assert.deepEqual(p.requests.map(request => request.init.method), ['GET']);
  assert.equal(p.requests[0].init.credentials, 'same-origin');
  assert.equal(p.requests[0].init.headers['X-CSRFToken'], 'hidden-form-token');
  await p.reply(); p.frame(); p.window.fire('scroll'); p.tick();
  assert.equal(p.requests.length, 1);
  assert.equal(p.state.get(key), storedPosition());
  assert.equal(p.resume.attributes.href, '/books/4/chapters/2/');
  assert.equal(p.window.scrollCalls.length, 0);
  assert.equal(p.sync.textContent, '已同步');
  for (const value of p.state.values()) assert.doesNotMatch(value, /url|content|正文/);
});

test('an explicit library continuation restores a server position and never writes from restoration', async () => {
  const p = page({ current: '22', resumeRequested: true });
  await p.reply(); p.frame(); p.tick();
  assert.equal(p.window.scrollCalls.length, 1);
  assert.equal(p.window.scrollCalls[0].top, 1200);
  assert.equal(p.requests.length, 1);
  assert.equal(p.prose.focusOptions.preventScroll, true);
});

test('real reading debounces one body-free PUT with CSRF read from the current hidden field', async () => {
  const p = page(); await p.reply(0, snapshot(null));
  p.window.scrollY = 1200; p.window.fire('scroll'); p.tick();
  assert.equal(p.requests.length, 1);
  p.token.value = 'refreshed-form-token';
  p.read(1100); p.read(1200); p.tick();
  assert.equal(p.requests.length, 2);
  const request = p.requests[1];
  assert.equal(request.init.method, 'PUT');
  assert.equal(request.init.keepalive, true);
  assert.equal(request.init.headers['X-CSRFToken'], 'refreshed-form-token');
  assert.deepEqual(JSON.parse(request.init.body), { chapterId: '11', ratio: 0.4 });
  await p.reply(1, snapshot('11', 0.4, '/books/4/chapters/1/'));
  assert.equal(p.sync.textContent, '已同步');
  assert.equal(JSON.parse(p.state.get(key + '.sync')).dirty, false);
});

test('late GET cannot replace position after actual reading has started or after it has saved', async () => {
  for (const flush of [false, true]) {
    const p = page({ stored: { [key]: storedPosition() } });
    p.read(); if (flush) p.tick();
    await p.reply(0, snapshot('22', 0.9));
    if (!flush) p.tick();
    assert.deepEqual(JSON.parse(p.state.get(key)), { chapterId: '11', ratio: 0.4 });
    assert.equal(p.requests[1].init.method, 'PUT');
  }
});

test('a delayed GET cannot replace a position already synchronized in another tab', async () => {
  const p = page();
  p.state.set(key, storedPosition('11', 0.8));
  p.state.set(key + '.sync', JSON.stringify({ dirty: false, cleared: false }));
  p.window.fire('storage', { key });
  await p.reply(0, snapshot());
  assert.equal(p.state.get(key), storedPosition('11', 0.8));
  assert.equal(p.resume.attributes.href, '/books/4/chapters/1/');
  assert.equal(p.sync.dataset.state, 'saved');
  assert.equal(p.requests.length, 1);
});

test('a different tab supersedes queued writes and a late PUT cannot mark its position synced', async () => {
  const p = page(); await p.reply();
  p.read(900); p.tick();
  p.read(1200); p.tick();
  assert.equal(p.requests.length, 2);
  p.state.set(key, storedPosition('22', 0.8));
  p.state.set(key + '.sync', JSON.stringify({ dirty: true, cleared: false }));
  p.window.fire('storage', { key });
  await p.reply(1, snapshot('11', 0.25));
  assert.equal(p.requests.length, 2, 'discard the older queued write');
  assert.equal(p.state.get(key), storedPosition('22', 0.8));
  assert.equal(JSON.parse(p.state.get(key + '.sync')).dirty, true);
  assert.equal(p.sync.dataset.state, 'local');
  p.state.set(key + '.sync', JSON.stringify({ dirty: false, cleared: false }));
  p.window.fire('storage', { key: key + '.sync' });
  assert.equal(p.sync.dataset.state, 'saved');
  p.read(); p.tick();
  assert.equal(p.requests.length, 3, 'a new gesture can still save in this tab');
});

test('a late DELETE does not discard a new position or its dirty flag in another tab', async () => {
  const p = page(); await p.reply();
  p.clear.fire('click');
  p.state.set(key, storedPosition('11', 0.6));
  const marker = JSON.stringify({ dirty: true, cleared: false });
  p.state.set(key + '.sync', marker);
  p.window.fire('storage', { key });
  await p.reply(1, snapshot(null));
  assert.equal(p.state.get(key), storedPosition('11', 0.6));
  assert.equal(p.state.get(key + '.sync'), marker);
  assert.equal(p.sync.dataset.state, 'local');
  assert.equal(p.status.hidden, true);
});

test('failed synchronization leaves the real local position available and preserves unsynced metadata on reload', async () => {
  const p = page(); await p.reply(0, snapshot(null));
  p.read(); p.tick(); p.requests[1].reject(Error('offline')); await settle();
  assert.equal(p.sync.textContent, '同步失敗仍能閱讀');
  assert.equal(p.resume.hidden, false);
  assert.equal(p.state.get(key), storedPosition('11'));
  const next = page({ stored: Object.fromEntries(p.state) });
  await next.reply(0, snapshot('22', 0.9));
  assert.equal(next.state.get(key), storedPosition('11'));
  assert.equal(next.target.textContent, '章名 11');
  assert.equal(next.sync.textContent, '本機尚未同步');
  assert.equal(next.requests.length, 1);
});

test('explicit clear waits behind an in-flight PUT and cannot be resurrected by its response', async () => {
  const p = page(); await p.reply();
  p.read(); p.tick(); p.clear.fire('click');
  assert.equal(p.requests.length, 2);
  assert.equal(p.state.has(key), false);
  await p.reply(1, snapshot('11', 0.4, '/books/4/chapters/1/'));
  assert.equal(p.requests[2].init.method, 'DELETE');
  assert.equal(p.resume.hidden, true);
  assert.equal(p.state.has(key), false);
  await p.reply(2, { progress: null });
  assert.equal(p.sync.textContent, '會員已清除');
  assert.equal(p.clear.hidden, true);
  assert.equal(p.state.has(key + '.sync'), false);
});

test('failed clear remains explicitly retryable on reload and old server state does not resurrect it', async () => {
  const p = page(); await p.reply(); p.clear.fire('click');
  p.requests[1].reject(Error('offline')); await settle();
  assert.equal(p.clear.hidden, false);
  const next = page({ stored: Object.fromEntries(p.state) }); await next.reply();
  assert.equal(next.resume.hidden, true);
  assert.equal(next.clear.hidden, false);
  assert.equal(next.sync.textContent, '本機尚未同步');
  next.clear.fire('click'); await next.reply(1, { progress: null });
  assert.equal(next.sync.textContent, '會員已清除');
});

test('clear invalidates a still-loading GET and new reading after DELETE wins in request order', async () => {
  const p = page({ stored: { [key]: storedPosition() } });
  p.clear.fire('click'); await p.reply(0);
  assert.equal(p.resume.hidden, true);
  p.read(); p.tick(); assert.equal(p.requests.length, 2);
  await p.reply(1, { progress: null });
  assert.equal(p.requests[2].init.method, 'PUT');
  await p.reply(2, snapshot('11', 0.4, '/books/4/chapters/1/'));
  assert.equal(p.state.get(key), storedPosition('11'));
  assert.equal(p.sync.textContent, '已同步');
});

test('deleted or unpublished chapter IDs invalidate local resume before rendering a link', async () => {
  const p = page({ stored: { [key]: storedPosition() } });
  await p.reply(0, { progress: null, chapterIds: ['11'] });
  assert.equal(p.resume.hidden, true);
  assert.equal(p.resume.getAttribute('href'), null);
  assert.equal(p.state.has(key), false);
});

test('changed privacy or age permission suppresses a stale local URL while a transient failure preserves local reading', async () => {
  for (const code of [401, 403, 404, 503]) {
    const p = page({ stored: { [key]: storedPosition() } });
    await p.reply(0, { error: { message: 'unavailable' } }, code);
    assert.equal(p.resume.hidden, code !== 503);
    assert.equal(p.sync.textContent, '同步失敗仍能閱讀');
  }
});

test('permission failures during pending reading or PUT suppress old URLs and stop further saves', async () => {
  const loading = page({ stored: { [key]: storedPosition() } });
  loading.read(); await loading.reply(0, { error: {} }, 404); loading.tick();
  assert.equal(loading.resume.hidden, true);
  assert.equal(loading.requests.length, 1);
  loading.read(); loading.tick();
  assert.equal(loading.requests.length, 1);
  const saving = page(); await saving.reply(); saving.read(); saving.tick();
  await saving.reply(1, { error: {} }, 403);
  assert.equal(saving.resume.hidden, true);
  saving.read(); saving.tick();
  assert.equal(saving.requests.length, 2);
  assert.equal(saving.sync.textContent, '同步失敗仍能閱讀');
});

test('remote reordered URL is used only in memory and external or malformed URLs fall back to current TOC', async () => {
  for (const url of ['/books/4/chapters/1/', '//evil.test/', 'https://evil.test/', '/\\evil.test/', '/bad path/']) {
    const p = page(); await p.reply(0, snapshot('22', 0.4, url));
    assert.equal(p.resume.attributes.href, url === '/books/4/chapters/1/' ? url : '/books/4/chapters/2/');
    assert.equal(p.state.get(key), storedPosition());
  }
});

test('async remote resume retains the validated reading source without storing URLs or losing remote query and fragment', async () => {
  for (const returnURL of ['/books/?q=星 河&genre=冒險&page=2', '/my/reading/?tab=recent']) {
    for (const remoteURL of ['/books/4/chapters/1/', '/books/4/chapters/1/?resume=1#reader-prose']) {
      const p = page({ returnURL });
      await p.reply(0, snapshot('22', 0.4, remoteURL));
      const href = new URL(p.resume.attributes.href, 'https://texere.test');
      assert.equal(href.pathname, '/books/4/chapters/1/');
      assert.deepEqual(href.searchParams.getAll('return_to'), [returnURL]);
      assert.equal(href.searchParams.get('resume'), remoteURL.includes('?') ? '1' : null);
      assert.equal(href.hash, remoteURL.includes('#') ? '#reader-prose' : '');
      for (const value of p.state.values()) assert.doesNotMatch(value, /return_to|\/books\/|\/my\/reading\/|url|content/);
      assert.equal(p.requests.length, 1);
      p.window.fire('pageshow', { persisted: true });
      await p.reply(1, snapshot('22', 0.4, remoteURL));
      assert.deepEqual(new URL(p.resume.attributes.href, 'https://texere.test').searchParams.getAll('return_to'), [returnURL]);
    }
  }
  const direct = page();
  await direct.reply(0, snapshot('22', 0.4, '/books/4/chapters/1/?resume=1#reader-prose'));
  assert.equal(direct.resume.attributes.href, '/books/4/chapters/1/?resume=1#reader-prose');
});

test('local and malformed-remote fallbacks keep their existing source parameter exactly once', async () => {
  const returnURL = '/books/?q=星河&page=2&cost=free';
  for (const remoteURL of [null, '//outside.test/', '/bad path/']) {
    const p = page({ returnURL, stored: { [key]: storedPosition() } });
    const localHref = p.resume.attributes.href;
    assert.deepEqual(new URL(localHref, 'https://texere.test').searchParams.getAll('return_to'), [returnURL]);
    await p.reply(0, remoteURL === null ? snapshot(null) : snapshot('22', 0.4, remoteURL));
    assert.equal(p.resume.attributes.href, localHref);
    assert.equal(p.state.get(key), storedPosition());
  }
});

test('remote URL returned after saving reading position also preserves the current source without altering PUT data', async () => {
  const returnURL = '/my/reading/?tab=recent';
  const p = page({ returnURL });
  await p.reply(0, snapshot(null));
  p.read(); p.tick();
  assert.deepEqual(JSON.parse(p.requests[1].init.body), { chapterId: '11', ratio: 0.4 });
  await p.reply(1, snapshot('11', 0.4, '/books/4/chapters/1/'));
  assert.deepEqual(new URL(p.resume.attributes.href, 'https://texere.test').searchParams.getAll('return_to'), [returnURL]);
  assert.equal(p.state.get(key), storedPosition('11'));
});

test('synchronized local state follows a member clear while legacy anonymous-local state is preserved without an automatic upload', async () => {
  const synced = page({ stored: { [key]: storedPosition(), [key + '.sync']: JSON.stringify({ dirty: false, cleared: false }) } });
  await synced.reply(0, snapshot(null));
  assert.equal(synced.resume.hidden, true);
  assert.equal(synced.state.has(key), false);
  const legacy = page({ stored: { [key]: storedPosition() } }); await legacy.reply(0, snapshot(null));
  assert.equal(legacy.resume.hidden, false);
  assert.equal(legacy.sync.textContent, '本機尚未同步');
  assert.equal(legacy.requests.length, 1);
});

test('blocked localStorage still allows member synchronization and anonymous readers never issue API requests', async () => {
  const member = page({ storageBlocked: true }); await member.reply(0, snapshot(null));
  member.read(); member.tick(); await member.reply(1, snapshot('11', 0.4, '/books/4/chapters/1/'));
  assert.equal(member.sync.textContent, '已同步');
  assert.equal(member.status.textContent, '本機無法保存');
  const guest = page({ user: 'anonymous' }); guest.read(); guest.tick();
  assert.equal(guest.requests.length, 0);
  assert.equal(guest.state.get('texere.readingProgress.v1.anonymous.4'), storedPosition('11'));
});

test('a member without the HTTP module receives a failure status while reading stays local', () => {
  const p = page({ withHttp: false }); p.read(); p.tick();
  assert.equal(p.sync.textContent, '同步失敗仍能閱讀');
  assert.equal(p.state.get(key), storedPosition('11'));
});

test('synthetic wheel events and programmatic scrolls never synchronize a new position', async () => {
  const p = page(); await p.reply();
  p.window.fire('wheel', { isTrusted: false }); p.window.scrollY = 1200; p.window.fire('scroll'); p.tick();
  p.window.fire('pagehide');
  assert.equal(p.requests.length, 1);
  assert.equal(p.state.get(key), storedPosition());
});
