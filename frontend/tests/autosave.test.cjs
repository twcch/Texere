'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { createCoordinator, inOrder } = require('../static/js/autosave.js');

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function clockOptions() {
  const timers = new Map();
  let next = 0;
  return {
    setTimeout(callback) { const id = ++next; timers.set(id, callback); return id; },
    clearTimeout(id) { timers.delete(id); },
    run() { Array.from(timers.values()).forEach(callback => callback()); },
  };
}

test('debounce retains the latest edit per field and cancellation discards deleted work', async () => {
  const calls = [];
  const clock = clockOptions();
  const saves = createCoordinator(async (...args) => { calls.push(args); return { ok: true }; }, clock);
  saves.debounce('title', () => saves.request('PATCH', '/book/', { title: 'old' }));
  saves.debounce('title', () => saves.request('PATCH', '/book/', { title: 'new' }));
  saves.debounce('deleted', () => assert.fail('cancelled callback'));
  saves.cancel('deleted');
  clock.run();
  assert.equal(await saves.flush(), true);
  assert.deepEqual(calls, [['PATCH', '/book/', { title: 'new' }]]);
});

test('writes to one address go out in order even after a failure, while other addresses do not wait', async () => {
  const slow = deferred(), sent = [];
  const write = inOrder((method, url, data) => {
    sent.push([url, data]);
    return data === 1 ? slow.promise : Promise.resolve('ok ' + data);
  });
  const first = write('PATCH', '/a/', 1), second = write('PATCH', '/a/', 2), other = write('PATCH', '/b/', 3);
  assert.equal(await other, 'ok 3');
  assert.deepEqual(sent, [['/a/', 1], ['/b/', 3]], 'the later value waits for the earlier write to the same address');
  slow.reject(new Error('offline'));
  await assert.rejects(first, /offline/);
  assert.equal(await second, 'ok 2');
  assert.deepEqual(sent.at(-1), ['/a/', 2]);
});

test('flush waits for prior requests before submitting the latest edit and external queued writes', async () => {
  const old = deferred();
  const queued = deferred();
  const calls = [];
  let extra = [queued.promise];
  queued.promise.then(() => { extra = []; });
  const saves = createCoordinator((method, url, data) => {
    calls.push(data.title);
    return data.title === 'old' ? old.promise : Promise.resolve({ ok: true });
  }, { ...clockOptions(), pending: () => extra });
  saves.request('PATCH', '/book/', { title: 'old' });
  saves.debounce('title', () => saves.request('PATCH', '/book/', { title: 'new' }));
  let complete = false;
  const flush = saves.flush().then(result => { complete = true; return result; });
  old.resolve({ ok: true });
  await new Promise(setImmediate);
  assert.deepEqual(calls, ['old']);
  assert.equal(complete, false);
  queued.resolve({ ok: true });
  assert.equal(await flush, true);
  assert.deepEqual(calls, ['old', 'new']);
});

test('a slow superseded failure must not retry an older value over a successful edit', async () => {
  const old = deferred();
  const calls = [];
  const saves = createCoordinator((method, url, data) => {
    calls.push(data.title);
    return data.title === 'old' ? old.promise : Promise.resolve({ ok: true });
  });
  saves.request('PATCH', '/book/', { title: 'old' });
  await saves.request('PATCH', '/book/', { title: 'new' });
  old.resolve({ ok: false });
  assert.equal(await saves.flush(), true);
  assert.deepEqual(calls, ['old', 'new']);
});

test('failed fields retry once per flush, block copying until saved, and retain values', async () => {
  const calls = [];
  let online = false;
  const saves = createCoordinator(async (...args) => { calls.push(args); return { ok: online }; });
  await saves.request('PATCH', '/book/', { title: 'latest' });
  assert.equal(await saves.flush(), false);
  assert.equal(calls.length, 2);
  online = true;
  assert.equal(await saves.flush(), true);
  assert.equal(calls.length, 3);
  assert.deepEqual(calls[2], ['PATCH', '/book/', { title: 'latest' }]);
});

test('network failures retry while successful deletes clear obsolete retries', async () => {
  const calls = [];
  const saves = createCoordinator((method, url, data) => {
    calls.push(method);
    return method === 'PATCH' ? Promise.reject(new TypeError('offline')) : Promise.resolve({ ok: true });
  });
  await assert.rejects(saves.request('PATCH', '/character/1/', { name: 'draft' }));
  await saves.request('DELETE', '/character/1/');
  assert.equal(await saves.flush(), true);
  assert.deepEqual(calls, ['PATCH', 'DELETE']);
});

test('reads and explicitly excluded operations never prevent flushing', async () => {
  const saves = createCoordinator(() => new Promise(() => {}), {
    exclude: (method, url) => url === '/duplicate/',
  });
  saves.request('GET', '/book/');
  saves.request('POST', '/duplicate/');
  assert.equal(await saves.flush(), true);
});

test('state notifications report queued edits, pending writes, failures and successful retry', async () => {
  const states = [];
  const clock = clockOptions();
  let online = false;
  const saves = createCoordinator(async () => ({ ok: online }), {
    ...clock, onStateChange: state => states.push(state),
  });
  saves.debounce('chapter', () => saves.request('PATCH', '/chapter/', { content: '保留的內容' }));
  assert.deepEqual(states.at(-1), { queued: 1, pending: 0, failed: 0 });
  clock.run();
  assert.deepEqual(states.at(-1), { queued: 0, pending: 1, failed: 0 });
  await new Promise(setImmediate);
  assert.deepEqual(states.at(-1), { queued: 0, pending: 0, failed: 1 });
  online = true;
  assert.equal(await saves.flush(), true);
  assert.deepEqual(states.at(-1), { queued: 0, pending: 0, failed: 0 });
});

