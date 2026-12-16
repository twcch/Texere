'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const composer = require('../static/js/prompt-composer.js');

const key = (target = 'chapter:11', user = '7', book = '4') =>
  `texere.aiFillDraft.v1.${encodeURIComponent(user)}.${encodeURIComponent(book)}.${encodeURIComponent(target)}`;
const record = (text, start = text.length, end = start, scroll = 0) => JSON.stringify({ text, start, end, scroll });
const tick = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function harness({ stored = {}, state = new Map(Object.entries(stored)), blocked = false,
  writeBlocked = false, getterBlocked = false, user = '7', book = '4', maxChars = 12000,
  onSubmit = async () => ({ ok: true }), texts = {}, visualViewport = false,
  onOpen, onClose, onBusy, onFailure,
} = {}) {
  const doc = { activeElement: null, body: { style: { overflow: 'auto', paddingRight: '4px' } },
    documentElement: { clientWidth: 980 } };
  function events(target) {
    const handlers = new Map();
    target.addEventListener = (type, fn) => handlers.set(type, [...(handlers.get(type) || []), fn]);
    target.fire = (type, values = {}) => {
      const event = { type, target, defaultPrevented: false, stopped: false,
        preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }, ...values };
      for (const fn of handlers.get(type) || []) fn(event);
      return event;
    };
    return target;
  }
  function element(parent = null) {
    const attrs = new Map(), classes = new Set(), styles = new Map();
    return events({ parent, ownerDocument: doc, hidden: false, disabled: false, readOnly: false,
      placeholder: '自由描述想要的方向', value: '', textContent: '', scrollTop: 0, scrollHeight: 1200,
      selectionStart: 0, selectionEnd: 0,
      dataset: {}, isConnected: true,
      style: { setProperty(name, value) { styles.set(name, value); }, removeProperty(name) { styles.delete(name); },
        getPropertyValue(name) { return styles.get(name) || ''; } },
      classList: { toggle(name, force) { if (force) classes.add(name); else classes.delete(name); },
        contains(name) { return classes.has(name); } },
      setAttribute(name, value) { attrs.set(name, String(value)); },
      getAttribute(name) { return attrs.get(name) ?? null; },
      removeAttribute(name) { attrs.delete(name); },
      contains(node) { for (let next = node; next; next = next.parent) if (next === this) return true; return false; },
      closest(selector) {
        if (selector !== '[hidden]') return null;
        for (let next = this; next; next = next.parent) if (next.hidden) return next;
        return null;
      },
      getClientRects() { return this.closest('[hidden]') ? [] : [{}]; },
      focus(options) { doc.activeElement = this; this.focusOptions = options; doc.fire('focusin', { target: this }); },
      setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; },
      querySelector() { return null; },
    });
  }
  events(doc);
  const win = events({ innerWidth: 1000, getComputedStyle: () => ({ paddingRight: '4px' }) });
  if (visualViewport) win.visualViewport = events({ height: 780, offsetTop: 0 });
  const storage = {
    getItem(name) { if (blocked) throw Error('read denied'); return state.get(name) ?? null; },
    setItem(name, value) { if (blocked || writeBlocked) throw Error('write denied'); state.set(name, value); },
    removeItem(name) { if (blocked || writeBlocked) throw Error('remove denied'); state.delete(name); },
  };
  Object.defineProperty(win, 'sessionStorage', { get() { if (getterBlocked) throw Error('storage denied'); return storage; } });
  doc.defaultView = win;
  const dialog = element(); dialog.hidden = true;
  const panel = element(dialog), input = element(panel), confirm = element(panel), confirmLabel = element(confirm);
  const note = element(panel), context = element(panel), count = element(panel), draftStatus = element(panel);
  const expand = element(panel), expandLabel = element(expand), headerClose = element(panel), footerClose = element(panel);
  const help = element(panel), helpLink = element(help), trigger = element(), background = element();
  const nodes = { '.prompt-composer': panel, '#ai-fill-input': input, '#ai-fill-confirm': confirm,
    '#ai-fill-confirm-label': confirmLabel, '#ai-fill-note': note, '#ai-fill-context': context,
    '#ai-fill-count': count, '#ai-fill-draft-status': draftStatus, '#ai-fill-expand': expand };
  const focusable = [headerClose, help, helpLink, expand, input, footerClose, confirm];
  dialog.querySelector = selector => nodes[selector] ?? null;
  dialog.querySelectorAll = selector => selector === '[data-ai-fill-cancel]' ? [headerClose, footerClose] : focusable;
  expand.querySelector = selector => selector === '[data-ai-fill-expand-label]' ? expandLabel : null;
  trigger.focus();
  const calls = [];
  const controller = composer.create({ dialog, userId: user, bookId: book, maxChars, texts, onOpen, onClose, onBusy, onFailure,
    onSubmit(text, descriptor) { calls.push([text, descriptor]); return onSubmit(text, descriptor); } });
  const descriptor = { key: 'chapter:11', context: '第 1 章〈相逢〉', empty: '本章發生什麼事？' };
  return { doc, win, state, dialog, panel, input, confirm, confirmLabel, note, context, count,
    draftStatus, expand, expandLabel, headerClose, footerClose, help, helpLink, trigger, background,
    calls, controller, descriptor,
    open(target = descriptor) { return controller.open(target); },
    type(text, start = text.length, end = start, scroll = 0) {
      input.value = text; input.setSelectionRange(start, end); input.scrollTop = scroll; input.fire('input');
    },
  };
}

