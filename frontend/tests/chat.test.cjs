'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const http = require('../static/js/http.js');
const stream = require('../static/js/stream.js');

const settled = () => new Promise(setImmediate);
const json = data => new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } });
const conversation = { id: 7, title: '對話', model_id: 1, book_id: null };
const session = { models: [{ id: 1, name: 'Model', rate: 1 }], books: [], conversations: [], estimate_chars: 1000 };

function harness({ transport, mobile = false } = {}) {
  const nodes = new Map(), requests = [], handlers = new Map();
  let panel;
  const document = { activeElement: null };
  function element() {
    const events = new Map(), classes = new Set();
    return {
      hidden: false, value: '', dataset: {}, attributes: {}, children: [], isConnected: true,
      textContent: '', scrollHeight: 2000, clientHeight: 500, scrollTop: 1500,
      style: { setProperty(name, value) { this[name] = value; } },
      classList: {
        toggle(name, on) { on ? classes.add(name) : classes.delete(name); },
        contains: name => classes.has(name),
      },
      addEventListener(type, fn) { events.set(type, [...(events.get(type) || []), fn]); },
      dispatch(type, extra = {}) {
        const event = { target: this, preventDefault() { this.defaultPrevented = true; }, ...extra };
        (events.get(type) || []).forEach(fn => fn(event));
        return event;
      },
      setAttribute(name, value) { this.attributes[name] = value; },
      focus() { document.activeElement = this; },
      appendChild(child) { this.children.push(child); child.parent = this; },
      remove() { this.parent.children = this.parent.children.filter(child => child !== this); },
      contains(child) { return child === this || this.children.some(item => item.contains(child)); },
      querySelectorAll(selector) { return this.children.filter(child => selector === '.' + child.className); },
      querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
    };
  }
  function node(selector) {
    if (!nodes.has(selector)) {
      const value = element();
      nodes.set(selector, value);
      if (panel && selector.startsWith('[')) panel.appendChild(value);
    }
    return nodes.get(selector);
  }
  panel = node('panel');
  panel.hidden = true;
  panel.querySelector = node;
  const launcher = node('launcher');
  node('[data-chat-drawer]').hidden = true;
  document.body = element();
  document.createElement = element;
  document.querySelector = selector => ({
    '[data-chat-panel]': panel, '[data-chat-launcher]': launcher,
    '.dialog-backdrop:not([hidden])': document.modal || null,
  })[selector] || null;
  document.querySelectorAll = () => [];
  document.getElementById = () => ({ textContent: JSON.stringify({
    title: '對話', loading: '載入中', preparing: '準備中', errNetwork: '請重試',
    send: '送出', stop: '停止', thinking: '思考中', deleteConfirm: '刪除？',
  }) });
  document.addEventListener = (type, fn) => handlers.set(type, [...(handlers.get(type) || []), fn]);
  document.dispatch = (type, event) => (handlers.get(type) || []).forEach(fn => fn(event));
  node('[data-chat-form]').requestSubmit = () => node('[data-chat-form]').dispatch('submit');
  node('[data-chat-keyboard-hint]').dataset = { ready: '送出提示', streaming: '停止提示' };
  const window = {
    matchMedia: () => ({ matches: mobile }), confirm: () => true,
    visualViewport: { height: 420, offsetTop: 12, addEventListener() {} },
    Texere: { stream, http: { ...http, createClient: options => http.createClient({
      ...options,
      fetch(url, init) {
        requests.push({ url, init });
        if (transport) {
          const result = transport(url, init);
          if (result) return result;
        }
        if (url === '/api/chat/') return Promise.resolve(json(session));
        return Promise.resolve(json({ conversation, messages: [], balance: 10 }));
      },
    }) } },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/chat.js'), 'utf8'), {
    window, document, AbortController,
  });
  function open() { launcher.focus(); launcher.dispatch('click'); }
  function submit(text) { node('[data-chat-input]').value = text; node('[data-chat-form]').dispatch('submit'); }
  return { node, panel, launcher, document, requests, open, submit };
}

test('loading is visible, blocks submission and does not steal focus after the panel closes', async () => {
  let resolveSession;
  const page = harness({ transport: url => url === '/api/chat/' && new Promise(resolve => { resolveSession = resolve; }) });
  page.open();
  assert.equal(page.node('[data-chat-status]').textContent, '載入中');
  assert.equal(page.node('[data-chat-send]').disabled, true);
  page.submit('不可送出');
  assert.equal(page.requests.length, 1);
  page.node('[data-chat-close]').dispatch('click');
  resolveSession(json(session));
  await settled();
  assert.equal(page.panel.hidden, true);
  assert.equal(page.document.activeElement, page.launcher);
});

test('network failure while creating a conversation restores the draft and permits a retry', async () => {
  let fail = true;
  const page = harness({ transport: (url, init) => url.endsWith('/conversations/') && init.method === 'POST'
    && fail && Promise.reject(new TypeError('network failure')) });
  page.open();
  await settled();
  page.submit('不要弄丟這段話');
  await settled();
  assert.equal(page.node('[data-chat-input]').value, '不要弄丟這段話');
  assert.equal(page.node('[data-chat-note]').textContent, '請重試');
  assert.equal(page.node('[data-chat-send]').disabled, false);
  assert.equal(page.node('[data-chat-log]').children.length, 0);
  fail = false;
});

