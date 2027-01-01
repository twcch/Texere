'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const assist = require('../static/js/form-assist.js');

function makeEvent(type, target, init = {}) {
  return {
    type, target, key: init.key, shiftKey: !!init.shiftKey, isComposing: !!init.isComposing,
    keyCode: init.keyCode, persisted: !!init.persisted, defaultPrevented: !!init.defaultPrevented,
    returnValue: undefined, stopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this.stopped = true; },
  };
}

function makeTarget(extra = {}) {
  const listeners = new Map();
  return Object.assign({
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      listeners.set(type, (listeners.get(type) || []).filter(item => item !== fn));
    },
    listenerCount(type) { return (listeners.get(type) || []).length; },
    emit(event) {
      for (const fn of [...(listeners.get(event.type) || [])]) fn(event);
      return event;
    },
  }, extra);
}

function makeDocument() {
  const doc = makeTarget({ readyState: 'complete', activeElement: null, created: [], byId: {} });
  doc.body = makeElement(doc, 'body');
  doc.documentElement = makeElement(doc, 'html');
  doc.activeElement = doc.body;
  doc.createElement = tag => { const node = makeElement(doc, tag); doc.created.push(node); return node; };
  doc.getElementById = id => doc.byId[id] || null;
  doc.querySelector = () => null;
  doc.querySelectorAll = () => [];
  return doc;
}

function makeElement(doc, tag, attrs = {}) {
  const node = makeTarget({
    tagName: String(tag).toUpperCase(), ownerDocument: doc, dataset: {}, attributes: { ...attrs },
    hidden: false, value: '', textContent: '', type: attrs.type, disabled: false, focused: 0,
    scrollHeight: 120, inserted: [], descendants: [], parentElement: null,
    style: { props: {}, setProperty(name, value) { this.props[name] = value; } },
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    removeAttribute(name) { delete this.attributes[name]; },
    hasAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name); },
    insertAdjacentElement(position, other) { this.inserted.push([position, other]); return other; },
    focus() { doc.activeElement = node; node.focused += 1; },
    getClientRects() { return [{}]; },
    contains(other) { return other === node || node.descendants.includes(other); },
    closest(selector) { return node.closestMap ? node.closestMap[selector] || null : null; },
    querySelector(selector) { return (node.queries && node.queries[selector] && node.queries[selector][0]) || null; },
    querySelectorAll(selector) { return (node.queries && node.queries[selector]) || []; },
  });
  const classes = new Set();
  node.classList = {
    toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
    contains(name) { return classes.has(name); },
  };
  return node;
}

function makeWindow(extra = {}) {
  const timers = [];
  const win = makeTarget(Object.assign({
    scrollX: 0, scrollY: 300, timers,
    setTimeout(fn, delay) { timers.push({ fn, delay }); return timers.length; },
    clearTimeout(id) { if (timers[id - 1]) timers[id - 1].cleared = true; },
    runTimers() { timers.splice(0).forEach(timer => { if (!timer.cleared) timer.fn(); }); },
  }, extra));
  for (const name of ['localStorage', 'sessionStorage']) {
    Object.defineProperty(win, name, { get() { throw new Error('storage must not be touched'); } });
  }
  return win;
}

test('counting matches the server: code points for limits, Python isspace for words', () => {
  assert.equal(assist.countChars('a\r\nb'), 3, 'CRLF counts as one line break like the normalized server text');
  assert.equal(assist.countChars('🙂 🙂\n'), 4, 'surrogate pairs count once, like Python len');
  assert.equal(assist.countChars('  甲\r\n\r\n\r\n\r\n乙  ', 'paragraphs'), 4, 'paragraph mode mirrors PlainTextField collapse_blank_lines');
  assert.equal(assist.countWords('甲 乙　丙\x85丁﻿'), 5, 'matches books.utils.count_chars');
  assert.equal(assist.countWords('甲\x1c乙\x1f丙'), 3);
  assert.equal(assist.countWords('🙂 🙂\n'), 2);
  assert.equal(assist.fill('{n} / {max} 字，剩 {left}', { n: 12345, max: 100000, left: 87655 }), '12,345 / 100,000 字，剩 87,655');
  assert.equal(assist.fill('$& {n}', { n: 1 }), '$& 1', 'replacement patterns in copy are literal');
});

test('paragraph normalization trims only Python whitespace at both edges of a long paste', () => {
  const spaces = ' '.repeat(24000);
  const body = '\uFEFF甲' + spaces + '乙';
  const pasted = '\x85\x1c' + body + '\x1f　';
  assert.equal(assist.normalize(pasted, 'paragraphs'), body);
  assert.equal(assist.countChars(pasted, 'paragraphs'), body.length);
  assert.equal(assist.normalize(spaces, 'paragraphs'), '');
});

