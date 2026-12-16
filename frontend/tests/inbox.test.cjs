'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/js/inbox.js'), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

test('inbox badge uses private same-origin GET, caps counts and hides zero', async () => {
  for (const [unread, label, hidden] of [[5,'5',false],[101,'99+',false],[0,'0',true]]) {
    let request;
    const badge = { dataset: { url: '/api/inbox/summary/' }, hidden: true };
    vm.runInNewContext(source, { document: { querySelector: () => badge }, fetch: (url, options) => {
      request = { url, options };
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ unread }) });
    } });
    await tick();
    assert.equal(request.options.credentials, 'same-origin');
    assert.equal(request.url, '/api/inbox/summary/');
    assert.equal(badge.textContent, label);
    assert.equal(badge.hidden, hidden);
  }
});

test('an unavailable or invalid summary leaves navigation usable and never claims zero', async () => {
  for (const result of [null, { unread: -1 }, { unread: '5' }]) {
    const badge = { dataset: { url: '/api/inbox/summary/' }, hidden: true };
    vm.runInNewContext(source, { document: { querySelector: () => badge }, fetch: () => result === null
      ? Promise.reject(new Error('offline')) : Promise.resolve({ ok: true, json: () => Promise.resolve(result) }) });
    await tick();
    assert.equal(badge.hidden, true);
    assert.equal(badge.textContent, undefined);
  }
});
