'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createDraftStore, createGuard } = require('../static/js/studio-tools.js');
const { create } = require('../static/js/studio-fields.js');
const { inOrder, createCoordinator } = require('../static/js/autosave.js');

function memory() {
  const items = new Map();
  return {
    get length() { return items.size; },
    key: i => Array.from(items.keys())[i],
    getItem: key => items.get(key) ?? null,
    setItem: (key, value) => items.set(key, value),
    removeItem: key => items.delete(key),
  };
}
const cfg = {
  userId: 11, bookId: 12, chapterId: 13,
  fieldVersions: {
    chapter: { title: 'ch-title', prompt: 'ch-prompt', prompt_details: 'ch-details' },
    book: { title: 'book-title', global_prompt: 'book-prompt' },
    character: { 5: { profile: 'character-5', ai_notes: 'notes', chapter_ids: 'ch-ids' } },
    prop: { 5: { profile: 'prop-5' } },
  },
};
function session(storage, id, options = {}) {
  const current = { ...cfg, ...options.cfg, fields: true };
  const store = createDraftStore(storage, current, id, options.now);
  const editor = create({ cancel() {}, ...options, cfg: current, store });
  function bind(scope, pk, key, initial, extra = {}) {
    const url = '/' + scope + '/' + pk;
    const slot = {
      value: initial, url, saves: 0,
      read: () => slot.value,
      apply: (value, save) => {
        slot.value = value;
        if (save) { slot.saves++; slot.changed(); }
      },
      edit: value => { slot.value = value; slot.changed(); },
      ...extra,
    };
    slot.changed = editor.register(scope, pk, url, key, slot);
    return slot;
  }
  return { editor, store, bind };
}
function conflict(field, current, version = 'other') {
  return {
    code: 'field_conflict', message: '已變動',
    current_values: { [field]: current }, current_versions: { [field]: version },
  };
}

test('each queued PATCH reads its own last confirmed token, including consecutive edits during a slow save', async () => {
  const storage = memory();
  const { editor, bind } = session(storage, 'a');
  const other = session(storage, 'b');
  const prompt = bind('chapter', 13, 'prompt', '原始');
  bind('chapter', 13, 'title', '章名');
  const requests = [];
  const submit = inOrder((method, url, data) => editor.write(url, data, async payload => {
    requests.push(payload);
    if (requests.length === 2) assert.equal(other.store.list()[0].text, JSON.stringify('第二次'));
    return Response.json({ field_versions: { prompt: String(requests.length), title: 'unseen-title' } });
  }));
  prompt.edit('第一次');
  const first = submit('PATCH', prompt.url, { prompt: prompt.value });
  prompt.edit('第二次');
  const second = submit('PATCH', prompt.url, { prompt: prompt.value });
  await Promise.all([first, second]);
  assert.deepEqual(requests.map(record => record.expected_versions), [{ prompt: 'ch-prompt' }, { prompt: '1' }]);
  assert.deepEqual(editor.expected(prompt.url, ['title', 'prompt']), { expected_versions: { title: 'ch-title', prompt: '2' } });
  assert.deepEqual(other.store.list(), []);
});

test('field conflicts stop network retries, allow other fields, and use the last typed text only with explicit consent', async () => {
  const storage = memory();
  const { editor, bind } = session(storage, 'a');
  const name = bind('chapter', 13, 'title', '初稿');
  const other = bind('chapter', 13, 'prompt', '');
  let sent = 0;
  const submit = async payload => {
    sent++;
    if (payload.prompt) return Response.json({ field_versions: { prompt: 'confirmed' } });
    if (payload.expected_versions.title === 'other') return Response.json({ field_versions: { title: 'combined' } });
    return Response.json({ error: conflict('title', '新標題') }, { status: 409 });
  };
  name.edit('本機標題');
  const patch = () => editor.write(name.url, { title: name.value, edit_session: 'local' }, submit);
  assert.equal((await patch()).status, 409);
  const original = editor.candidates()[0];
  assert.equal(original.current, '新標題');
  name.edit('本機改寫');
  assert.equal((await patch()).status, 409);
  assert.equal(sent, 1);
  assert.equal(editor.resolve(original, true), false);
  assert.equal((await editor.write(other.url, { prompt: '提示' }, submit)).ok, true);
  assert.equal(editor.blocked(), true);
  assert.equal(editor.resolve(editor.candidates()[0], true), true);
  assert.equal(name.value, '本機改寫');
  assert.equal(name.saves, 1);
  assert.equal((await patch()).ok, true);
  assert.equal(sent, 3);
  assert.equal(editor.blocked(), false);
  assert.deepEqual(session(storage, 'b').store.list(), []);
});