test('backdrop clicks keep the editor and text open; explicit close restores focus and resumes draft', () => {
  const page = harness();
  page.open(); page.type('劇情方向\n第二段，保留每個字。', 3, 6, 120);
  page.dialog.fire('click');
  assert.equal(page.dialog.hidden, false);
  assert.equal(page.input.value, '劇情方向\n第二段，保留每個字。');
  page.footerClose.fire('click');
  assert.equal(page.dialog.hidden, true);
  assert.equal(page.doc.activeElement, page.trigger);
  assert.equal(page.doc.body.style.overflow, 'auto');
  assert.equal(page.doc.body.style.paddingRight, '4px');
  page.open();
  assert.equal(page.input.value, '劇情方向\n第二段，保留每個字。');
  assert.equal(page.input.selectionStart, 3);
  assert.equal(page.input.selectionEnd, 6);
  assert.equal(page.input.scrollTop, 120);
  assert.equal(page.draftStatus.dataset.state, 'restored');
});

test('reload restores the text, caret and scroll from sessionStorage and pagehide captures last position', () => {
  const first = harness(); first.open(); first.type('未完成的方向，重新整理後接著寫。');
  first.input.setSelectionRange(2, 5); first.input.scrollTop = 84; first.win.fire('pagehide');
  const next = harness({ state: first.state }); next.open();
  assert.equal(next.input.value, first.input.value);
  assert.equal(next.input.selectionStart, 2);
  assert.equal(next.input.selectionEnd, 5);
  assert.equal(next.input.scrollTop, 84);
  const unload = first.win.fire('beforeunload');
  assert.equal(unload.defaultPrevented, false);
});

test('drafts stay separate across chapters, characters, props, books and accounts', () => {
  const page = harness(); page.open(); page.type('章節草稿');
  const targets = ['chapter:12', 'character:11', 'prop:11', 'global'];
  for (const target of targets) {
    page.open({ key: target, context: target }); assert.equal(page.input.value, ''); page.type(target + '草稿');
  }
  page.open(); assert.equal(page.input.value, '章節草稿');
  const differentBook = harness({ state: page.state, book: '5' }); differentBook.open();
  const differentUser = harness({ state: page.state, user: '8' }); differentUser.open();
  assert.equal(differentBook.input.value, ''); assert.equal(differentUser.input.value, '');
  for (const target of targets) assert.equal(JSON.parse(page.state.get(key(target))).text, target + '草稿');
});

test('emptying a restored prompt deliberately removes that draft, rather than restoring old text', () => {
  const page = harness({ stored: { [key()]: record('舊草稿') } }); page.open(); page.type('');
  page.controller.close(); page.open();
  assert.equal(page.input.value, ''); assert.equal(page.state.has(key()), false);
  assert.equal(page.draftStatus.dataset.state, 'empty');
});

test('storage getter denial or quota denial preserves text in this page and warns before reload', () => {
  for (const unavailable of [{ blocked: true }, { writeBlocked: true }, { getterBlocked: true }]) {
    const page = harness(unavailable); page.open(); page.type('無法寫入儲存空間的草稿');
    assert.equal(page.controller.hasVolatileDraft(), true);
    assert.equal(page.draftStatus.dataset.state, 'memory');
    page.controller.close(); page.open(); assert.equal(page.input.value, '無法寫入儲存空間的草稿');
    assert.equal(page.win.fire('beforeunload').defaultPrevented, true);
  }
});

