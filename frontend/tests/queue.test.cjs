'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const script = name => fs.readFileSync(path.join(__dirname, '../static/js', name), 'utf8');
const ticket = { token: 'queue-token', position: 2, ready: false };
const offer = () => Response.json({ ...ticket, ready: true, position: 1 });
const busy = () => Response.json({ error: { code: 'ai_busy', queue: ticket } }, { status: 429 });

// 運行真正的 queue.js 與共用 HTTP 客戶端，只有網路、DOM 和輪詢計時器用替身。
function browser({ poll = offer, forms = [], respond } = {}) {
  const cancel = new EventTarget();
  const page = new EventTarget();
  const status = {};
  const box = {
    hidden: true,
    dataset: { endpoint: '/api/ai/queue/', position: '第 {n} 位', expired: '逾時', cancelled: '已取消' },
    querySelector: key => key === 'button' ? cancel : status,
  };
  const document = {
    getElementById: id => id === 'generation-queue' && box,
    querySelectorAll: selector => selector === '[data-recap-queue]' ? forms : [],
    createElement: () => ({ setAttribute(name, value) { this[name] = value; } }),
  };
  const timers = new Map();
  const controls = [];
  const sends = [];
  let seq = 0;
  let started;
  const waiting = new Promise(resolve => { started = resolve; });
  const context = vm.createContext({
    document, AbortController, Response,
    addEventListener: page.addEventListener.bind(page),
    removeEventListener: page.removeEventListener.bind(page),
    setTimeout(fn, ms) {
      assert.ok(ms > 0);
      timers.set(++seq, fn);
      started();
      return seq;
    },
    clearTimeout: id => timers.delete(id),
    async fetch(url, init) {
      const data = JSON.parse(init.body);
      controls.push({ url, init, data });
      return data.action === 'poll' ? poll() : Response.json({ cancelled: true });
    },
  });
  context.window = context;
  vm.runInContext(script('http.js'), context);
  vm.runInContext(script('queue.js'), context);
  const request = context.Texere.http.createClient({
    csrf: () => 'csrf-value',
    fetch: async (url, init) => {
      sends.push({ url, body: init.body, headers: { ...init.headers }, signal: init.signal });
      if (respond) return respond(sends.length);
      return sends.length === 1 ? busy() : new Response('stream', { headers: { 'Content-Type': 'text/event-stream' } });
    },
  });
  function send(signal) {
    return request('POST', '/messages/', { text: '會員的正文' }, { signal, headers: { Accept: 'text/event-stream' } });
  }
  function tick() {
    assert.equal(timers.size, 1, '只輪詢一張等候票');
    const [id, fn] = timers.entries().next().value;
    timers.delete(id);
    return fn();
  }
  return { box, status, cancel, page, waiting, timers, controls, sends, send, tick };
}

test('only an offered ticket resubmits the original body once and preserves the response stream', async () => {
  let round = 0;
  const ui = browser({ poll: () => ++round === 1 ? Response.json({ ...ticket, position: 1 }) : offer() });
  const controller = new AbortController();
  const pending = ui.send(controller.signal);
  await ui.waiting;
  assert.equal(ui.box.hidden, false);
  assert.equal(ui.status.textContent, '第 2 位');
  await ui.tick();
  assert.equal(ui.status.textContent, '第 1 位');
  assert.equal(ui.sends.length, 1);
  await ui.tick();
  const response = await pending;
  assert.equal(response.headers.get('Content-Type'), 'text/event-stream');
  assert.equal(await response.text(), 'stream');
  assert.deepEqual(ui.sends.map(s => s.headers['X-Texere-Queue']), ['join', ticket.token]);
  for (const entry of ui.sends) {
    assert.equal(entry.url, '/messages/');
    assert.equal(entry.body, JSON.stringify({ text: '會員的正文' }));
    assert.equal(entry.headers.Accept, 'text/event-stream');
    assert.equal(entry.headers['X-CSRFToken'], 'csrf-value');
    assert.equal(entry.signal, controller.signal);
  }
  controller.abort();
  assert.equal(ui.box.hidden, true);
  assert.equal(ui.timers.size, 0);
  assert.equal(ui.controls.length, 2);
  for (const { url, init, data } of ui.controls) {
    assert.equal(url, '/api/ai/queue/');
    assert.equal(init.method, 'POST');
    assert.equal(init.headers['X-CSRFToken'], 'csrf-value');
    assert.deepEqual(data, { action: 'poll', token: ticket.token });
  }
});

