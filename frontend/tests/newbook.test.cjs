'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/js/newbook.js'), 'utf8');
const key = 'texere:newbook:v1:12';

function element(options = {}) {
  const events = new Map();
  return {
    value: '', textContent: '', hidden: false, dataset: {}, ...options,
    addEventListener(type, handler) { events.set(type, handler); },
    removeEventListener(type, handler) { if (events.get(type) === handler) events.delete(type); },
    fire(type, event = {}) { return events.get(type)?.(event); },
    focus() { this.focused = true; },
    setCustomValidity(message) { this.validity = message; },
    reportValidity() { this.reported = true; },
  };
}

function draft(options = {}) {
  return {version: 1, token: 'saved-token', title: '霧海燈塔', blurb: '燈塔裡留下的訊息。', genre: '2', ...options};
}

function fixture({stored = new Map(), blocked = false, writeBlocked = false, title = '', blurb = '',
  serverReturned = false, postedToken = '', created = null, account = '12'} = {}) {
  const state = new Map(stored), writes = [];
  const window = element({crypto: {randomUUID: () => 'new-token'}});
  const storage = {
    getItem(key) { if (blocked) throw new Error('storage disabled'); return state.get(key) ?? null; },
    setItem(key, value) {
      if (blocked || writeBlocked) throw new Error('storage disabled');
      state.set(key, value); writes.push([key, value]);
    },
    removeItem(key) { if (blocked || writeBlocked) throw new Error('storage disabled'); state.delete(key); },
  };
  window.sessionStorage = storage;
  const fields = {
    '[name="title"]': element({value: title, maxLength: 100}),
    '[name="blurb"]': element({value: blurb, maxLength: 1000}),
    '[name="newbook_draft_token"]': element({value: postedToken}),
    '[data-newbook-draft-notice]': element({hidden: true}),
    '[data-newbook-draft-status]': element({hidden: true}),
    '[type="submit"]': element({textContent: '建立作品', disabled: false}),
    '[data-newbook-blurb-count]': element({dataset: {countTemplate: '{n} 字'}}),
    '[data-newbook-restore]': element(),
    '[data-newbook-discard]': element(),
  };
  const genres = ['1', '2'].map((value, i) => element({
    value, checked: i === 0, parentElement: {textContent: i === 0 ? '奇幻' : '推理'},
  }));
  const previews = {
    '[data-newbook-preview-title]': element({dataset: {emptyText: '你的故事書名'}}),
    '[data-newbook-preview-genre]': element(),
    '[data-newbook-preview-blurb]': element({hidden: true}),
  };
  const form = element({dataset: {
    accountId: account, serverReturned: String(serverReturned), savedText: 'saved', unavailableText: 'unavailable',
    restoredText: 'restored', creatingText: 'creating', titleRequiredText: 'required',
  }});
  form.querySelector = selector => fields[selector];
  form.querySelectorAll = () => genres;
  form.reset = () => {
    fields['[name="title"]'].value = title;
    fields['[name="blurb"]'].value = blurb;
    genres.forEach((genre, i) => { genre.checked = i === 0; });
    fields['[name="newbook_draft_token"]'].value = postedToken;
  };
  const document = {querySelector(selector) {
    if (selector === '[data-newbook-created]') return created && element({dataset: created});
    if (selector === '[data-newbook-form]') return created ? null : form;
    return previews[selector];
  }};
  vm.runInNewContext(source, {document, window});
  return {
    state, writes, form, window, genres, fields, previews,
    title: fields['[name="title"]'], blurb: fields['[name="blurb"]'], token: fields['[name="newbook_draft_token"]'],
    notice: fields['[data-newbook-draft-notice]'], status: fields['[data-newbook-draft-status]'],
    submit: fields['[type="submit"]'],
    edit(title, blurb) { this.title.value = title; this.blurb.value = blurb; form.fire('input'); },
    restore() { fields['[data-newbook-restore]'].fire('click'); },
    discard() { fields['[data-newbook-discard]'].fire('click'); },
  };
}