test('failed deletion does not resurrect old text during reopen and remains a volatile change', () => {
  const page = harness({ stored: { [key()]: record('需要清除的舊草稿') }, writeBlocked: true });
  page.open(); page.type(''); page.controller.close(); page.open();
  assert.equal(page.input.value, ''); assert.equal(page.controller.hasVolatileDraft(), true);
  assert.equal(page.win.fire('beforeunload').defaultPrevented, true);
});

test('no draft and storage denial alone never trigger unnecessary navigation warnings', () => {
  const page = harness({ blocked: true }); page.open(); page.type('');
  assert.equal(page.controller.hasVolatileDraft(), false);
  assert.equal(page.win.fire('beforeunload').defaultPrevented, false);
});

test('successful submission passes exact author text and target, clears only the submitted draft and closes', async () => {
  const other = key('character:14');
  const page = harness({ stored: { [other]: record('其他角色想法') } });
  page.open(); const value = '  描寫節奏\n😺 保留換行與空白。  '; page.type(value);
  page.confirm.fire('click'); await tick();
  assert.equal(page.calls.length, 1);
  assert.equal(page.calls[0][0], value);
  assert.equal(page.calls[0][1], page.descriptor);
  assert.equal(page.state.has(key()), false);
  assert.equal(JSON.parse(page.state.get(other)).text, '其他角色想法');
  assert.equal(page.dialog.hidden, true); assert.equal(page.doc.activeElement, page.trigger);
  page.open(); assert.equal(page.input.value, '');
});

test('blank direction can still be submitted without manufacturing a draft', async () => {
  const page = harness(); page.open(); page.confirm.fire('click'); await tick();
  assert.equal(page.calls[0][0], ''); assert.equal(page.state.has(key()), false);
  assert.equal(page.dialog.hidden, true);
});

test('API failures and thrown network errors keep prompt open, show configured inline error and allow retry', async () => {
  for (const [failure, expected] of [[async () => ({ ok: false, error: '<b>餘額不足</b>' }), '<b>餘額不足</b>'],
    [async () => { throw Error('raw browser error'); }, '補完未完成，提示已保留。請稍後再試。']]) {
    const page = harness({ onSubmit: failure }); page.open(); page.type('失敗後繼續修改');
    page.confirm.fire('click'); await tick();
    assert.equal(page.dialog.hidden, false); assert.equal(page.input.value, '失敗後繼續修改');
    assert.equal(page.note.textContent, expected);
    assert.equal(page.note.hidden, false); assert.equal(page.note.getAttribute('role'), 'alert');
    assert.equal(page.input.readOnly, false); assert.equal(page.confirm.disabled, false);
    assert.equal(page.state.has(key()), true);
    page.type('重新整理後的方向'); assert.equal(page.note.hidden, true);
    page.confirm.fire('click'); await tick(); assert.equal(page.calls.length, 2);
  }
});

test('unknown unsuccessful results show a useful error while preserving the prompt', async () => {
  const page = harness({ onSubmit: async () => undefined }); page.open(); page.type('草稿');
  page.confirm.fire('click'); await tick();
  assert.equal(page.dialog.hidden, false); assert.match(page.note.textContent, /提示已保留/);
});

test('busy requests cannot be duplicated, dismissed, switched, edited through normal input, or expanded', async () => {
  const pending = deferred(), page = harness({ onSubmit: () => pending.promise });
  page.open(); page.type('發送中的方向'); page.confirm.fire('click'); page.confirm.fire('click');
  assert.equal(page.controller.isBusy(), true); assert.equal(page.input.readOnly, true);
  assert.equal(page.headerClose.disabled, true); assert.equal(page.footerClose.disabled, true);
  assert.equal(page.expand.disabled, true); assert.equal(page.panel.getAttribute('aria-busy'), 'true');
  assert.equal(page.controller.close(), false); assert.equal(page.open({ key: 'chapter:12' }), false);
  page.dialog.fire('click'); page.headerClose.fire('click');
  page.dialog.fire('keydown', { key: 'Escape' }); page.expand.fire('click');
  assert.equal(page.dialog.hidden, false); assert.equal(page.panel.classList.contains('is-expanded'), false);
  assert.equal(page.win.fire('beforeunload').defaultPrevented, true);
  await tick(); assert.equal(page.calls.length, 1);
  assert.equal(JSON.parse(page.state.get(key())).text, '發送中的方向');
  pending.resolve({ ok: true }); await tick();
  assert.equal(page.controller.isBusy(), false); assert.equal(page.dialog.hidden, true);
});

