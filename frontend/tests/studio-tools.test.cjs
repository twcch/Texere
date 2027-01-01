'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createDraftStore, createGuard, movedOrder, shortcut } = require('../static/js/studio-tools.js');
const { compareParagraphs } = require('../static/js/revisions.js');
const { inOrder } = require('../static/js/autosave.js');

function memory() {
  const state = new Map();
  return {
    get length() { return state.size; },
    key: n => Array.from(state.keys())[n],
    getItem: key => state.get(key) ?? null,
    setItem: (key, value) => state.set(key, value),
    removeItem: key => state.delete(key),
  };
}
const cfg = { userId: 1, bookId: 2, chapterId: 3 };
test('recovery is chapter, book, member and tab scoped and expires in 24 hours', () => {
  let time = 10;
  const storage = memory();
  const store = (session, extra) => createDraftStore(storage, { ...cfg, ...extra }, session, () => time);
  const a = store('a'), b = store('b');
  a.put('尚未儲存的稿'); time += 10;
  assert.deepEqual(a.list(), []);
  for (const extra of [{ userId: 9 }, { bookId: 9 }, { chapterId: 9 }]) {
    assert.deepEqual(store('other', extra).list(), []);
  }
  const viewed = b.list()[0];
  assert.equal(viewed.text, '尚未儲存的稿');
  a.put('作者又改過了');
  b.discard(viewed);
  assert.equal(b.list()[0].text, '作者又改過了');
  b.put('另一份');
  b.saved();
  assert.equal(b.list().length, 1);
  time += 86400000;
  assert.deepEqual(b.list(), []);
  assert.equal(storage.length, 0);
});
test('temporary recovery can be disabled without removing another member’s data', () => {
  const storage = memory(), author = createDraftStore(storage, cfg, 'a');
  const other = createDraftStore(storage, { ...cfg, userId: 42 }, 'b');
  author.put('移除'); other.put('保留'); author.enable(false); author.put('不要保存');
  assert.equal(author.enabled(), false);
  assert.deepEqual(createDraftStore(storage, cfg, 'c').list(), []);
  assert.equal(createDraftStore(storage, { ...cfg, userId: 42 }, 'd').list()[0].text, '保留');
});
test('queued saves attach the token returned by the previous request at send time', async () => {
  const sent = [], saved = [];
  const guard = createGuard('初稿', 'a', { saved: text => saved.push(text) });
  const submit = inOrder((method, url, data) => guard.write(data, async payload => {
    sent.push(payload);
    return new Response('{}', { headers: { 'X-Content-Version': sent.length === 1 ? 'b' : 'c' } });
  }));
  await Promise.all([submit('PATCH', '/chapter', { content: 'b' }), submit('PATCH', '/chapter', { content: 'c' })]);
  assert.deepEqual(sent.map(item => item.expected_content_version), ['a', 'b']);
  assert.deepEqual(saved, ['b', 'c']);
  guard.reset('生成完成');
  await submit('PATCH', '/chapter', { content: '手改' });
  assert.equal(sent[2].expected_content, '生成完成');
});
test('a conflict blocks autosave retries until the author explicitly resolves it', async () => {
  let requests = 0;
  const guard = createGuard('舊', 'old', { saved() {}, conflict: error => assert.equal(error.current_content, '新') });
  const submit = async payload => {
    requests++;
    if (payload.expected_content_version !== 'new') return new Response(JSON.stringify({
      error: { code: 'content_conflict', current_content: '新', current_version: 'new' },
    }), { status: 409 });
    return new Response('{}', { headers: { 'X-Content-Version': 'merged' } });
  };
  const payload = { content: '合併後' };
  assert.equal((await guard.write(payload, submit)).status, 409);
  assert.equal((await guard.write(payload, submit)).status, 409);
  assert.equal(requests, 1);
  guard.reset('新', 'new');
  assert.equal((await guard.write(payload, submit)).ok, true);
  assert.equal(guard.current(), '合併後');
});
test('network loss and a redirect to login do not clear author drafts', async () => {
  let saved = false;
  const guard = createGuard('舊', 'old', { saved: () => { saved = true; } });
  for (const submit of [async () => new Response('login'), async () => { throw Error('offline'); }]) {
    await assert.rejects(guard.write({ content: '新' }, submit));
    assert.equal(saved, false);
    assert.equal(guard.current(), '舊');
  }
});
test('move a non-contiguous selection before an anchor or to the end in manuscript order', () => {
  const source = [1, 2, 3, 4, 5], selected = new Set([4, 2]);
  assert.deepEqual(movedOrder(source, selected, 1), [2, 4, 1, 3, 5]);
  assert.deepEqual(movedOrder(source, selected, 0), [1, 3, 5, 2, 4]);
  assert.deepEqual(source, [1, 2, 3, 4, 5]);
});
test('shortcut handling respects IME, modifiers, repeats, Escape and default prevention', () => {
  const event = { code: 'KeyK', shiftKey: true, altKey: true };
  assert.equal(shortcut({code:'KeyK', metaKey:true}), 'search');
  assert.equal(shortcut({code:'KeyK', ctrlKey:true}), 'search');
  assert.equal(shortcut(event), 'search');
  assert.equal(shortcut({ ...event, code: 'KeyF' }), 'focus');
  assert.equal(shortcut({ ...event, code: 'ArrowLeft' }), 'prev');
  assert.equal(shortcut({ ...event, code: 'ArrowRight' }), 'next');
  for (const flag of ['ctrlKey', 'metaKey', 'repeat', 'defaultPrevented', 'isComposing']) {
    assert.equal(shortcut({ ...event, [flag]: true }), '');
  }
  assert.equal(shortcut({ key: 'Escape' }, true), 'exit');
  assert.equal(shortcut({ key: 'Escape' }, false), '');
});
test('revision diff reconstructs both versions, including blanks, repeated text and huge rewrites', () => {
  for (const [old, latest] of [
    ['相同', '相同'], ['原文\n\n原文\n末', '原文\n新增\n\n末'], ['\n', ''], ['', '文字'],
    ['<img onerror=alert(1)>', '內容'], ['a\n'.repeat(10000), 'b\n'.repeat(10000)],
  ]) {
    const diff = compareParagraphs(old, latest);
    assert.equal(diff.filter(part => part.kind !== 'added').map(part => part.text).join('\n'), old);
    assert.equal(diff.filter(part => part.kind !== 'removed').map(part => part.text).join('\n'), latest);
  }
});