test('choosing the server version cancels an unsent timer and forgets failed writes even on reconnect', async () => {
  const storage = memory();
  let calls = 0;
  const saves = createCoordinator((method, url, payload) => editor.write(url, payload, async () => {
    calls++;
    return Response.json({ error: conflict('profile', '雲端') }, { status: 409 });
  }));
  const { editor, bind } = session(storage, 'a', {
    cancel(slot) { saves.cancel('profile'); saves.forget(slot.url, slot.field); },
  });
  const ch = bind('character', 5, 'profile', '原稿');
  ch.edit('本機');
  const patch = () => saves.request('PATCH', ch.url, { profile: ch.value });
  await patch();
  assert.equal(await saves.flush(), false);
  saves.debounce('profile', patch);
  editor.resolve(editor.candidates()[0], false);
  assert.equal(await saves.flush(), true);
  assert.equal(calls, 1);
  assert.equal(ch.saves, 0);
  assert.equal(ch.value, '雲端');
  assert.deepEqual(session(storage, 'b').store.list(), []);
  assert.deepEqual(editor.expected(ch.url, ['profile']), { expected_versions: { profile: 'other' } });
});

test('draft recovery identifies book, member, chapter, object kind and field; tracks composite edits and expires', () => {
  let at = 20;
  const storage = memory();
  const tab = (id, cfg) => session(storage, id, { cfg, now: () => at });
  const a = tab('a'), b = tab('b');
  const profile = a.bind('character', 5, 'profile', '');
  const ids = a.bind('character', 5, 'chapter_ids', [], { valid: Array.isArray });
  const ch = a.bind('chapter', 13, 'prompt', '');
  const title = a.bind('book', 12, 'title', '原書名');
  profile.edit('人物'); ids.edit([12, 13]); ch.edit('章節'); title.edit('新書名');
  assert.deepEqual(a.editor.candidates(), []);
  for (const cfg of [{ userId: 1 }, { bookId: 1 }]) {
    const another = tab('c', cfg);
    another.bind('character', 5, 'profile', '');
    assert.deepEqual(another.editor.candidates(), []);
  }
  b.bind('prop', 5, 'profile', '');
  b.bind('chapter', 14, 'prompt', '');
  assert.deepEqual(b.editor.candidates(), []);
  const recovered = b.bind('character', 5, 'chapter_ids', [], { valid: Array.isArray });
  const candidate = b.editor.candidates()[0];
  assert.deepEqual(recovered.value, []);
  assert.deepEqual(candidate.local, [12, 13]);
  assert.equal(b.editor.resolve(candidate, true), true);
  assert.deepEqual(recovered.value, [12, 13]);
  assert.equal(recovered.saves, 1);
  b.bind('book', 12, 'title', '原書名');
  const old = b.editor.candidates()[0];
  title.edit('繼續修改');
  assert.equal(b.editor.resolve(old, true), false);
  assert.equal(b.editor.candidates()[0].local, '繼續修改');
  const fresh = b.editor.candidates()[0];
  at += 86400000;
  assert.equal(b.editor.resolve(fresh, true), false);
  assert.equal(storage.length, 0);
});

test('failed network responses, redirects and missing version acknowledgements leave local drafts recoverable', async () => {
  const storage = memory();
  const a = session(storage, 'a'), b = session(storage, 'b');
  const slot = a.bind('chapter', 13, 'prompt_details', [], { valid: Array.isArray });
  b.bind('chapter', 13, 'prompt_details', [], { valid: Array.isArray });
  slot.edit([{ label: '場景', value: '小鎮' }]);
  for (const send of [async () => { throw Error('offline'); }, async () => new Response('login'), async () => Response.json({})]) {
    await assert.rejects(a.editor.write(slot.url, { prompt_details: slot.value }, send));
    assert.deepEqual(b.editor.candidates()[0].local, slot.value);
  }
  b.editor.resolve(b.editor.candidates()[0], false);
  assert.deepEqual(b.editor.candidates(), []);
});

test('turning off recovery removes only this user’s settings and body drafts across books, including other tabs', () => {
  const storage = memory();
  const a = session(storage, 'a'), b = session(storage, 'b', { cfg: { bookId: 15 } });
  const other = session(storage, 'c', { cfg: { userId: 22 } });
  const body = createDraftStore(storage, cfg, 'body');
  const slot = a.bind('book', 12, 'title', '舊');
  slot.edit('新');
  b.bind('book', 15, 'title', '舊').edit('新');
  other.bind('book', 12, 'title', '另一本').edit('保留');
  body.put('正文');
  body.enable(false);
  slot.edit('不可暫存');
  assert.equal(a.store.enabled(), false);
  assert.equal(storage.length, 2); // this user's preference and the other user's draft
  assert.deepEqual(session(storage, 'viewer', { cfg: { userId: 22 } }).store.list().map(item => JSON.parse(item.text)), ['保留']);
});