test('success does not erase a draft changed programmatically while the request was pending', async () => {
  const pending = deferred(), page = harness({ onSubmit: () => pending.promise });
  page.open(); page.type('送出的方向'); page.confirm.fire('click'); await tick();
  page.input.value = '較新的草稿'; pending.resolve({ ok: true }); await tick(); page.open();
  assert.equal(page.input.value, '較新的草稿');
});

test('over-limit pasted text stays intact, is counted by Unicode code points, and cannot be submitted', async () => {
  const page = harness({ maxChars: 12 }); page.open(); page.type('😺'.repeat(12));
  assert.equal(page.count.textContent, '12 / 12 字'); assert.equal(page.confirm.disabled, false);
  page.type('😺'.repeat(12) + '中');
  assert.equal(page.input.value, '😺'.repeat(12) + '中');
  assert.equal(page.count.textContent, '13 / 12 字'); assert.equal(page.confirm.disabled, true);
  assert.equal(page.count.classList.contains('is-over-limit'), true);
  assert.equal(page.input.getAttribute('aria-invalid'), 'true'); assert.match(page.note.textContent, /內容已保留/);
  page.confirm.fire('click'); page.dialog.fire('keydown', { key: 'Enter', ctrlKey: true }); await tick();
  assert.equal(page.calls.length, 0); assert.equal(JSON.parse(page.state.get(key())).text, page.input.value);
  page.controller.close(); page.open(); assert.equal(page.input.value.length, 25);
});

test('12,000-character long text supports count and submission without a browser maxlength truncation', async () => {
  const page = harness(); page.open(); page.type('方向😺'.repeat(4000));
  assert.equal(page.count.textContent, '12,000 / 12,000 字');
  page.confirm.fire('click'); await tick(); assert.equal(page.calls[0][0], '方向😺'.repeat(4000));
});

test('ordinary Enter creates no request; Ctrl/Cmd Enter submits once outside IME composition', async () => {
  const pending = deferred(), page = harness({ onSubmit: () => pending.promise }); page.open(); page.type('方向');
  assert.equal(page.dialog.fire('keydown', { key: 'Enter' }).defaultPrevented, false);
  page.input.fire('compositionstart');
  assert.equal(page.dialog.fire('keydown', { key: 'Enter', ctrlKey: true }).defaultPrevented, false);
  page.confirm.fire('click');
  assert.equal(page.controller.isBusy(), false);
  page.input.fire('compositionend');
  assert.equal(page.dialog.fire('keydown', { key: 'Enter', metaKey: true, isComposing: true }).defaultPrevented, false);
  assert.equal(page.dialog.fire('keydown', { key: 'Enter', ctrlKey: true, keyCode: 229 }).defaultPrevented, false);
  assert.equal(page.dialog.fire('keydown', { key: 'Enter', metaKey: true }).defaultPrevented, true);
  page.dialog.fire('keydown', { key: 'Enter', ctrlKey: true }); await tick(); assert.equal(page.calls.length, 1);
  pending.resolve({ ok: true }); await tick();
});

test('Escape preserves draft and restores trigger focus, while IME Escape never dismisses the editor', () => {
  const page = harness(); page.open(); page.type('逃離後保留的想法');
  assert.equal(page.dialog.fire('keydown', { key: 'Escape', isComposing: true }).defaultPrevented, false);
  assert.equal(page.dialog.hidden, false);
  page.input.fire('compositionstart'); page.dialog.fire('keydown', { key: 'Escape' });
  assert.equal(page.dialog.hidden, false); page.input.fire('compositionend');
  const event = page.dialog.fire('keydown', { key: 'Escape' });
  assert.equal(event.defaultPrevented, true); assert.equal(event.stopped, true);
  assert.equal(page.dialog.hidden, true); assert.equal(page.doc.activeElement, page.trigger);
  page.open(); assert.equal(page.input.value, '逃離後保留的想法');
});