test('state notifications ignore reads and superseded failures while reflecting outstanding writes', async () => {
  const states = [];
  const old = deferred();
  const saves = createCoordinator((method, url, value) => method === 'GET' || value.old
    ? old.promise : Promise.resolve({ ok: true }), { onStateChange: state => states.push(state) });
  saves.request('GET', '/book/');
  assert.equal(states.length, 0);
  saves.request('PATCH', '/book/', { old: true });
  await saves.request('PATCH', '/book/', { old: false });
  assert.deepEqual(states.at(-1), { queued: 0, pending: 1, failed: 0 });
  old.resolve({ ok: false });
  await new Promise(setImmediate);
  assert.deepEqual(states.at(-1), { queued: 0, pending: 0, failed: 0 });
});

test('a successful retry notifies the caller with its response and flush waits for the view to synchronize', async () => {
  const sync = deferred(), seen = [];
  let online = false;
  const saves = createCoordinator(async () => ({ ok: online, result: 'saved state' }), {
    onRetrySuccess(method, url, data, response) { seen.push({ method, url, data, response }); return sync.promise; },
  });
  await saves.request('PATCH', '/chapter/', { content: '保留的內容' });
  assert.equal(seen.length, 0);
  online = true;
  let finished = false;
  const flushing = saves.flush().then(value => { finished = true; return value; });
  await new Promise(setImmediate);
  assert.deepEqual(seen, [{ method: 'PATCH', url: '/chapter/', data: { content: '保留的內容' }, response: { ok: true, result: 'saved state' } }]);
  assert.equal(finished, false);
  sync.resolve();
  assert.equal(await flushing, true);
});

test('edits queued while flush waits for an in-flight save are submitted before navigation can continue', async () => {
  const first = deferred(), second = deferred(), calls = [];
  const saves = createCoordinator((method, url, data) => {
    calls.push(data.title);
    if (data.title === 'first') return first.promise;
    if (data.title === 'second') return second.promise;
    return Promise.resolve({ ok: true });
  }, clockOptions());
  saves.debounce('title', () => saves.request('PATCH', '/book/', { title: 'first' }));
  const flushing = saves.flush();
  await new Promise(setImmediate);
  saves.debounce('title', () => saves.request('PATCH', '/book/', { title: 'second' }));
  first.resolve({ ok: true });
  await new Promise(setImmediate);
  assert.deepEqual(calls, ['first', 'second']);
  saves.debounce('title', () => saves.request('PATCH', '/book/', { title: 'latest' }));
  second.resolve({ ok: true });
  assert.equal(await flushing, true);
  assert.deepEqual(calls, ['first', 'second', 'latest']);
});

test('concurrent flushes share one retry and a later flush can retry a remaining failure', async () => {
  const retry = deferred(), calls = [];
  let online = false;
  const saves = createCoordinator((method, url, data) => {
    calls.push(data.title);
    if (calls.length === 1) return Promise.resolve({ ok: false });
    return online ? Promise.resolve({ ok: true }) : retry.promise;
  });
  await saves.request('PATCH', '/book/', { title: 'latest' });
  const first = saves.flush(), second = saves.flush();
  await new Promise(setImmediate);
  retry.resolve({ ok: false });
  assert.deepEqual(await Promise.all([first, second]), [false, false]);
  assert.equal(calls.length, 2, 'only one retry is sent while both callers wait');
  online = true;
  assert.equal(await saves.flush(), true);
  assert.equal(calls.length, 3, 'a completed failed flush does not prevent a new attempt');
});

test('successful deletion prevents a late write failure from retrying the removed resource', async () => {
  for (const networkFailure of [false, true]) {
    const write = deferred(), calls = [], states = [];
    const saves = createCoordinator((method, url) => {
      calls.push([method, url]);
      return method === 'PATCH' ? write.promise : Promise.resolve({ ok: true });
    }, { onStateChange: state => states.push(state) });
    const pending = saves.request('PATCH', '/character/1/', { name: 'draft' });
    await saves.request('DELETE', '/character/1/');
    if (networkFailure) {
      write.reject(new TypeError('offline'));
      await assert.rejects(pending);
    } else {
      write.resolve({ ok: false });
      await pending;
    }
    assert.equal(await saves.flush(), true);
    assert.deepEqual(calls, [['PATCH', '/character/1/'], ['DELETE', '/character/1/']]);
    assert.deepEqual(states.at(-1), { queued: 0, pending: 0, failed: 0 });
  }
});

test('a rejected flush can be retried after the failing queued callback is removed', async () => {
  const saves = createCoordinator(async () => ({ ok: true }), clockOptions());
  const failure = new Error('invalid queued edit');
  saves.debounce('broken', () => { throw failure; });
  await assert.rejects(saves.flush(), error => error === failure);
  saves.debounce('title', () => saves.request('PATCH', '/book/', { title: 'fixed' }));
  assert.equal(await saves.flush(), true);
});

test('non-retryable order writes remain pending until settled and never replay a rolled-back order', async () => {
  let settle, calls = 0;
  const states = [];
  const coordinator = createCoordinator(() => {
    calls++;
    return new Promise(resolve => { settle = resolve; });
  }, { retryable: () => false, onStateChange: value => states.push(value) });
  coordinator.request('PUT', '/order/', { ids: [2, 1] });
  let finished = false;
  const flushed = coordinator.flush().then(ok => { finished = ok; });
  await Promise.resolve();
  assert.equal(finished, false);
  assert.equal(states.at(-1).pending, 1);
  settle({ ok: false });
  await flushed;
  assert.equal(finished, true);
  assert.equal(calls, 1);
  assert.equal(states.at(-1).failed, 0);
});
