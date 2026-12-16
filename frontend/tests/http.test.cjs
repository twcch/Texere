'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('../static/js/http.js');

test('HTTP client snapshots JSON, reads the current CSRF token and preserves cancellation', async () => {
  const calls = [];
  let token = 'initial';
  const client = http.createClient({
    csrf: () => token,
    fetch: async (url, init) => { calls.push({ url, init }); return new Response('{}'); },
  });
  const controller = new AbortController();
  const init = { signal: controller.signal, headers: { Accept: 'text/event-stream' } };
  const data = { text: '章節' };
  await client('POST', '/messages/', data, init);
  data.text = 'changed';
  token = 'renewed';
  await client('GET', '/models/');

  assert.equal(calls[0].init.body, '{"text":"章節"}');
  assert.equal(calls[0].init.signal, controller.signal);
  assert.equal(calls[0].init.headers['X-CSRFToken'], 'initial');
  assert.equal(calls[0].init.headers.Accept, 'text/event-stream');
  assert.equal(calls[1].init.headers['X-CSRFToken'], 'renewed');
  assert.equal(calls[1].init.body, undefined);
  assert.equal(calls[1].init.headers['Content-Type'], undefined);
  assert.deepEqual(init.headers, { Accept: 'text/event-stream' });
});

test('HTTP error responses retain status and a usable error message', async () => {
  const result = await http.readJSON(new Response('{"error":{"message":"餘額不足"}}', { status: 402 }));
  assert.equal(result.ok, false);
  assert.equal(result.status, 402);
  assert.equal(http.errorOf(result, 'fallback'), '餘額不足');
});

test('HTML failures, empty bodies and JSON null use the caller error fallback', async () => {
  for (const body of ['<html>Forbidden</html>', '', 'null']) {
    const result = await http.readJSON(new Response(body, { status: 403 }));
    assert.deepEqual(result, { ok: false, status: 403, data: {} });
    assert.equal(http.errorOf(result, '連線失敗'), '連線失敗');
  }
});

test('network failures remain rejected for the page recovery handler', async () => {
  const failure = new TypeError('offline');
  const client = http.createClient({ fetch: () => Promise.reject(failure) });
  await assert.rejects(client('GET', '/books/'), error => error === failure);
});

test('configured blank error messages are preserved and malformed messages use the caller fallback', () => {
  assert.equal(http.errorOf({ data: { error: { message: '' } } }, '備用訊息'), '');
  for (const message of [null, undefined, 0, false, {}]) {
    assert.equal(http.errorOf({ data: { error: { message } } }, '備用訊息'), '備用訊息');
  }
});