test('pageshow shares one counter listener and only measures fields still on the page', () => {
  const doc = makeDocument(), win = makeWindow();
  const fields = [makeElement(doc, 'textarea'), makeElement(doc, 'input')];
  const counters = fields.map(field => assist.attachCounter(field, { limit: 8, window: win }));
  doc.querySelectorAll = selector => selector === 'input, textarea' ? fields : [];
  assert.equal(win.listenerCount('pageshow'), 1);
  fields.shift().value = '已移除';
  fields[0].value = '還原的值';
  win.emit(makeEvent('pageshow', win, { persisted: true }));
  assert.deepEqual(counters.map(counter => counter.count()), [0, 4]);
});

test('counter marks near and over states, keeps the draft and announces only transitions', () => {
  const doc = makeDocument();
  const win = makeWindow();
  const field = makeElement(doc, 'textarea', { 'aria-describedby': 'id_body_helptext' });
  const announced = [];
  const counter = assist.attachCounter(field, {
    limit: 10, template: '{n} / {max} 字', nearText: '剩 {left} 字', overText: '超過 {max}', withinText: '已回到上限內',
    announce: text => announced.push(text), document: doc, window: win,
  });
  const element = counter.element;
  assert.equal(field.inserted[0][0], 'afterend');
  assert.equal(field.getAttribute('aria-describedby'), 'id_body_helptext ' + element.id);
  assert.equal(element.textContent, '0 / 10 字');
  field.value = '一二三四五六七八九'; field.emit(makeEvent('input', field));
  assert.equal(element.dataset.state, 'near');
  assert.equal(element.classList.contains('is-near-limit'), true);
  field.value = '一二三四五六七八九十'; field.emit(makeEvent('input', field));
  field.value = '一二三四五六七八九十🙂'; field.emit(makeEvent('input', field));
  assert.equal(element.dataset.state, 'over');
  assert.equal(field.getAttribute('aria-invalid'), 'true');
  assert.equal(field.value, '一二三四五六七八九十🙂', 'over-limit text is never trimmed');
  field.value = '短'; field.emit(makeEvent('input', field));
  assert.equal(field.getAttribute('aria-invalid'), null);
  assert.deepEqual(announced, ['剩 1 字', '超過 10', '已回到上限內']);
  assert.equal(assist.attachCounter(field, { limit: 10 }), counter, 'attaching twice reuses the counter');
});

test('server-marked invalid fields stay invalid after the count drops below the limit', () => {
  const doc = makeDocument();
  const field = makeElement(doc, 'textarea', { 'aria-invalid': 'true' });
  field.value = '超過上限的原稿';
  const counter = assist.attachCounter(field, { limit: 3, document: doc, window: makeWindow() });
  assert.equal(counter.state(), 'over');
  field.value = '短'; field.emit(makeEvent('input', field));
  assert.equal(field.getAttribute('aria-invalid'), 'true');
});

test('counters can stay hidden until the text approaches the limit', () => {
  const doc = makeDocument();
  const field = makeElement(doc, 'textarea');
  const element = makeElement(doc, 'p');
  element.id = 'content-limit';
  assist.attachCounter(field, { limit: 100, element, hideWhenOk: true, document: doc, window: makeWindow() });
  assert.equal(element.hidden, true);
  field.value = 'x'.repeat(95); field.emit(makeEvent('input', field));
  assert.equal(element.hidden, false);
  assert.equal(field.inserted.length, 0, 'a provided element is reused instead of inserting another');
});

test('leave warning attaches only while dirty and is disarmed by the form actually submitting', () => {
  const doc = makeDocument();
  const win = makeWindow({ FormDataEvent: function FormDataEvent() {} });
  const form = makeElement(doc, 'form');
  const body = makeElement(doc, 'textarea');
  body.value = '伺服器回填';
  const guard = assist.guardUnsaved(form, { fields: [body], document: doc, window: win });
  assert.equal(win.listenerCount('beforeunload'), 0, 'clean forms keep the page eligible for bfcache');
  body.value = '伺服器回填，加上新字'; form.emit(makeEvent('input', form));
  assert.equal(guard.isArmed(), true);
  const leave = win.emit(makeEvent('beforeunload', win));
  assert.equal(leave.defaultPrevented, true);
  form.emit(makeEvent('formdata', form));
  assert.equal(win.listenerCount('beforeunload'), 0);
  win.emit(makeEvent('pageshow', win, { persisted: true }));
  assert.equal(guard.isArmed(), true, 'returning with Back re-arms the warning for the restored draft');
  assert.equal(doc.listenerCount('submit'), 0, 'formdata needs no submit listener');
});