test('focus stays inside the modal and Tab cycles only visible enabled controls', () => {
  const page = harness(); page.open();
  assert.equal(page.doc.activeElement, page.input); assert.deepEqual(page.input.focusOptions, { preventScroll: true });
  page.confirm.focus(); assert.equal(page.dialog.fire('keydown', { key: 'Tab' }).defaultPrevented, true);
  assert.equal(page.doc.activeElement, page.headerClose);
  assert.equal(page.dialog.fire('keydown', { key: 'Tab', shiftKey: true }).defaultPrevented, true);
  assert.equal(page.doc.activeElement, page.confirm);
  page.background.focus(); assert.equal(page.doc.activeElement, page.input);
  page.help.hidden = true; page.headerClose.disabled = true; page.confirm.disabled = true;
  page.footerClose.focus(); page.dialog.fire('keydown', { key: 'Tab' });
  assert.equal(page.doc.activeElement, page.expand);
});

test('focus mode toggles without altering draft, caret or scroll and resets on a later open', () => {
  const page = harness(); page.open(); page.type('長文思考區', 1, 3, 92); page.expand.fire('click');
  assert.equal(page.panel.classList.contains('is-expanded'), true);
  assert.equal(page.expand.getAttribute('aria-pressed'), 'true'); assert.equal(page.expandLabel.textContent, '還原編輯視窗');
  assert.equal(page.input.selectionStart, 1); assert.equal(page.input.selectionEnd, 3); assert.equal(page.input.scrollTop, 92);
  assert.equal(page.input.value, '長文思考區'); page.expand.fire('click');
  assert.equal(page.panel.classList.contains('is-expanded'), false); page.expand.fire('click');
  page.controller.close(); page.open(); assert.equal(page.panel.classList.contains('is-expanded'), false);
});

test('malformed records cannot crash the composer or inject markup through context and errors', () => {
  for (const value of ['{', 'null', '[]', record(''), JSON.stringify({ text: 2 }), JSON.stringify({ text: '可接續', start: -5, end: 999, scroll: -2 })]) {
    const page = harness({ stored: { [key()]: value } });
    assert.equal(page.open({ key: 'chapter:11', context: '<script>秘密</script>' }), true);
    assert.equal(page.context.textContent, '<script>秘密</script>');
    if (page.input.value) {
      assert.equal(page.input.selectionStart, 0); assert.equal(page.input.selectionEnd, 3); assert.equal(page.input.scrollTop, 0);
    } else assert.equal(page.input.value, '');
  }
});

test('empty title-specific placeholder falls back to the original and configurable texts retain placeholders', () => {
  const page = harness({ texts: { count: '字數 {count}；上限 {limit}', idle: '開始 AI 補完' } });
  page.open(); assert.equal(page.context.textContent, '第 1 章〈相逢〉');
  assert.equal(page.input.placeholder, '本章發生什麼事？'); assert.equal(page.confirmLabel.textContent, '開始 AI 補完');
  page.type('想法'); assert.equal(page.count.textContent, '字數 2；上限 12,000');
  page.open({ key: 'global', context: '全書設定' }); assert.equal(page.input.placeholder, '自由描述想要的方向');
});

test('intentionally blank failure messages and configurable blank network messages stay blank', async () => {
  for (const onSubmit of [async () => ({ ok: false, error: '' }), async () => { throw Error('provider stack trace'); }]) {
    const page = harness({ onSubmit, texts: { networkError: '' } }); page.open(); page.type('保留內容');
    page.confirm.fire('click'); await tick();
    assert.equal(page.note.textContent, ''); assert.equal(page.note.hidden, true); assert.equal(page.input.value, '保留內容');
  }
});

test('clearing a draft that was only in memory removes the reload warning', () => {
  const page = harness({ blocked: true }); page.open(); page.type('暫存在記憶體');
  assert.equal(page.controller.hasVolatileDraft(), true); page.type('');
  assert.equal(page.controller.hasVolatileDraft(), false); assert.equal(page.win.fire('beforeunload').defaultPrevented, false);
});

test('mobile visual viewport changes keep the editor inside the keyboard-visible area and clean up on close', () => {
  const page = harness({ visualViewport: true }); page.open();
  assert.equal(page.dialog.style.getPropertyValue('--prompt-viewport-height'), '780px');
  assert.equal(page.dialog.style.getPropertyValue('--prompt-viewport-top'), '0px');
  page.win.visualViewport.height = 420; page.win.visualViewport.offsetTop = 74; page.win.visualViewport.fire('resize');
  assert.equal(page.dialog.style.getPropertyValue('--prompt-viewport-height'), '420px');
  assert.equal(page.dialog.style.getPropertyValue('--prompt-viewport-top'), '74px');
  page.win.visualViewport.offsetTop = 90; page.win.visualViewport.fire('scroll');
  assert.equal(page.dialog.style.getPropertyValue('--prompt-viewport-top'), '90px');
  page.controller.close(); assert.equal(page.dialog.style.getPropertyValue('--prompt-viewport-height'), '');
  page.win.visualViewport.fire('resize'); assert.equal(page.dialog.style.getPropertyValue('--prompt-viewport-height'), '');
});

