'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const ideas = require('../static/js/idea-panel.js');
const tick = () => new Promise(resolve => setImmediate(resolve));
const key = (target = 'chapter:11', user = '7', book = '4') =>
  `texere.aiFillIdeas.v1.${encodeURIComponent(user)}.${encodeURIComponent(book)}.${encodeURIComponent(target)}`;

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const suggestion = (title = '意外相逢', prompt = '以一場意外相逢推動本章轉折。') => ({ title, prompt, reason: '呼應本章設定' });
const ready = (cards = Array.from({ length: 5 }, (_, i) => suggestion('方向 ' + (i + 1)))) =>
  ({ ok: true, ideas: cards, contextVersion: 'context-v1', cost: 9, cached: false, billingState: 'charged' });

function harness({ state = new Map(), user = '7', book = '4', blocked = false, mobile = false,
  request = async () => ready(), texts = {}, insertText = () => ({ ok: true }), newRequestKey,
} = {}) {
  function element(tag = 'div') {
    const handlers = new Map(), attributes = new Map();
    return { tag, ownerDocument: doc, parent: null, hidden: false, disabled: false, open: true,
      className: '', textContent: '', dataset: {}, children: [], type: '',
      setAttribute(name, value) { attributes.set(name, String(value)); },
      getAttribute(name) { return attributes.get(name) ?? null; },
      addEventListener(type, fn) { handlers.set(type, [...(handlers.get(type) || []), fn]); },
      fire(type, values = {}) { for (const fn of handlers.get(type) || []) fn({ type, target: this, ...values }); },
      append(...children) { children.forEach(node => this.appendChild(node)); },
      appendChild(node) { node.parent = this; this.children.push(node); },
      replaceChildren(...children) { this.children = []; this.append(...children); },
    };
  }
  const win = { matchMedia: () => ({ matches: mobile }), sessionStorage: {
    getItem(name) { if (blocked) throw Error('denied'); return state.get(name) ?? null; },
    setItem(name, value) { if (blocked) throw Error('denied'); state.set(name, value); },
  } };
  const doc = { defaultView: win, createElement: element,
    createTextNode(text) { const node = element('#text'); node.textContent = text; return node; } };
  const panel = element('details'), status = element('span'), list = element('ol'), refresh = element('button');
  const error = element('p'), cost = element('p');
  panel.querySelector = selector => ({ '#ai-fill-ideas-state': status, '#ai-fill-ideas-list': list,
    '#ai-fill-ideas-refresh': refresh, '#ai-fill-ideas-error': error, '#ai-fill-ideas-cost': cost })[selector];
  let prompt = '作者現有提示', serial = 0;
  const calls = [], insertions = [];
  const controller = ideas.create({ panel, userId: user, bookId: book, texts, estimateCost: () => 15,
    getPrompt: () => prompt,
    insertText(text) { insertions.push(text); return insertText(text); },
    request(payload) { calls.push(payload); return request(payload); },
    newRequestKey: newRequestKey || (() => `request-${++serial}`),
  });
  const descriptor = { key: 'chapter:11', scope: 'chapter', resourceId: 11, snapshotKey: 'story-1:model-A', context: '第 1 章' };
  return { panel, status, list, refresh, error, cost, calls, insertions, state, controller, descriptor,
    open(target = descriptor) { return controller.open(target); },
    start(target = descriptor) { controller.open(target); refresh.fire('click'); },
    setPrompt(value) { prompt = value; },
    insertButton(index = 0) { return list.children[index].children.at(-1); },
  };
}

test('opening, closing, reopening and reloading the editor never starts a paid request', async () => {
  let keys = 0;
  const page = harness({ newRequestKey: () => { keys++; return 'receipt'; } });
  page.open(); await tick();
  assert.equal(page.calls.length, 0); assert.equal(keys, 0); assert.equal(page.state.size, 0);
  assert.match(page.status.textContent, /也可以直接寫要求/);
  assert.match(page.refresh.textContent, /取得 5 個構想.*15 credits/);
  assert.equal(page.panel.getAttribute('aria-busy'), 'false');
  page.controller.close(); page.open(); await tick();
  const reloaded = harness({ state: page.state }); reloaded.open(); await tick();
  assert.equal(page.calls.length, 0); assert.equal(reloaded.calls.length, 0); assert.equal(keys, 0);
});