test('editing preserves exact text, selection and draft token without writing an empty form', () => {
  const page = fixture();
  assert.equal(page.state.size, 0);
  page.genres[0].checked = false; page.genres[1].checked = true;
  page.edit('  故事 <script>  ', '🙂\n 第一段');
  assert.deepEqual(JSON.parse(page.state.get(key)), {
    version: 1, token: 'new-token', title: '  故事 <script>  ', blurb: '🙂\n 第一段', genre: '2',
  });
  assert.equal(page.previews['[data-newbook-preview-title]'].textContent, '故事 <script>');
  assert.equal(page.previews['[data-newbook-preview-blurb]'].textContent, '🙂\n 第一段');
  assert.equal(page.previews['[data-newbook-preview-genre]'].textContent, '推理');
  assert.equal(page.fields['[data-newbook-blurb-count]'].textContent, '7 字 / 1000');
});

test('refresh offers saved draft without overwriting form until the author restores it', () => {
  const page = fixture({stored: new Map([[key, JSON.stringify(draft())]])});
  assert.equal(page.notice.hidden, false);
  assert.equal(page.title.value, '');
  assert.equal(page.writes.length, 0);
  page.restore();
  assert.equal(page.title.value, '霧海燈塔');
  assert.equal(page.blurb.value, '燈塔裡留下的訊息。');
  assert.equal(page.genres[1].checked, true);
  assert.equal(page.token.value, 'saved-token');
  assert.equal(page.notice.hidden, true);
  assert.equal(page.status.textContent, 'restored');
  assert.equal(page.title.focused, true);
});

test('restoring cannot reselect a genre no longer offered by the server', () => {
  const page = fixture({stored: new Map([[key, JSON.stringify(draft({genre: 'restricted'}))]])});
  page.restore();
  assert.equal(page.genres[0].checked, true);
  assert.equal(JSON.parse(page.state.get(key)).genre, '1');
});

test('choosing a genre while recovery is pending preserves draft text and recovery controls', () => {
  const original = JSON.stringify(draft({genre: '1'}));
  const page = fixture({stored: new Map([[key, original]])});
  page.genres[0].checked = false; page.genres[1].checked = true;
  page.form.fire('input', {target: page.genres[1]});
  page.form.fire('change', {target: page.genres[1]});
  assert.equal(page.state.get(key), original);
  assert.equal(page.notice.hidden, false);
  assert.equal(page.writes.length, 0);
  page.restore();
  assert.equal(page.title.value, '霧海燈塔');
  assert.equal(page.blurb.value, '燈塔裡留下的訊息。');
  assert.equal(page.genres[0].checked, true);
});

test('server validation keeps returned fields and posted token ahead of an older draft', () => {
  const page = fixture({serverReturned: true, blurb: '伺服器保留的新構想', postedToken: 'posted-token',
    stored: new Map([[key, JSON.stringify(draft())]])});
  assert.equal(page.notice.hidden, true);
  assert.equal(page.title.value, '');
  assert.equal(page.blurb.value, '伺服器保留的新構想');
  assert.equal(JSON.parse(page.state.get(key)).token, 'posted-token');
});

test('discarding a draft does not remove drafts belonging to another account', () => {
  const otherKey = 'texere:newbook:v1:99';
  const page = fixture({stored: new Map([[key, JSON.stringify(draft())], [otherKey, JSON.stringify(draft())]])});
  page.discard();
  assert.equal(page.state.has(key), false);
  assert.equal(page.state.has(otherKey), true);
  assert.equal(page.notice.hidden, true);
});

test('blocked storage leaves usable fields and guards unsaved navigation', () => {
  for (const options of [{blocked: true}, {writeBlocked: true}]) {
    const page = fixture(options);
    page.edit('尚未暫存', '保留畫面');
    assert.equal(page.status.textContent, 'unavailable');
    let prevented = false;
    const event = {preventDefault() { prevented = true; }};
    page.window.fire('beforeunload', event);
    assert.equal(prevented, true);
    assert.equal(event.returnValue, '');
    page.form.fire('submit', {preventDefault() { throw new Error('valid native POST should proceed'); }});
    assert.equal(page.title.value, '尚未暫存');
  }
});

