'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { mount } = require('../static/js/samples.js');
const tick = () => new Promise(setImmediate);
const settled = async () => { for (let i = 0; i < 10; i += 1) await tick(); };

function el(attributes = {}, props = {}) {
  const listeners = {};
  return Object.assign({
    attributes: { ...attributes }, hidden: false, textContent: '', value: '', checked: false, children: {},
    getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    hasAttribute(name) { return Object.hasOwn(this.attributes, name); },
    querySelector(selector) { return this.children[selector] || null; },
    closest() { return null; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    fire(type, extra = {}) {
      const event = { target: this, button: 0, defaultPrevented: false, ...extra };
      event.preventDefault = () => { event.defaultPrevented = true; };
      for (const fn of listeners[type] || []) fn(event);
      return event.defaultPrevented;
    },
  }, props);
}

function json(body, status = 200) { return new Response(JSON.stringify(body), { status }); }
function saved(extra = {}) {
  return json({ id: 5, version: 'v2', label: '海風', chars: '8 字', is_active: false, updated_at: '2026/11/23 21:30', budget: '新額度', ...extra });
}

function setup(responses = []) {
  const queue = [...responses], requests = [], timers = new Map();
  let nextTimer = 0;
  const status = el({}, { textContent: '修改會自動儲存' });
  const bar = el({
    'data-save-state': 'ready', 'data-text-pending': '準備儲存', 'data-text-saving': '正在儲存',
    'data-text-saved': '已儲存', 'data-text-failed': '尚未儲存',
  });
  status.parentElement = bar;
  const retry = el({}, { hidden: true });
  const budget = el({}, { textContent: '舊額度' });
  const page = el({ 'data-save-error': '儲存失敗' });
  const fields = {
    title: el(), focus: el(), content: el({}, { value: '原文' }), active: el({}, { checked: true }),
  };
  const error = el({}, { hidden: true });
  const saveButton = el();
  const card = {
    label: el({}, { textContent: '範文 1' }), chars: el({}, { textContent: '2 字' }), updated: el(),
    inactive: el({}, { hidden: true }),
  };
  const article = el();
  article.children = {
    '[data-sample-label]': card.label, '[data-sample-chars]': card.chars,
    '[data-sample-updated]': card.updated, '[data-sample-inactive]': card.inactive,
  };
  const form = el({ 'data-sample-autosave': '/api/books/1/samples/5/', method: 'post' });
  form.children = {
    '[name="title"]': fields.title, '[name="focus"]': fields.focus, '[name="content"]': fields.content,
    '[name="is_active"]': fields.active, '[data-sample-error]': error, '[data-sample-save]': saveButton,
    'input[name="csrfmiddlewaretoken"]': el({}, { value: 'token' }),
    'input[name="expected_version"]': el({}, { value: 'v1' }),
  };
  form.closest = selector => (selector === 'article' ? article : null);
  const doc = el();
  doc.visibilityState = 'visible';
  doc.querySelectorAll = selector => (selector === 'form[data-sample-autosave]' ? [form] : []);
  doc.querySelector = selector => ({ '[data-save-error]': page, '[data-samples-budget]': budget })[selector] || null;
  doc.getElementById = id => ({ 'workspace-save-status': status, 'workspace-save-retry': retry })[id] || null;
  const win = el();
  win.location = { href: '/my/books/1/samples/' };
  mount(doc, win, {
    request(method, url, data) {
      requests.push({ method, url, data });
      const next = queue.shift();
      return Promise.resolve(next || saved());
    },
    setTimeout(fn) { nextTimer += 1; timers.set(nextTimer, fn); return nextTimer; },
    clearTimeout(id) { timers.delete(id); },
  });
  function runTimers() {
    const pending = Array.from(timers.values());
    timers.clear();
    pending.forEach(fn => fn());
  }
  function link(href) {
    const anchor = el({ href });
    anchor.closest = selector => (selector === 'a[href]' ? anchor : null);
    return anchor;
  }
  return { form, fields, error, saveButton, card, budget, status, bar, retry, doc, win, requests, runTimers, link };
}

test('editing saves every field once after the pause and refreshes the card and budget', async () => {
  const s = setup();
  assert.equal(s.saveButton.hidden, true, '自動儲存時隱藏儲存鈕');
  s.fields.title.value = '海風';
  s.form.fire('input');
  assert.equal(s.status.textContent, '準備儲存');
  assert.equal(s.bar.getAttribute('data-save-state'), 'pending');
  s.fields.content.value = '第一段';
  s.form.fire('input');
  s.fields.active.checked = false;
  s.form.fire('change');
  assert.equal(s.requests.length, 0);
  s.runTimers();
  assert.equal(s.status.textContent, '正在儲存');
  await tick();
  assert.deepEqual(s.requests, [{
    method: 'PATCH', url: '/api/books/1/samples/5/',
    data: { title: '海風', focus: '', content: '第一段', is_active: false, expected_version: 'v1' },
  }]);
  await settled();
  assert.equal(s.status.textContent, '已儲存');
  assert.equal(s.bar.getAttribute('data-save-state'), 'saved');
  assert.equal(s.card.label.textContent, '海風');
  assert.equal(s.card.chars.textContent, '8 字');
  assert.equal(s.card.updated.textContent, '2026/11/23 21:30');
  assert.equal(s.card.inactive.hidden, false);
  assert.equal(s.budget.textContent, '新額度');
  assert.equal(s.error.hidden, true);
});

test('queued edits wait for the previous response body before choosing a version', async () => {
  let release;
  const first = { ok: true, status: 200, json: () => new Promise(resolve => { release = resolve; }) };
  const s = setup([first, saved({ version: 'v3' })]);
  s.fields.content.value = '第一版';
  s.form.fire('input');
  s.runTimers();
  await tick();
  s.fields.content.value = '第二版';
  s.form.fire('input');
  s.runTimers();
  await tick();
  assert.equal(s.requests.length, 1);
  release({ label: '第一版', version: 'v2' });
  await settled();
  assert.deepEqual(s.requests.map(r => [r.data.content, r.data.expected_version]), [
    ['第一版', 'v1'], ['第二版', 'v2'],
  ]);
  assert.equal(s.form.querySelector('input[name="expected_version"]').value, 'v3');
  assert.equal(s.bar.getAttribute('data-save-state'), 'saved');
});

test('conflicts preserve typed text, block queued writes and keep warning when leaving', async () => {
  const message = '其他分頁已更新這篇範文。請先複製，再重新整理。';
  const s = setup([json({ error: { code: 'conflict', message } }, 409)]);
  for (const value of ['第一版', '未送出的新稿']) {
    s.fields.content.value = value;
    s.form.fire('input');
    s.runTimers();
  }
  await settled();
  assert.equal(s.error.textContent, message);
  assert.equal(s.error.hidden, false);
  assert.equal(s.retry.hidden, true);
  assert.equal(s.bar.getAttribute('data-save-state'), 'failed');
  assert.equal(s.win.fire('beforeunload'), true);
  assert.equal(s.fields.content.value, '未送出的新稿');
  s.fields.content.value = '仍可繼續編輯和複製';
  s.form.fire('input');
  s.runTimers();
  s.doc.fire('keydown', { key: 's', ctrlKey: true });
  s.doc.fire('click', { target: s.link('/away/') });
  s.win.fire('pagehide');
  await settled();
  assert.equal(s.requests.length, 1);
  assert.equal(s.fields.content.value, '仍可繼續編輯和複製');
  assert.equal(s.win.location.href, '/my/books/1/samples/');
  assert.equal(s.form.querySelector('input[name="expected_version"]').value, 'v1');
});

test('a busy database can be retried with the same version and subsequent edits advance it', async () => {
  const s = setup([json({ error: { code: 'busy', message: '稍後重試' } }, 409), saved()]);
  s.fields.title.value = '海風';
  s.form.fire('input');
  s.runTimers();
  await settled();
  assert.equal(s.retry.hidden, false);
  s.retry.fire('click');
  await settled();
  assert.equal(s.retry.hidden, true);
  s.fields.content.value = '接著寫';
  s.form.fire('input');
  s.runTimers();
  await settled();
  assert.deepEqual(s.requests.map(r => r.data.expected_version), ['v1', 'v1', 'v2']);
});

test('a successful status without a version cannot mark the draft as saved', async () => {
  const s = setup([saved({ version: '' })]);
  s.fields.content.value = '先保留';
  s.form.fire('input');
  s.runTimers();
  await settled();
  assert.equal(s.bar.getAttribute('data-save-state'), 'failed');
  assert.equal(s.fields.content.value, '先保留');
  assert.equal(s.form.querySelector('input[name="expected_version"]').value, 'v1');
});

test('a rejected save shows the server message with a retry, and the next good save clears both', async () => {
  const s = setup([json({ error: { code: 'invalid', message: '請貼上範文內容。' } }, 400), saved({ is_active: true })]);
  s.fields.content.value = '';
  s.form.fire('input');
  s.runTimers();
  await settled();
  assert.equal(s.error.hidden, false);
  assert.equal(s.error.textContent, '請貼上範文內容。');
  assert.equal(s.bar.getAttribute('data-save-state'), 'failed');
  assert.equal(s.status.textContent, '尚未儲存');
  assert.equal(s.retry.hidden, false);
  assert.equal(s.fields.content.value, '', '原稿留在欄位裡');

  s.fields.content.value = '補回內容';
  s.form.fire('input');
  s.runTimers();
  await settled();
  assert.equal(s.error.hidden, true);
  assert.equal(s.bar.getAttribute('data-save-state'), 'saved');
  assert.equal(s.retry.hidden, true);
  assert.equal(s.card.inactive.hidden, true);
});

test('leaving through a link saves the queued edit first, and a failed save keeps the page', async () => {
  const s = setup();
  s.fields.title.value = '新標題';
  s.form.fire('input');
  const tab = s.link('/my/books/1/?tab=settings');
  assert.equal(s.doc.fire('click', { target: tab }), true);
  await settled();
  assert.equal(s.requests.length, 1, '不等延遲，立即送出排程中的修改');
  assert.equal(s.win.location.href, '/my/books/1/?tab=settings');

  const failing = setup([json({}, 500), json({}, 500)]);
  failing.fields.title.value = '存不進去';
  failing.form.fire('input');
  failing.doc.fire('click', { target: failing.link('/my/books/') });
  await settled();
  assert.equal(failing.win.location.href, '/my/books/1/samples/');
  assert.equal(failing.bar.getAttribute('data-save-state'), 'failed');
  assert.equal(failing.error.textContent, '儲存失敗');
});

test('closing the page warns only while an edit is unsaved', async () => {
  const s = setup();
  assert.equal(s.win.fire('beforeunload'), false);
  s.fields.focus.value = '短句';
  s.form.fire('input');
  assert.equal(s.win.fire('beforeunload'), true);
  s.runTimers();
  await settled();
  assert.equal(s.win.fire('beforeunload'), false);
});

test('other POST forms wait for the save, GET forms and quiet pages are left alone', async () => {
  const s = setup();
  let submitted = 0;
  const addForm = el({ method: 'post' }, { submit() { submitted += 1; } });
  const exportForm = el({ method: 'get' });
  assert.equal(s.doc.fire('submit', { target: addForm }), false, '沒有待存修改時照常送出');
  s.fields.content.value = '改過';
  s.form.fire('input');
  assert.equal(s.doc.fire('submit', { target: exportForm }), false);
  assert.equal(s.doc.fire('submit', { target: addForm }), true);
  await settled();
  assert.equal(s.requests.length, 1);
  assert.equal(submitted, 1);
});

test('Enter in a field and Ctrl+S save right away without reloading', async () => {
  const s = setup();
  s.fields.title.value = '按 Enter';
  s.form.fire('input');
  assert.equal(s.form.fire('submit'), true);
  await settled();
  assert.equal(s.requests.length, 1);
  s.fields.title.value = '按 Ctrl+S';
  s.form.fire('input');
  assert.equal(s.doc.fire('keydown', { key: 's', ctrlKey: true }), true);
  await settled();
  assert.equal(s.requests.length, 2);
  assert.equal(s.requests[1].data.title, '按 Ctrl+S');
});