test('explicit first request uses the current draft and a receipt without locking the editor', async () => {
  const pending = deferred(), page = harness({ request: () => pending.promise }); page.open();
  page.setPrompt('點擊取得時的最新要求'); page.refresh.fire('click');
  assert.match(page.status.textContent, /正在/); assert.equal(page.refresh.disabled, true);
  assert.equal(page.panel.getAttribute('aria-busy'), 'true'); assert.match(page.cost.textContent, /15/);
  page.setPrompt('等待時繼續輸入的新稿'); await tick();
  assert.equal(page.calls.length, 1); assert.equal(page.calls[0].requestKey, 'request-1');
  assert.equal(page.calls[0].attemptKey, 'request-1');
  assert.equal(page.calls[0].prompt, '點擊取得時的最新要求'); assert.equal(page.calls[0].descriptor.resourceId, 11);
  pending.resolve(ready()); await tick();
  assert.equal(page.list.children.length, 5); assert.equal(page.status.textContent, '5 個構想');
  assert.equal(page.refresh.disabled, false); assert.equal(page.cost.textContent, '本次 9 credits');
  assert.equal(page.insertions.length, 0);
});

test('closing and reopening a loaded target after draft edits reuses cards without another request', async () => {
  const page = harness(); page.start(); await tick(); page.controller.close(); page.setPrompt('已經改過提示'); page.open(); await tick();
  assert.equal(page.calls.length, 1); assert.equal(page.list.children.length, 5);
  assert.match(page.cost.textContent, /不會再次扣費/);
});

test('sessionStorage cache survives reload, remains target-specific, and isolates accounts and books', async () => {
  const first = harness(); first.start(); await tick();
  const next = harness({ state: first.state }); next.open(); await tick();
  assert.equal(next.calls.length, 0); assert.equal(next.list.children.length, 5);
  for (const identity of [{ user: '8' }, { book: '5' }]) {
    const different = harness({ state: first.state, ...identity }); different.open(); await tick(); assert.equal(different.calls.length, 0);
  }
  next.open({ ...next.descriptor, key: 'character:11', scope: 'character' }); await tick();
  assert.equal(next.calls.length, 0); assert.equal(next.list.children.length, 0);
  next.refresh.fire('click'); await tick();
  assert.equal(next.calls.length, 1); assert.ok(first.state.has(key())); assert.ok(first.state.has(key('character:11')));
});

test('a long settings snapshot is stored as a short fingerprint that still detects changes', async () => {
  const settings = JSON.stringify({ chapter: '正文'.repeat(60000) }), page = harness();
  const target = { ...page.descriptor, snapshotKey: settings };
  page.start(target); await tick();
  assert.equal(page.list.children.length, 5);
  const saved = page.state.get(key());
  assert.ok(saved.length < 4000, `分頁暫存只有約 500 萬字，每個目標不能存整份設定（${saved.length} 字）`);
  const same = harness({ state: page.state }); same.open(target); await tick();
  assert.equal(same.insertButton().disabled, false, 'the same settings keep the ideas usable after a reload');
  const changed = harness({ state: page.state }); changed.open({ ...target, snapshotKey: settings + '。' }); await tick();
  assert.equal(changed.insertButton().disabled, true);
  // 改版前存下的完整快照也要能比對，升級後才不會讓已付費的構想失效。
  const legacy = JSON.parse(saved);
  Object.assign(legacy, { snapshotKey: settings, ideasSnapshot: settings });
  legacy.descriptor.snapshotKey = settings;
  const upgraded = harness({ state: new Map([[key(), JSON.stringify(legacy)]]) }); upgraded.open(target); await tick();
  assert.equal(upgraded.insertButton().disabled, false);
});

