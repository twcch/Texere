'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { create } = require('../static/js/task-return.js');
const state = { tab: 'characters', operation: 'composer', composerKey: 'character:7', regen: { prompt: '保留未送出原稿\n第二段', mode: 'expand' } };
function setup(overrides = {}) {
  const saved = new Map(), calls = [];
  const storage = { setItem: (k, v) => saved.set(k, v), getItem: k => saved.get(k) || null, removeItem: k => saved.delete(k) };
  const options = { token: 'signed-resource-token', userId: 1, bookId: 2, chapterId: 3, now: () => 1000,
    storage, flush: async () => { calls.push('flush'); return true; }, persistDraft: () => { calls.push('draft'); return true; }, ...overrides };
  return { controller: create(options), options, saved, calls };
}
test('departure waits for autosave and durable instruction draft, restores task without running a paid request', async () => {
  const s = setup();
  assert.equal(await s.controller.prepare(state), true);
  assert.deepEqual(s.calls, ['flush', 'draft']);
  assert.deepEqual(s.controller.restore(), state);
  assert.equal(s.controller.restore(), null);
});
test('failed save, volatile drafts or disabled/quota-full storage block departure', async () => {
  for (const options of [{ flush: async () => false }, { persistDraft: () => false }, { storage: null },
    { storage: { setItem() { throw new Error('quota'); } } }]) {
    const s = setup(options);
    assert.equal(await s.controller.prepare(state), false);
    assert.equal(s.saved.size, 0);
  }
});
test('return state is isolated by member, book and stable chapter id', async () => {
  const s = setup(); await s.controller.prepare(state);
  for (const ids of [{ userId: 9 }, { bookId: 9 }, { chapterId: 9 }]) {
    assert.equal(create({ ...s.options, ...ids }).restore(), null);
  }
  assert.deepEqual(s.controller.restore(), state);
});
test('expired or malformed stored tasks and arbitrary selectors are not restored', async () => {
  const s = setup(); await s.controller.prepare(state);
  assert.equal(create({ ...s.options, now: () => 7201001 }).restore(), null);
  const key = [...s.saved.keys()][0];
  s.saved.set(key, JSON.stringify({ version: 1, savedAt: 1000, state: { ...state, tab: 'arbitrary' } }));
  assert.equal(s.controller.restore(), null);
  assert.equal(await s.controller.prepare({ ...state, composerKey: '"]script' }), true);
  assert.equal(s.controller.restore().composerKey, '');
});
test('double clicks while saving cannot navigate twice or replace the first task state', async () => {
  let resolve; const wait = new Promise(r => { resolve = r; });
  const s = setup({ flush: () => wait });
  const first = s.controller.prepare(state);
  assert.equal(await s.controller.prepare({ ...state, tab: 'write' }), false);
  resolve(true); assert.equal(await first, true);
  assert.deepEqual(s.controller.restore(), state);
});


test('edits and task switches during slow autosave are captured immediately before departure', async () => {
  let resolve; const wait = new Promise(r => { resolve = r; });
  const s = setup({ flush: () => wait });
  let current = state;
  const leaving = s.controller.prepare(() => current);
  current = { ...state, tab: 'write', operation: 'generation', composerKey: '',
    regen: { prompt: '等待儲存期間的新要求\n完整保留', mode: 'rewrite' } };
  resolve(true);
  assert.equal(await leaving, true);
  assert.deepEqual(s.controller.restore(), current);
});
