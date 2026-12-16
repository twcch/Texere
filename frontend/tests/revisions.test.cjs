'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createHistory } = require('../static/js/revisions.js');
const tick = () => new Promise(setImmediate);
function deferred() { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; }
function setup(overrides = {}) {
  const calls = [], errors = [], previews = [];
  const controller = createHistory({
    texts: { failed: '讀取失敗', saveFailed: '尚未儲存', busy: '生成中' },
    flush: async () => true, isBusy: () => false,
    list: async () => ({ revisions: [{ id: 3 }] }),
    get: async id => ({ revision: { id, content: '純文字 <script>' }, current_version: 'preview-token' }),
    restore: async (id, payload) => calls.push({ id, payload }),
    onError: message => errors.push(message), onSelect: value => previews.push(value),
    onLoading: () => {}, onList: () => {}, onRestoring: () => {}, onRestored: () => {},
    ...overrides,
  });
  return { controller, calls, errors, previews };
}
test('restore requires a loaded preview and explicit confirmation and sends its CAS token', async () => {
  const history = setup();
  await history.controller.open();
  assert.equal(await history.controller.restore(true), false);
  await history.controller.select(3);
  assert.equal(await history.controller.restore(false), false);
  assert.equal(await history.controller.restore(true), true);
  assert.deepEqual(history.calls, [{ id: 3, payload: { expected_version: 'preview-token' } }]);
});
test('restore waits for pending edits before submitting and deduplicates double clicks', async () => {
  const wait = deferred(); let flushCount = 0;
  const history = setup({ flush: () => ++flushCount === 1 ? Promise.resolve(true) : wait.promise });
  await history.controller.open(); await history.controller.select(3);
  const first = history.controller.restore(true);
  assert.equal(await history.controller.restore(true), false);
  assert.equal(history.controller.close(), false);
  await tick(); assert.equal(history.calls.length, 0);
  wait.resolve(true);
  assert.equal(await first, true); assert.equal(history.calls.length, 1);
});
test('failed save or active generation blocks restore before any POST', async () => {
  for (const kind of ['save', 'generation']) {
    let blocked = false;
    const history = setup({ flush: async () => !(blocked && kind === 'save'), isBusy: () => blocked && kind === 'generation' });
    await history.controller.open(); await history.controller.select(3); blocked = true;
    assert.equal(await history.controller.restore(true), false);
    assert.equal(history.calls.length, 0);
    assert.deepEqual(history.errors, [kind === 'save' ? '尚未儲存' : '生成中']);
  }
});
test('stale conflict clears confirmation state and never automatically retries restore', async () => {
  let attempts = 0;
  const history = setup({ restore: async () => { attempts++; throw new Error('另一分頁已更新'); } });
  await history.controller.open(); await history.controller.select(3);
  assert.equal(await history.controller.restore(true), false);
  assert.equal(await history.controller.restore(true), false);
  assert.equal(attempts, 1);
  assert.equal(history.previews.at(-1), null);
});
test('late preview responses cannot replace a newer selection or reopen a closed dialog', async () => {
  const old = deferred();
  const history = setup({ get: id => id === 1 ? old.promise : Promise.resolve({ revision: { id }, current_version: 'new' }) });
  await history.controller.open();
  const first = history.controller.select(1);
  await history.controller.select(2);
  old.resolve({ revision: { id: 1 }, current_version: 'old' });
  assert.equal(await first, false);
  assert.equal(history.previews.at(-1).id, 2);
  assert.equal(history.controller.close(), true);
  assert.equal(await history.controller.select(1), false);
});