test('a second submit cannot create duplicate conversations while the first is being prepared', async () => {
  let rejectCreate;
  const page = harness({ transport: (url, init) => url.endsWith('/conversations/') && init.method === 'POST'
    && new Promise((resolve, reject) => { rejectCreate = reject; }) });
  page.open();
  await settled();
  page.submit('第一則');
  page.node('[data-chat-form]').dispatch('submit');
  assert.equal(page.requests.filter(request => request.url.endsWith('/conversations/')).length, 1);
  assert.equal(page.node('[data-chat-status]').textContent, '準備中');
  assert.equal(page.node('[data-chat-input]').disabled, true);
  rejectCreate(new TypeError('offline'));
  await settled();
  assert.equal(page.node('[data-chat-input]').value, '第一則');
  assert.equal(page.node('[data-chat-send]').disabled, false);
});

test('Escape respects the shared dialog and otherwise restores launcher focus', async () => {
  const page = harness();
  page.open();
  await settled();
  const event = { key: 'Escape', target: page.node('[data-chat-input]'), preventDefault() {} };
  page.document.modal = {};
  page.document.dispatch('keydown', event);
  assert.equal(page.panel.hidden, false);
  page.document.modal = null;
  page.document.dispatch('keydown', event);
  assert.equal(page.panel.hidden, true);
  assert.equal(page.document.activeElement, page.launcher);
});

test('mobile opening fits the visual viewport without opening the keyboard and Tab can leave safely', async () => {
  const page = harness({ mobile: true });
  page.open();
  await settled();
  assert.equal(page.panel.style['--chat-viewport-height'], '420px');
  assert.equal(page.panel.style['--chat-viewport-top'], '12px');
  assert.equal(page.document.activeElement, page.node('[data-chat-close]'));
  const outside = { focus() {} };
  page.document.activeElement = outside;
  page.document.dispatch('focusin', { target: outside });
  assert.equal(page.panel.hidden, true);
  assert.equal(page.document.activeElement, outside);
});

test('a failed initial load provides an explicit retry and restores usable controls', async () => {
  let fail = true;
  const page = harness({ transport: url => url === '/api/chat/' && fail
    && Promise.resolve(new Response('{}', { status: 503 })) });
  page.open();
  await settled();
  assert.equal(page.node('[data-chat-note]').textContent, '請重試');
  assert.equal(page.node('[data-chat-retry]').hidden, false);
  fail = false;
  page.node('[data-chat-retry]').dispatch('click');
  await settled();
  assert.equal(page.node('[data-chat-retry]').hidden, true);
  assert.equal(page.node('[data-chat-status]').hidden, true);
  assert.equal(page.node('[data-chat-input]').disabled, false);
  assert.equal(page.node('[data-chat-model]').disabled, false);
});

test('IME Enter does not send and ordinary Enter while streaming does not stop the model', async () => {
  let controller;
  const page = harness({ transport: url => url.endsWith('/messages/') && Promise.resolve(new Response(
    new ReadableStream({ start(value) { controller = value; } }),
    { headers: { 'Content-Type': 'text/event-stream' } },
  )) });
  page.open();
  await settled();
  const input = page.node('[data-chat-input]');
  input.value = '組字中';
  input.dispatch('keydown', { key: 'Enter', isComposing: true });
  input.dispatch('keydown', { key: 'Enter', keyCode: 229 });
  assert.equal(page.requests.length, 1);
  page.submit('請回答');
  await settled();
  assert.equal(page.node('[data-chat-send]').dataset.streaming, 'true');
  const event = input.dispatch('keydown', { key: 'Enter' });
  assert.equal(event.defaultPrevented, undefined);
  const request = page.requests.find(item => item.url.endsWith('/messages/'));
  assert.equal(request.init.signal.aborted, false);
  const dialogButton = {};
  page.document.modal = {};
  page.document.activeElement = dialogButton;
  controller.enqueue(new TextEncoder().encode('data: {"done":true,"message":{"content":"完成"}}\n\n'));
  controller.close();
  await settled();
  assert.equal(page.node('[data-chat-send]').dataset.streaming, 'false');
  assert.equal(page.document.activeElement, dialogButton);
});

test('streamed text does not pull readers away from older messages and offers a jump to the latest reply', async () => {
  let controller;
  const page = harness({ transport: url => url.endsWith('/messages/') && Promise.resolve(new Response(
    new ReadableStream({ start(value) { controller = value; } }),
    { headers: { 'Content-Type': 'text/event-stream' } },
  )) });
  page.open();
  await settled();
  page.submit('開始');
  await settled();
  const log = page.node('[data-chat-log]');
  log.scrollTop = 400;
  log.dispatch('scroll');
  controller.enqueue(new TextEncoder().encode('data: {"delta":"新內容"}\n\n'));
  await settled();
  assert.equal(log.scrollTop, 400);
  assert.equal(page.node('[data-chat-jump]').hidden, false);
  page.node('[data-chat-jump]').dispatch('click');
  assert.equal(log.scrollTop, log.scrollHeight);
  assert.equal(page.node('[data-chat-jump]').hidden, true);
  controller.enqueue(new TextEncoder().encode('data: {"done":true,"message":{"content":"新內容"}}\n\n'));
  controller.close();
  await settled();
});