test('nonempty mode protects server re-rendered text', () => {
  const doc = makeDocument();
  const win = makeWindow({ FormDataEvent: function FormDataEvent() {} });
  const form = makeElement(doc, 'form');
  const note = makeElement(doc, 'textarea');
  note.value = '請包裝成禮物';
  const guard = assist.guardUnsaved(form, { mode: 'nonempty', fields: [note], document: doc, window: win });
  assert.equal(guard.isArmed(), true);
  note.value = '  '; form.emit(makeEvent('input', form));
  assert.equal(guard.isArmed(), false);
});

test('without formdata support the fallback trusts only submissions nobody cancelled', () => {
  const doc = makeDocument();
  const win = makeWindow();
  const form = makeElement(doc, 'form');
  const body = makeElement(doc, 'textarea');
  const guard = assist.guardUnsaved(form, { fields: [body], document: doc, window: win });
  body.value = '草稿'; form.emit(makeEvent('input', form));
  doc.emit(makeEvent('submit', form, { defaultPrevented: true }));
  assert.equal(guard.isArmed(), true);
  doc.emit(makeEvent('submit', form));
  assert.equal(guard.isArmed(), false);
});

test('submit lock blocks only repeats, never disables buttons and releases on return or timeout', () => {
  const doc = makeDocument();
  const win = makeWindow();
  const form = makeElement(doc, 'form');
  const lock = assist.lockSubmit(form, { document: doc, window: win, timeout: 15000 });
  const cancelled = doc.emit(makeEvent('submit', form, { defaultPrevented: true }));
  assert.equal(cancelled.defaultPrevented, true);
  assert.equal(lock.isLocked(), false, 'a submission cancelled by validation does not lock the form');
  const first = doc.emit(makeEvent('submit', form));
  assert.equal(first.defaultPrevented, false);
  assert.equal(form.getAttribute('aria-busy'), 'true');
  assert.equal(doc.emit(makeEvent('submit', form)).defaultPrevented, true);
  assert.equal(form.getAttribute('disabled'), null);
  win.emit(makeEvent('pageshow', win, { persisted: true }));
  assert.equal(lock.isLocked(), false);
  doc.emit(makeEvent('submit', form));
  assert.equal(win.timers[win.timers.length - 1].delay, 15000);
  win.runTimers();
  assert.equal(lock.isLocked(), false);
  assert.equal(form.getAttribute('aria-busy'), null);
});

test('dialog trap focuses the safe action, cycles Tab, closes on Escape and returns focus', () => {
  const doc = makeDocument();
  const dialog = makeElement(doc, 'div');
  dialog.hidden = true;
  const cancel = makeElement(doc, 'button');
  const confirm = makeElement(doc, 'button');
  dialog.descendants.push(cancel, confirm);
  dialog.queries = { 'button, [href], input, select, textarea, summary, [tabindex]': [cancel, confirm] };
  const trigger = makeElement(doc, 'button');
  let allowClose = true;
  const trap = assist.trapDialog(dialog, { initialFocus: cancel, canClose: () => allowClose, document: doc });
  trigger.focus();
  trap.open();
  assert.equal(dialog.hidden, false);
  assert.equal(doc.activeElement, cancel, 'destructive dialogs start on the safe button');
  confirm.focus();
  const tab = dialog.emit(makeEvent('keydown', dialog, { key: 'Tab' }));
  assert.equal(tab.defaultPrevented, true);
  assert.equal(doc.activeElement, cancel);
  dialog.emit(makeEvent('keydown', dialog, { key: 'Tab', shiftKey: true }));
  assert.equal(doc.activeElement, confirm);
  const outside = makeElement(doc, 'a');
  doc.emit(makeEvent('focusin', outside));
  assert.equal(doc.activeElement, cancel, 'focus cannot wander behind the dialog');
  const otherDialog = makeElement(doc, 'button');
  otherDialog.closestMap = { '[role="dialog"], .dialog-backdrop': {} };
  confirm.focus();
  doc.emit(makeEvent('focusin', otherDialog));
  assert.equal(doc.activeElement, confirm, 'a stacked dialog keeps its own focus');
  allowClose = false;
  dialog.emit(makeEvent('keydown', dialog, { key: 'Escape' }));
  assert.equal(dialog.hidden, false);
  allowClose = true;
  dialog.emit(makeEvent('keydown', dialog, { key: 'Escape', isComposing: true }));
  assert.equal(dialog.hidden, false, 'IME composition keeps the dialog open');
  dialog.emit(makeEvent('keydown', dialog, { key: 'Escape' }));
  assert.equal(dialog.hidden, true);
  assert.equal(doc.activeElement, trigger);
});

