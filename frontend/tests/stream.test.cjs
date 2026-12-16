'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const stream = require('../static/js/stream.js');

function responseFor(chunks) {
  return new Response(new ReadableStream({
    start(controller) {
      chunks.forEach(chunk => controller.enqueue(chunk));
      controller.close();
    },
  }), { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } });
}

test('SSE preserves Chinese and emoji for every byte split, including CRLF boundaries', async () => {
  const encoded = new TextEncoder().encode(': heartbeat\r\nevent: message\r\ndata: {"delta":"章節 🌿"}\r\n\r\ndata: {"done":true}\r\n\r\n');
  for (let split = 1; split < encoded.length; split += 1) {
    const events = [];
    const response = responseFor([encoded.slice(0, split), encoded.slice(split)]);
    await stream.consumeJSON(response, event => events.push(event));
    assert.deepEqual(events, [{ delta: '章節 🌿' }, { done: true }], 'byte split ' + split);
    assert.equal(response.body.locked, false);
  }
});

test('SSE accepts LF, CR and multiline data; ignores metadata and unfinished frames', async () => {
  const events = [];
  const bytes = new TextEncoder().encode('id: 7\ndata: {"delta":\ndata: "first"}\n\nretry: 1000\rdata: {"done":true}\r\rdata: {"delta":"uncommitted"}\n');
  await stream.consumeJSON(responseFor(Array.from(bytes, byte => Uint8Array.of(byte))), event => events.push(event));
  assert.deepEqual(events, [{ delta: 'first' }, { done: true }]);
});

test('malformed JSON and invalid payload shapes cancel the stream and release the reader', async () => {
  for (const payload of ['{broken', 'null', '[]', '42']) {
    let cancelled = false;
    const response = new Response(new ReadableStream({
      start(controller) { controller.enqueue(new TextEncoder().encode('data: ' + payload + '\n\n')); },
      cancel() { cancelled = true; },
    }), { headers: { 'Content-Type': 'text/event-stream' } });
    await assert.rejects(stream.consumeJSON(response, () => assert.fail('invalid event dispatched')));
    assert.equal(cancelled, true);
    assert.equal(response.body.locked, false);
  }
});

test('abort and network errors propagate unchanged and release the reader', async () => {
  for (const failure of [new DOMException('Stopped', 'AbortError'), new TypeError('offline')]) {
    const response = new Response(new ReadableStream({
      pull(controller) { controller.error(failure); },
    }), { headers: { 'Content-Type': 'text/event-stream' } });
    await assert.rejects(stream.consumeJSON(response, () => {}), error => error === failure);
    assert.equal(response.body.locked, false);
  }
});

test('a failing UI handler cancels transport without hiding its error', async () => {
  const failure = new Error('UI failure');
  const response = responseFor([new TextEncoder().encode('data: {"done":true}\n\n')]);
  await assert.rejects(stream.consumeJSON(response, () => { throw failure; }), error => error === failure);
  assert.equal(response.body.locked, false);
});

test('HTML login redirects, non-success SSE and empty responses fail before reading', async () => {
  const responses = [
    new Response('<html>Sign in</html>', { headers: { 'Content-Type': 'text/html' } }),
    new Response('data: {}\n\n', { status: 503, headers: { 'Content-Type': 'text/event-stream' } }),
    new Response(null, { headers: { 'Content-Type': 'text/event-stream' } }),
  ];
  for (const response of responses) {
    assert.equal(stream.isEventStream(response), false);
    await assert.rejects(stream.consumeJSON(response, () => {}), /successful SSE response/);
  }
});