test('changed story/model snapshot displays stale cards with disabled insertion and requires explicit fresh paid batch', async () => {
  const page = harness(); page.start(); await tick();
  const updated = { ...page.descriptor, snapshotKey: 'story-2:model-B' };
  page.open(updated); await tick();
  assert.equal(page.calls.length, 1); assert.match(page.status.textContent, /設定已更新/);
  assert.equal(page.panel.dataset.state, 'stale'); assert.equal(page.insertButton().disabled, true);
  page.insertButton().fire('click'); assert.equal(page.insertions.length, 0);
  page.setPrompt('新設定下的提示'); page.refresh.fire('click'); await tick();
  assert.equal(page.calls.length, 2); assert.equal(page.calls[1].requestKey, 'request-2');
  assert.equal(page.calls[1].prompt, '新設定下的提示'); assert.equal(page.calls[1].descriptor.snapshotKey, 'story-2:model-B');
  assert.equal(page.insertButton().disabled, false); assert.equal(page.status.textContent, '5 個構想');
});

test('refresh uses a new request key/current prompt and double clicks cannot duplicate requests', async () => {
  const pending = deferred(); let count = 0;
  const page = harness({ request: () => ++count === 1 ? ready() : pending.promise }); page.start(); await tick();
  page.setPrompt('第二批依這個提示'); page.refresh.fire('click'); page.refresh.fire('click'); await tick();
  assert.equal(page.calls.length, 2); assert.equal(page.calls[1].requestKey, 'request-2');
  assert.equal(page.calls[1].attemptKey, 'request-2'); assert.notEqual(page.calls[1].attemptKey, page.calls[0].attemptKey);
  assert.equal(page.calls[1].prompt, '第二批依這個提示');
  pending.resolve(ready([suggestion('第二批', '不同走向')])); await tick();
  assert.equal(page.list.children[0].children[0].textContent, '第二批');
});

test('network retry keeps the original prompt, descriptor and key rather than charging a new batch', async () => {
  let attempts = 0;
  const page = harness({ request: async () => { if (++attempts === 1) throw Error('network stack'); return ready(); } });
  page.start(); await tick(); assert.equal(page.refresh.textContent, '重試'); assert.match(page.error.textContent, /尚未確認結果/);
  assert.match(page.status.textContent, /尚未確認構想結果/);
  page.setPrompt('網路失敗後新輸入內容'); page.refresh.fire('click'); await tick();
  assert.equal(page.calls.length, 2); assert.equal(page.calls[1].requestKey, page.calls[0].requestKey);
  assert.equal(page.calls[1].attemptKey, page.calls[0].attemptKey);
  assert.equal(page.calls[1].prompt, page.calls[0].prompt); assert.deepEqual(page.calls[1].descriptor, page.calls[0].descriptor);
});

test('ambiguous failure retains the same receipt attempt even if the story or model changed before retry', async () => {
  const page = harness({ request: async () => { throw Error('no response'); } }); page.start(); await tick();
  page.open({ ...page.descriptor, snapshotKey: 'changed-story' }); assert.equal(page.refresh.textContent, '重試');
  page.refresh.fire('click'); await tick(); assert.equal(page.calls[1].requestKey, 'request-1');
  assert.equal(page.calls[1].attemptKey, page.calls[0].attemptKey);
  assert.equal(page.calls[1].descriptor.snapshotKey, page.calls[0].descriptor.snapshotKey);
});

test('pending responses only allow manual pinned result checks, with no polling or new request key', async () => {
  let count = 0;
  const page = harness({ request: async () => ++count < 3 ?
    { ok: false, pending: true, contextVersion: 'pinned-server-context', cost: 0, cached: true, billingState: 'reserved' } : ready() });
  page.start(); await tick(); await tick(); assert.equal(page.calls.length, 1); assert.equal(page.refresh.textContent, '查看結果');
  assert.doesNotMatch(page.cost.textContent, /不會再次扣費/);
  assert.doesNotMatch(page.cost.textContent, /本次 0/);
  page.setPrompt('處理期間輸入新內容'); page.refresh.fire('click'); await tick();
  assert.equal(page.calls[1].requestKey, 'request-1'); assert.equal(page.calls[1].contextVersion, 'pinned-server-context');
  assert.equal(page.calls[1].attemptKey, page.calls[0].attemptKey);
  assert.equal(page.calls[1].prompt, page.calls[0].prompt); assert.equal(page.calls.length, 2);
  page.refresh.fire('click'); await tick(); assert.equal(page.calls.length, 3); assert.equal(page.list.children.length, 5);
});