test('native submission keeps draft until success and blocks duplicate submit events', () => {
  const page = fixture();
  page.edit('故事', '構想');
  let prevented = 0;
  page.form.fire('submit', {preventDefault() { prevented++; }});
  assert.equal(prevented, 0);
  assert.equal(page.state.has(key), true);
  assert.equal(page.submit.disabled, true);
  assert.equal(page.submit.textContent, 'creating');
  page.form.fire('submit', {preventDefault() { prevented++; }});
  assert.equal(prevented, 1);
});

test('whitespace title is rejected locally without losing its draft', () => {
  const page = fixture();
  page.edit('   ', '構想');
  let prevented = false;
  page.form.fire('submit', {preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.equal(page.title.validity, 'required');
  assert.equal(page.title.reported, true);
  assert.equal(page.submit.disabled, false);
  assert.equal(page.state.has(key), true);
  page.edit('可以建立的書名', '構想');
  assert.equal(page.title.validity, '');
});

test('success clears only the matching account and submitted draft token', () => {
  const stored = new Map([[key, JSON.stringify(draft())]]);
  for (const created of [
    {newbookCreated: '99', draftToken: 'saved-token'},
    {newbookCreated: '12', draftToken: 'older-token'},
  ]) assert.equal(fixture({stored, created}).state.has(key), true);
  const completed = fixture({stored, created: {newbookCreated: '12', draftToken: 'saved-token'}});
  assert.equal(completed.state.has(key), false);
  assert.equal(completed.state.get(key + ':completed'), 'saved-token');
});

test('history restoration resets an already created form but preserves failed submissions', () => {
  const success = fixture(); success.edit('已建立', '構想');
  success.form.fire('submit', {preventDefault() {}});
  success.state.delete(key); success.state.set(key + ':completed', 'new-token');
  success.window.fire('pageshow', {persisted: true});
  assert.equal(success.title.value, '');
  assert.equal(success.blurb.value, '');
  assert.equal(success.submit.disabled, false);
  assert.equal(success.submit.textContent, '建立作品');
  assert.equal(success.state.has(key + ':completed'), false);
  const failed = fixture(); failed.edit('未建立', '仍保留');
  failed.form.fire('submit', {preventDefault() {}});
  failed.window.fire('pageshow', {persisted: true});
  assert.equal(failed.title.value, '未建立');
  assert.equal(failed.blurb.value, '仍保留');
  assert.equal(failed.state.has(key), true);
  assert.equal(failed.submit.disabled, false);
});

test('malformed storage is ignored and replacing content with empty fields removes stale draft', () => {
  for (const value of ['{bad json', 'null', JSON.stringify({version: 1, token: 'x'})]) {
    const page = fixture({stored: new Map([[key, value]])});
    assert.equal(page.notice.hidden, true);
    page.edit('新構想', '內容');
    page.edit('', '');
    assert.equal(page.state.has(key), false);
    assert.equal(page.status.hidden, true);
  }
});

test('returning after fixing a server validation error clears the original server-returned draft', () => {
  const page = fixture({serverReturned: true, blurb: '驗證失敗時伺服器保留的原簡介', postedToken: 'retry-token'});
  page.edit('補完書名成功建立', '驗證失敗時伺服器保留的原簡介');
  page.form.fire('submit', {preventDefault() {}});
  page.state.delete(key); page.state.set(key + ':completed', 'retry-token');
  page.window.fire('pageshow', {persisted: true});
  assert.equal(page.title.value, '');
  assert.equal(page.blurb.value, '');
  assert.equal(page.previews['[data-newbook-preview-blurb]'].hidden, true);
  assert.equal(page.status.hidden, true);
  assert.equal(page.submit.disabled, false);
});