for (const cause of ['click', 'pagehide', 'abort']) {
  test('cancelling via ' + cause + ' releases one ticket without sending the message again', async () => {
    const ui = browser();
    const controller = new AbortController();
    const pending = ui.send(controller.signal);
    await ui.waiting;
    if (cause === 'click') ui.cancel.dispatchEvent(new Event('click'));
    if (cause === 'pagehide') ui.page.dispatchEvent(new Event('pagehide'));
    if (cause === 'abort') controller.abort();
    const response = await pending;
    assert.equal(response.status, 409);
    assert.deepEqual((await response.json()).error, {
      code: 'ai_queue_cancelled', message: '已取消', billing_state: 'not_charged',
    });
    ui.page.dispatchEvent(new Event('pagehide'));
    assert.equal(ui.timers.size, 0);
    assert.equal(ui.box.hidden, true);
    assert.equal(ui.sends.length, 1);
    assert.equal(ui.controls.length, 1);
    assert.deepEqual(ui.controls[0].data, { action: 'cancel', token: ticket.token });
    assert.equal(ui.controls[0].init.keepalive, true);
    assert.equal(ui.controls[0].init.signal, undefined);
  });
}

test('cancelling while a poll is pending wins even when the offer arrives later', async () => {
  let finish;
  const ui = browser({ poll: () => new Promise(resolve => { finish = resolve; }) });
  const pending = ui.send();
  await ui.waiting;
  const poll = ui.tick();
  ui.cancel.dispatchEvent(new Event('click'));
  assert.equal(ui.controls[0].init.signal.aborted, true);
  finish(offer());
  await poll;
  assert.equal((await (await pending).json()).error.code, 'ai_queue_cancelled');
  assert.deepEqual(ui.controls.map(c => c.data.action), ['poll', 'cancel']);
  assert.equal(ui.sends.length, 1);
});

test('expired, unrelated, malformed and offline poll responses never trigger a retry', async () => {
  for (const poll of [
    () => new Response('', { status: 409 }),
    () => Response.json({ ...ticket, ready: true, token: 'other' }),
    () => Response.json({ ...ticket, ready: 'yes' }),
    () => Response.json({ ...ticket, ready: true, position: 0 }),
    () => Response.json(null),
    () => new Response('<html>login</html>'),
    () => Promise.reject(new Error('offline')),
  ]) {
    const ui = browser({ poll });
    const pending = ui.send();
    await ui.waiting;
    await ui.tick();
    const response = await pending;
    assert.equal(response.status, 409);
    assert.equal((await response.json()).error.code, 'ai_queue_expired');
    assert.equal(ui.sends.length, 1);
    assert.equal(ui.box.hidden, true);
    assert.equal(ui.timers.size, 0);
  }
});

test('a plain refusal or indeterminate transport error is not a ticket', async () => {
  for (const response of [
    new Response('gateway error', { status: 502 }),
    new Response('unavailable', { status: 429 }),
    Response.json(null, { status: 429 }),
    Response.json({ error: { code: 'ai_busy', queue: { ...ticket, token: '' } } }, { status: 429 }),
    Response.json({ error: { code: 'ai_busy', queue: { ...ticket, position: 0 } } }, { status: 429 }),
    Response.json({ error: { code: 'ai_busy', queue: { ...ticket, ready: 'no' } } }, { status: 429 }),
    Response.json({ error: { code: 'ai_busy' } }, { status: 429 }),
    Response.json({ error: { code: 'other', queue: ticket } }, { status: 429 }),
  ]) {
    const ui = browser({ respond: () => response });
    assert.equal(await ui.send(), response);
    assert.equal(response.bodyUsed, false);
    assert.equal(ui.controls.length, 0);
    assert.equal(ui.sends.length, 1);
  }
  const ui = browser({ respond: () => { throw new TypeError('offline'); } });
  await assert.rejects(ui.send(), /offline/);
  assert.equal(ui.sends.length, 1);
});

test('native recap form waits for its original ticket and submits exactly once', async () => {
  const button = { disabled: false };
  const fields = [];
  let submitted = 0;
  const form = {
    dataset: { queueToken: ticket.token, queuePosition: '2' },
    elements: { csrfmiddlewaretoken: { value: 'form-csrf' } },
    appendChild: field => fields.push(field),
    querySelector: () => button,
    requestSubmit() { submitted++; },
  };
  const ui = browser({ forms: [form] });
  await ui.waiting;
  assert.equal(button.disabled, true);
  assert.equal(fields[0].name, 'ai_queue');
  assert.equal(fields[0].value, 'join');
  assert.equal(submitted, 0);
  await ui.tick();
  assert.equal(ui.controls[0].init.headers['X-CSRFToken'], 'form-csrf');
  assert.equal(fields[0].value, ticket.token);
  assert.equal(button.disabled, false);
  assert.equal(submitted, 1);
});
