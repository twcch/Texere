'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {pull} = require('../static/js/studio-sync.js');
const {keyboardHeight} = require('../static/js/studio-tools.js');
const {difference} = require('../static/js/revisions.js');

const remote = {
  id: 33, title: '新章名', content: '新稿', status: 'done', content_version: 'v3', title_version: 't2',
};
const original = {content: 'v2', title: 't1'};
function setup(overrides) {
  const writes = [];
  const options = {
    id: 33, snapshot: () => ({...original}), flush: async () => true,
    fetch: async snapshot => {
      assert.deepEqual(snapshot, original);
      return remote;
    },
    apply: data => writes.push(data), ...overrides,
  };
  return {options, writes};
}

test('automatic sync checks a clean draft without triggering a write or flush', async () => {
  const {options, writes} = setup({flush: assert.fail});
  assert.equal(await pull(options, false), 'updated');
  assert.deepEqual(writes, [remote]);
});

test('manual sync waits for the save and never replaces an unresolved conflict', async () => {
  const {options, writes} = setup({flush: async () => false, fetch: assert.fail});
  assert.equal(await pull(options, true), 'pending');
  assert.deepEqual(writes, []);
});

test('sync never flushes or polls during generation or when an automatic check sees a dirty draft', async () => {
  const {options} = setup({busy: () => true, flush: assert.fail, fetch: assert.fail});
  assert.equal(await pull(options, true), 'busy');
  assert.equal(await pull({...options, busy: () => false, snapshot: () => null}, false), 'pending');
});

test('skip a busy, unchanged, expired login, wrong chapter or incomplete response', async () => {
  for (const [response, result] of [
    [{busy: true}, 'busy'], [{unchanged: true}, 'current'], [{}, 'failed'],
    [{...remote, id: 41}, 'failed'], [{...remote, title_version: ''}, 'failed'],
    [{...remote, status: 'generating'}, 'failed'],
  ]) {
    const {options, writes} = setup({fetch: async () => response});
    assert.equal(await pull(options, true), result);
    assert.deepEqual(writes, []);
  }
});

test('stale responses cannot override typing, IME composition, or a newly acknowledged title or body', async () => {
  for (const after of [null, {...original, content: 'v4'}, {...original, title: 't4'}]) {
    let snapshot = original;
    const {options, writes} = setup({snapshot: () => snapshot, fetch: async () => {
      snapshot = after;
      return remote;
    }});
    assert.equal(await pull(options, false), 'pending');
    assert.deepEqual(writes, []);
  }
});

test('soft keyboard adapts to portrait and landscape, ignoring zoom and changes to the address bar', () => {
  assert.equal(keyboardHeight(null, 800), 0);
  assert.equal(keyboardHeight({height: 400, scale: 2}, 800), 0);
  assert.equal(keyboardHeight({height: 740, scale: 1}, 800), 0);
  assert.equal(keyboardHeight({height: 437.7, scale: 1}, 820), 438);
  assert.equal(keyboardHeight({height: 176, scale: 1}, 390), 176);
});

test('changed text isolates the exact changed span including whole graphemes and bounds long rewrites', () => {
  assert.deepEqual(difference('今天起風了。', '今天下雨了。'), {prefix: '今天', removed: '起風', added: '下雨', suffix: '了。'});
  assert.deepEqual(difference('看🐈‍⬛！', '看🐈！'), {prefix: '看', removed: '🐈‍⬛', added: '🐈', suffix: '！'});
  assert.deepEqual(difference('老街', '老街上'), {prefix: '老街', removed: '', added: '上', suffix: ''});
  assert.equal(difference('甲'.repeat(10000), '乙'), null);
});