test('reload restores pending frozen request and context version, avoiding another automatic provider request', async () => {
  const first = harness({ request: async () => ({ pending: true, contextVersion: 'pinned', cost: 0, cached: true }) });
  first.start(); await tick();
  const next = harness({ state: first.state }); next.setPrompt('重新整理後草稿');
  next.open({ ...next.descriptor, snapshotKey: 'changed-model' }); await tick();
  assert.equal(next.calls.length, 0); assert.equal(next.refresh.textContent, '查看結果');
  next.refresh.fire('click'); await tick();
  assert.equal(next.calls[0].contextVersion, 'pinned'); assert.equal(next.calls[0].prompt, '作者現有提示');
  assert.equal(next.calls[0].attemptKey, first.calls[0].attemptKey);
  assert.equal(next.calls[0].descriptor.snapshotKey, 'story-1:model-A');
  assert.equal(next.insertButton().disabled, true);
});

test('reload while a request was in flight exposes a result check instead of automatically starting again', async () => {
  const pending = deferred(), first = harness({ request: () => pending.promise }); first.start(); await tick();
  const next = harness({ state: first.state }); next.open(); await tick();
  assert.equal(next.calls.length, 0); assert.equal(next.refresh.textContent, '查看結果');
  next.refresh.fire('click'); await tick(); assert.equal(next.calls[0].requestKey, 'request-1');
  pending.resolve(ready()); await tick();
});

test('terminal provider failure uses a fresh explicit batch while keeping prior cards available', async () => {
  let count = 0;
  const page = harness({ request: async () => ++count === 2 ? { ok: false, error: '<b>模型失敗</b>', retryable: false, cost: 0 } : ready() });
  page.start(); await tick(); page.refresh.fire('click'); await tick();
  assert.equal(page.error.textContent, '<b>模型失敗</b>'); assert.match(page.refresh.textContent, /重新構思.*15 credits/);
  assert.equal(page.list.children.length, 5); assert.equal(page.insertButton().disabled, false);
  page.refresh.fire('click'); await tick(); assert.equal(page.calls[2].requestKey, 'request-3');
});

test('late results after closing or switching scope update only their originating cache', async () => {
  const first = deferred(), second = deferred();
  const page = harness({ request: payload => payload.descriptor.scope === 'chapter' ? first.promise : second.promise });
  page.start(); await tick(); page.controller.close();
  page.start({ ...page.descriptor, key: 'prop:14', scope: 'prop', resourceId: 14 }); await tick();
  second.resolve(ready([suggestion('物件方向', '描述特殊道具')])); await tick();
  first.resolve(ready([suggestion('章節方向', '章節轉折')])); await tick();
  assert.equal(page.list.children[0].children[0].textContent, '物件方向');
  assert.equal(JSON.parse(page.state.get(key())).ideas[0].title, '章節方向');
  page.open(); await tick(); assert.equal(page.calls.length, 2); assert.equal(page.list.children[0].children[0].textContent, '章節方向');
});

test('close/reopen during a running request reattaches the same batch instead of duplicating it', async () => {
  const pending = deferred(), page = harness({ request: () => pending.promise }); page.start(); await tick();
  page.controller.close(); page.open(); await tick(); assert.equal(page.calls.length, 1);
  pending.resolve(ready()); await tick(); assert.equal(page.list.children.length, 5);
});

test('insert is explicit and passes only direction text, preserving titles and reasons as presentation', async () => {
  const page = harness({ request: async () => ready([{ title: '<img src=x>', text: '方向正文\n下一段', reason: '<script>來源說明</script>' }]) });
  page.start(); await tick();
  const card = page.list.children[0]; assert.equal(card.tag, 'li'); assert.equal(card.children[0].textContent, '<img src=x>');
  assert.equal(card.children[1].textContent, '方向正文\n下一段');
  assert.equal(card.children[2].children[0].className, 'prompt-idea-reason-label');
  assert.equal(card.children[2].children[0].textContent, '呼應目前設定');
  assert.equal(card.children[2].children[1].textContent, '：<script>來源說明</script>');
  assert.equal(page.insertions.length, 0); page.insertButton().fire('click');
  assert.deepEqual(page.insertions, ['方向正文\n下一段']); assert.match(page.error.textContent, /已加入提示/);
  assert.equal(page.error.getAttribute('role'), 'status'); assert.equal(page.error.dataset.tone, 'success');
});