test('idea insertion appends exact text without replacing selected author text, persists draft and puts caret at end', () => {
  const page = harness(); page.open(); page.type('  作者原稿\n第二段  ', 2, 6);
  assert.deepEqual(page.controller.insertText('AI 方向\n可繼續修改'), { ok: true });
  const expected = '  作者原稿\n第二段  \n\nAI 方向\n可繼續修改';
  assert.equal(page.controller.getText(), expected); assert.equal(page.input.value, expected);
  assert.equal(page.input.selectionStart, expected.length); assert.equal(page.input.selectionEnd, expected.length);
  assert.equal(page.input.scrollTop, page.input.scrollHeight); assert.equal(JSON.parse(page.state.get(key())).text, expected);
  page.controller.close(); page.open(); assert.equal(page.input.value, expected);
});

test('idea insertion refuses closed, busy, IME and over-limit states without changing author text', async () => {
  const pending = deferred(), page = harness({ maxChars: 5, onSubmit: () => pending.promise });
  assert.deepEqual(page.controller.insertText('方向'), { ok: false, reason: 'closed' });
  page.open(); page.type('😺😺');
  assert.deepEqual(page.controller.insertText('方向'), { ok: false, reason: 'tooLong' });
  assert.equal(page.input.value, '😺😺'); page.input.fire('compositionstart');
  assert.deepEqual(page.controller.insertText('中'), { ok: false, reason: 'composing' }); page.input.fire('compositionend');
  assert.deepEqual(page.controller.insertText('中'), { ok: true }); assert.equal(page.input.value, '😺😺\n\n中');
  page.confirm.fire('click'); assert.deepEqual(page.controller.insertText('中'), { ok: false, reason: 'busy' });
  pending.resolve({ ok: false }); await tick();
});

test('composer lifecycle hooks report ready drafts, exactly one busy transition and explicit or successful close', async () => {
  const events = [], pending = deferred(); let page;
  page = harness({ onSubmit: () => pending.promise,
    onOpen(descriptor) { events.push(['open', descriptor.key, page.controller.getText()]); },
    onClose(descriptor) { events.push(['close', descriptor.key]); },
    onBusy(busy) { events.push(['busy', busy]); },
  });
  page.open(); page.type('方向'); page.controller.close(); page.open(); page.confirm.fire('click');
  page.confirm.fire('click'); pending.resolve({ ok: true }); await tick();
  assert.deepEqual(events, [['open', 'chapter:11', ''], ['close', 'chapter:11'], ['open', 'chapter:11', '方向'],
    ['busy', true], ['busy', false], ['close', 'chapter:11']]);
});


test('departure persistence reports durable draft state without losing exact text or descriptor', () => {
  const page = harness(); page.open(); page.type('  付費前保留\n兩段原稿  ');
  assert.equal(page.controller.isOpen(), true);
  assert.equal(page.controller.descriptorKey(), page.descriptor.key);
  assert.equal(page.controller.persistDraft(), true);
  assert.equal(JSON.parse(page.state.get(key())).text, '  付費前保留\n兩段原稿  ');
  page.controller.close();
  assert.equal(page.controller.isOpen(), false);
  const blocked = harness({ writeBlocked: true }); blocked.open(); blocked.type('不能離開的原稿');
  assert.equal(blocked.controller.persistDraft(), false);
  assert.equal(blocked.input.value, '不能離開的原稿');
});

test('insufficient credits can hand off to topup after the composer settles and preserves the draft', async () => {
  let page, handedOff = false;
  page = harness({ onSubmit: async () => ({ ok: false, error: '餘額不足', code: 'insufficient_credits', balance: 0 }),
    onFailure(result) {
      assert.equal(page.controller.isBusy(), false);
      assert.equal(result.balance, 0);
      assert.equal(page.controller.close(), true);
      handedOff = true;
    } });
  page.open(); page.type('補值後繼續這份要求'); page.confirm.fire('click'); await tick();
  assert.equal(handedOff, true); assert.equal(page.dialog.hidden, true);
  page.open(); assert.equal(page.input.value, '補值後繼續這份要求');
});
