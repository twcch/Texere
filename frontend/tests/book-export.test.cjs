'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { mount } = require('../static/js/book-export.js');
const tick = () => new Promise(setImmediate);

function node(props = {}) {
  const listeners = {};
  return Object.assign({
    hidden: false, disabled: false, textContent: '', dataset: {},
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    fire(type, event = {}) {
      let prevented = false;
      for (const fn of listeners[type] || []) fn({ preventDefault() { prevented = true; }, stopPropagation() {}, ...event });
      return prevented;
    },
  }, props);
}

function setup({ prepare, response } = {}) {
  const requests = [], downloads = [];
  const win = { URL: { createObjectURL: () => 'blob:manuscript', revokeObjectURL() {} } };
  const doc = node({
    activeElement: null, defaultView: win,
    createElement: () => ({ click() { downloads.push(this.download); }, remove() {} }),
  });
  const button = node({ textContent: '下載' });
  const error = node({ hidden: true });
  const format = node({ value: 'md' });
  const trigger = node({ focus() { doc.activeElement = trigger; } });
  const form = node({
    ownerDocument: doc,
    dataset: { busyText: '準備中', errorText: '匯出失敗' },
    getAttribute: () => '/books/7/export/',
    appendChild() {},
    querySelector: selector => ({
      '[data-export-submit]': button, '[data-export-error]': error, 'select[name="format"]': format,
    })[selector],
  });
  const disclosure = node({
    open: true,
    contains: target => [trigger, form, button, format, error].includes(target),
    querySelector: () => trigger,
  });
  form.closest = () => disclosure;
  doc.activeElement = button;
  mount(form, {
    prepare,
    request: async (method, url) => {
      requests.push(method + ' ' + url);
      return response || new Response('稿件', {
        headers: { 'Content-Disposition': "attachment; filename*=UTF-8''%E5%AE%B6%E6%97%8F.md" },
      });
    },
  });
  return { form, button, error, format, disclosure, requests, downloads };
}

test('export downloads the selected format with the server filename and closes the panel', async () => {
  const s = setup();
  assert.equal(s.form.fire('submit'), true, '表單不可導向下載網址，避免離頁提醒與 JSON 錯誤頁');
  assert.equal(s.button.disabled, true);
  assert.equal(s.button.textContent, '準備中');
  await tick(); await tick();
  assert.deepEqual(s.requests, ['GET /books/7/export/?format=md']);
  assert.deepEqual(s.downloads, ['家族.md']);
  assert.equal(s.disclosure.open, false);
  assert.equal(s.error.hidden, true);
  assert.equal(s.button.disabled, false);
  assert.equal(s.format.disabled, false);
  assert.equal(s.button.textContent, '下載');
});

test('a prepare message stops the download and stays in the open panel', async () => {
  for (const prepare of [() => '有章節正在生成', async () => '尚未儲存']) {
    const s = setup({ prepare });
    s.form.fire('submit');
    await tick(); await tick();
    assert.deepEqual(s.requests, []);
    assert.equal(s.error.hidden, false);
    assert.match(s.error.textContent, /正在生成|尚未儲存/);
    assert.equal(s.disclosure.open, true);
    assert.equal(s.button.disabled, false);
    assert.equal(s.button.textContent, '下載');
  }
});

test('a synchronous prepare message shows at once without entering the busy state', () => {
  const s = setup({ prepare: () => '有章節正在生成' });
  s.form.fire('submit');
  assert.equal(s.error.textContent, '有章節正在生成');
  assert.equal(s.button.disabled, false);
  assert.deepEqual(s.requests, []);
});

test('server errors show their message, and a second submit while busy is ignored', async () => {
  const s = setup({
    response: new Response(JSON.stringify({ error: { message: '有章節正在生成，請稍後再匯出' } }), { status: 409 }),
  });
  s.form.fire('submit');
  s.form.fire('submit');
  await tick(); await tick();
  assert.equal(s.requests.length, 1);
  assert.equal(s.error.textContent, '有章節正在生成，請稍後再匯出');
  assert.equal(s.error.hidden, false);
  assert.equal(s.downloads.length, 0);
});

test('a response that is not an attachment falls back to the generic error', async () => {
  const s = setup({ response: new Response('<html>', { headers: { 'Content-Type': 'text/html' } }) });
  s.form.fire('submit');
  await tick(); await tick();
  assert.equal(s.error.textContent, '匯出失敗');
  assert.equal(s.downloads.length, 0);
});