test('unavailable storage and an external AI update still enforce optimistic concurrency', async () => {
  let unavailable = 0;
  const faulty = { getItem() { throw Error('blocked'); } };
  const { editor, bind } = session(faulty, 'a', { unavailable() { unavailable++; } });
  const field = bind('character', 5, 'ai_notes', '原稿');
  field.edit('新稿');
  assert.ok(unavailable);
  editor.reset(field.url, 'ai_notes', '原稿＋模型');
  assert.deepEqual(editor.expected(field.url, ['ai_notes']), { expected_fields: { ai_notes: '原稿＋模型' } });
  editor.conflict(field.url, conflict('ai_notes', '作者改過的版本'));
  assert.equal(editor.blocked(), true);
  editor.unregister(field.url);
  assert.equal(editor.blocked(), false);
});

test('generation preflight content conflict blocks queued body edits without sending a request', async () => {
  const guard = createGuard('舊', 'token', { conflict() {} });
  assert.deepEqual(guard.expected(), { expected_content_version: 'token' });
  guard.conflict({ code: 'content_conflict', current_version: 'server', current_content: '新' });
  assert.equal(guard.blocked(), true);
  assert.equal((await guard.write({ content: '本機' }, () => assert.fail('should not send'))).status, 409);
  guard.reset('新', 'server');
  assert.equal(guard.blocked(), false);
  assert.deepEqual(guard.expected(), { expected_content_version: 'server' });
});

test('an accepted draft stays consumed after more edits; unseen drafts remain independent until privacy is disabled', async () => {
  const storage = memory();
  const a = session(storage, 'source'), b = session(storage, 'edit'), c = session(storage, 'other');
  a.bind('chapter', 13, 'prompt', '').edit('待復原');
  c.bind('chapter', 13, 'prompt', '').edit('另一個分頁');
  const slot = b.bind('chapter', 13, 'prompt', '');
  const choice = b.editor.candidates().find(item => item.local === '待復原');
  b.editor.resolve(choice, true);
  const save = () => b.editor.write(slot.url, { prompt: slot.value }, async () => Response.json({ field_versions: { prompt: 'ok' } }));
  await save();
  slot.edit('新內容');
  await save();
  assert.deepEqual(b.editor.candidates().map(item => item.local), ['另一個分頁']);
  const other = b.editor.candidates()[0];
  const body = createDraftStore(storage, cfg, 'body');
  body.enable(false);
  assert.equal(b.editor.resolve(other, true), false);
  body.enable(true);
  assert.deepEqual(b.editor.candidates(), []);
});

test('a full local store never loses a draft during handoff to a new tab before server confirmation', async () => {
  const storage = memory();
  const a = session(storage, 'source'), b = session(storage, 'edit');
  a.bind('chapter', 13, 'prompt', '').edit('空間不足時也要保留');
  const slot = b.bind('chapter', 13, 'prompt', '');
  storage.setItem = () => { throw Error('quota exceeded'); };
  b.editor.resolve(b.editor.candidates()[0], true);
  assert.equal(storage.length, 1);
  await b.editor.write(slot.url, { prompt: slot.value }, async () => Response.json({ field_versions: { prompt: 'ok' } }));
  assert.equal(storage.length, 0);
});

test('queued old edits drain under the conflict before the author can accept the new version', async () => {
  const { editor, bind } = session(memory(), 'a');
  const field = bind('chapter', 13, 'prompt', '原稿');
  bind('chapter', 13, 'title', '章名');
  const sent = [];
  let proceed;
  const waiting = new Promise(resolve => { proceed = resolve; });
  const write = inOrder((method, url, payload) => editor.write(url, payload, async data => {
    sent.push(data);
    if (data.title) {
      await waiting;
      return Response.json({ field_versions: { title: 'new-title' } });
    }
    return Response.json({ error: conflict('prompt', '其他分頁') }, { status: 409 });
  }));
  field.edit('先寫');
  const first = write('PATCH', field.url, { prompt: '先寫' });
  write('PATCH', field.url, { title: '等待中' });
  field.edit('後寫');
  const last = write('PATCH', field.url, { prompt: '後寫' });
  await first;
  const accept = write.settled(field.url).then(() => editor.resolve(editor.candidates()[0], false));
  await write.settled('/another');
  assert.equal(editor.blocked(), true);
  proceed();
  assert.equal((await last).status, 409);
  await accept;
  assert.equal(field.value, '其他分頁');
  assert.equal(sent.length, 2);
});