test('insertion limit and busy errors stay inline without losing cards or forcing a paid request', async () => {
  for (const result of [{ ok: false, reason: 'tooLong' }, { ok: false, reason: 'composing' }]) {
    const page = harness({ insertText: () => result }); page.start(); await tick(); page.insertButton().fire('click');
    assert.match(page.error.textContent, result.reason === 'tooLong' ? /超過提示上限/ : /目前無法/);
    assert.equal(page.error.getAttribute('role'), 'alert'); assert.equal(page.error.dataset.tone, 'error');
    assert.equal(page.list.children.length, 5); assert.equal(page.calls.length, 1);
  }
});

test('actual fill busy state disables insert and refresh while an idea response may still complete', async () => {
  const pending = deferred(), page = harness({ request: () => pending.promise }); page.start(); await tick();
  page.controller.setBusy(true); pending.resolve(ready()); await tick();
  assert.equal(page.refresh.disabled, true); assert.equal(page.insertButton().disabled, true);
  page.refresh.fire('click'); page.insertButton().fire('click'); assert.equal(page.calls.length, 1); assert.equal(page.insertions.length, 0);
  page.controller.setBusy(false); assert.equal(page.refresh.disabled, false); assert.equal(page.insertButton().disabled, false);
});

test('closing never aborts a possibly paid request and closed cards cannot insert into another draft', async () => {
  const pending = deferred(), page = harness({ request: () => pending.promise }); page.start(); await tick();
  page.controller.close(); pending.resolve(ready()); await tick();
  page.open(); const button = page.insertButton(); page.controller.close(); button.fire('click');
  assert.equal(page.insertions.length, 0); assert.equal(page.calls.length, 1);
});

test('storage denied still preserves the in-page cache and request retries', async () => {
  const page = harness({ blocked: true }); page.start(); await tick(); page.controller.close(); page.open(); await tick();
  assert.equal(page.calls.length, 1); assert.equal(page.list.children.length, 5);
});

test('native mobile disclosure starts collapsed and retains user choice across reopen', async () => {
  const page = harness({ mobile: true }); assert.equal(page.panel.open, false);
  page.open(); await tick(); page.panel.open = true; page.controller.close(); page.open();
  assert.equal(page.panel.open, true);
  const desktop = harness(); assert.equal(desktop.panel.open, true);
});

test('malformed cache records and target identity mismatches cannot create usable foreign cards', async () => {
  const first = harness(); first.start(); await tick(); const saved = JSON.parse(first.state.get(key()));
  for (const value of ['{', 'null', '[]', JSON.stringify({ ...saved, ideas: [{ title: '缺少提示' }] }),
    JSON.stringify({ ...saved, descriptor: { ...saved.descriptor, resourceId: 99 } })]) {
    const page = harness({ state: new Map([[key(), value]]) }); page.start(); await tick();
    assert.equal(page.calls.length, 1); assert.equal(page.list.children.length, 5);
  }
});

test('empty ideas or malformed responses show useful state and leave the prompt workflow available', async () => {
  for (const response of [ready([]), { ok: true, ideas: [{ title: '無正文' }] }, undefined]) {
    const page = harness({ request: async () => response }); page.start(); await tick();
    assert.equal(page.list.children.length, 0); assert.equal(page.refresh.disabled, false);
    assert.match(page.status.textContent, Array.isArray(response && response.ideas) && !response.ideas.length ? /沒有可用構想/ : /尚未確認構想結果/);
  }
});

test('missing manual request key does not request an unidentifiable paid batch', async () => {
  let generated = false;
  const page = harness({ newRequestKey: () => { if (!generated) { generated = true; return 'first-attempt'; } throw Error('uuid unavailable'); } });
  page.start(); await tick();
  page.refresh.fire('click'); await tick(); assert.equal(page.calls.length, 1); assert.match(page.error.textContent, /目前無法/);
});

test('a safe receipt is required when the author explicitly starts the initial request', async () => {
  const page = harness({ newRequestKey: () => { throw Error('uuid unavailable'); } });
  assert.equal(page.open(), true); page.refresh.fire('click'); await tick(); assert.equal(page.calls.length, 0);
  assert.match(page.error.textContent, /目前無法/); assert.equal(page.error.getAttribute('role'), 'alert');
});