test('error summary is focused, revealed inside closed details and not stolen from the user', () => {
  const doc = makeDocument();
  const root = makeElement(doc, 'main');
  const summary = makeElement(doc, 'div');
  const details = makeElement(doc, 'details');
  details.open = false;
  summary.closestMap = { details };
  let scrolled = null;
  summary.scrollIntoView = options => { scrolled = options; };
  root.queries = { '[data-form-errors]': [summary] };
  assert.equal(assist.focusErrorSummary(root, { document: doc }), summary);
  assert.equal(details.open, true);
  assert.equal(summary.getAttribute('tabindex'), '-1');
  assert.equal(doc.activeElement, summary);
  assert.deepEqual(scrolled, { block: 'center' });
  const input = makeElement(doc, 'input');
  input.focus();
  assert.equal(assist.focusErrorSummary(root, { document: doc }), null);
  assert.equal(doc.activeElement, input);
});

test('auto grow defers to CSS field-sizing and otherwise keeps the page scroll position', () => {
  const doc = makeDocument();
  const native = makeElement(doc, 'textarea');
  const win = makeWindow({ CSS: { supports: (prop, value) => prop === 'field-sizing' && value === 'content' } });
  doc.defaultView = win;
  assert.equal(assist.autoGrow(native).native, true);
  assert.equal(native.style.props['field-sizing'], 'content');

  const scriptDoc = makeDocument();
  const scriptWin = makeWindow({ scrollTo(x, y) { this.scrollX = x; this.scrollY = y; } });
  scriptDoc.defaultView = scriptWin;
  const textarea = makeElement(scriptDoc, 'textarea');
  textarea.scrollHeight = 640;
  const grower = assist.autoGrow(textarea);
  assert.equal(grower.native, false);
  assert.equal(textarea.style.height, '640px');
  assert.equal(scriptWin.scrollY, 300);
});

test('enhance wires only marked forms and never touches storage', () => {
  const doc = makeDocument();
  const win = makeWindow({ FormDataEvent: function FormDataEvent() {} });
  const texts = makeElement(doc, 'div');
  texts.dataset = { count: '{n} / {max} 字', near: '剩 {left} 字', over: '超過 {max} 字', within: '回到上限內' };
  doc.byId['form-assist-texts'] = texts;
  const live = makeElement(doc, 'p');
  doc.querySelector = selector => (selector === '[data-form-assist-live]' ? live : null);
  const form = makeElement(doc, 'form', { 'data-unsaved-guard': '', 'data-submit-lock': '' });
  const body = makeElement(doc, 'textarea');
  body.dataset = { charLimit: '1000', charNormalize: 'paragraphs' };
  body.value = '甲\r\n\r\n\r\n乙';
  form.queries = { '[data-char-limit]': [body], 'textarea, input, select': [body] };
  doc.querySelectorAll = selector => (selector === 'form[data-form-assist]' ? [form] : []);
  assist.enhance(doc, win);
  assert.equal(body.formAssistCounter.count(), 4);
  assert.equal(body.formAssistCounter.element.textContent, '4 / 1,000 字');
  body.value = '改過的草稿'; form.emit(makeEvent('input', form));
  assert.equal(win.listenerCount('beforeunload'), 1);
  assert.equal(doc.emit(makeEvent('submit', form)).defaultPrevented, false);
  assert.equal(doc.emit(makeEvent('submit', form)).defaultPrevented, true);
  assist.enhance(doc, win);
  assert.equal(doc.created.filter(node => node.tagName === 'P').length, 1, 'enhancing twice does not duplicate counters');
});

test('enhance protects a re-rendered draft on forms that came back with errors', () => {
  const doc = makeDocument();
  const win = makeWindow({ FormDataEvent: function FormDataEvent() {} });
  const errors = makeElement(doc, 'div');
  const failed = makeElement(doc, 'form', { 'data-unsaved-guard': '' });
  const draft = makeElement(doc, 'textarea');
  draft.value = '送出失敗後保留的原稿';
  failed.queries = { '[data-form-errors]': [errors], 'textarea, input, select': [draft] };
  const fresh = makeElement(doc, 'form', { 'data-unsaved-guard': '' });
  const empty = makeElement(doc, 'textarea');
  empty.value = '舊頁面帶回的初始值';
  fresh.queries = { 'textarea, input, select': [empty] };
  doc.querySelectorAll = selector => (selector === 'form[data-form-assist]' ? [failed, fresh] : []);
  assist.enhance(doc, win);
  assert.equal(win.listenerCount('beforeunload'), 1, 'the unchanged draft after an error is still protected');
  failed.emit(makeEvent('formdata', failed));
  assert.equal(win.listenerCount('beforeunload'), 0, 'an untouched form without errors stays quiet');
});