test('reload restores the same attempt for an ambiguous error even after model/context drift', async () => {
  const first = harness({ request: async () => { throw Error('response lost'); } }); first.start(); await tick();
  const next = harness({ state: first.state }); next.open({ ...next.descriptor, snapshotKey: 'different-model-and-story' });
  await tick(); assert.equal(next.calls.length, 0); assert.equal(next.refresh.textContent, '重試');
  next.setPrompt('改過的草稿'); next.refresh.fire('click'); await tick();
  assert.equal(next.calls[0].attemptKey, first.calls[0].attemptKey);
  assert.equal(next.calls[0].requestKey, 'request-1'); assert.equal(next.calls[0].prompt, first.calls[0].prompt);
  assert.equal(next.insertButton().disabled, true);
});

test('explicit blank configured messages are retained instead of replaced with generic or browser errors', async () => {
  const page = harness({ texts: { failed: '', connection: '', inserted: '' }, request: async () => { throw Error('network internals'); } });
  page.start(); await tick(); assert.equal(page.error.textContent, ''); assert.equal(page.error.hidden, true);
  const next = harness({ texts: { inserted: '' } }); next.start(); await tick(); next.insertButton().fire('click');
  assert.equal(next.error.textContent, ''); assert.equal(next.error.hidden, true);
});

test('only a confirmed refund displays refunded copy and preflight errors display no charge', async () => {
  for (const code of ['no_api_key', 'no_model', 'insufficient_credits', 'ideas_request_invalid']) {
    const page = harness({ request: async () => ({ ok: false, error: code, billingState: 'not_charged', retryable: false }) });
    page.start(); await tick();
    assert.match(page.status.textContent, /這次未扣款/);
    assert.doesNotMatch(page.status.textContent, /已退回/);
    assert.equal(page.error.textContent, code);
    assert.match(page.refresh.textContent, /重新構思.*15 credits/);
    page.controller.close(); page.open(); await tick(); assert.equal(page.calls.length, 1);
    const reloaded = harness({ state: page.state }); reloaded.open(); await tick();
    assert.match(reloaded.status.textContent, /這次未扣款/); assert.equal(reloaded.calls.length, 0);
  }
  const refunded = harness({ request: async () => ({ ok: false, error: '模型未完成', billingState: 'refunded', retryable: false }) });
  refunded.start(); await tick(); assert.match(refunded.status.textContent, /預扣 credit 已退回/);
  const reloaded = harness({ state: refunded.state }); reloaded.open();
  assert.match(reloaded.status.textContent, /預扣 credit 已退回/); assert.equal(reloaded.calls.length, 0);
});

test('unknown errors retain the same receipt and never promise no charge or refund', async () => {
  const page = harness({ request: async () => ({ ok: false, error: '伺服器忙碌', billingState: 'unknown', retryable: true }) });
  page.start(); await tick();
  assert.match(page.status.textContent, /尚未確認構想結果與扣款狀態/);
  assert.doesNotMatch(page.status.textContent, /未扣款|已退回/);
  const reloaded = harness({ state: page.state }); reloaded.open(); await tick();
  assert.equal(reloaded.calls.length, 0); assert.equal(reloaded.refresh.textContent, '重試');
  reloaded.refresh.fire('click'); await tick();
  assert.equal(reloaded.calls[0].attemptKey, page.calls[0].attemptKey);
  assert.equal(reloaded.calls[0].requestKey, page.calls[0].requestKey);
});

test('legacy cached pending attempts can be checked without creating a new paid receipt', async () => {
  const first = harness({ request: async () => ({ pending: true, contextVersion: 'legacy-context', cost: 0, cached: true }) });
  first.start(); await tick();
  const saved = JSON.parse(first.state.get(key()));
  saved.requestKey = 'auto'; delete saved.billingState;
  const next = harness({ state: new Map([[key(), JSON.stringify(saved)]]) });
  next.open(); await tick(); assert.equal(next.calls.length, 0); assert.equal(next.refresh.textContent, '查看結果');
  next.refresh.fire('click'); await tick();
  assert.equal(next.calls[0].requestKey, 'auto'); assert.equal(next.calls[0].attemptKey, saved.attemptKey);
  assert.equal(next.calls[0].contextVersion, 'legacy-context'); assert.equal(next.list.children.length, 5);
});
