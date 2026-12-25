'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { create, mount } = require('../static/js/chapter-publication.js');
const tick = () => new Promise(setImmediate);
function deferred() { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; }
function setup(overrides = {}) {
  const calls = [], errors = [], previews = [];
  const controller = create({
    texts: { failed: '發布失敗', saveFailed: '先儲存', busy: '生成中' },
    flush: async () => true, isBusy: () => false,
    get: async () => ({ chapter: { title: '<script>', content: '原稿' }, expected_token: 'preview-token', can_publish: true }),
    post: async payload => { calls.push(payload); return { published_at: 'now' }; },
    onPreview: value => previews.push(value), onBusy: () => {}, onError: error => errors.push(error), onPublished: () => {},
    ...overrides,
  });
  return { controller, calls, errors, previews };
}
test('publication requires a preview and explicit confirmation and submits its version token', async () => {
  const s = setup();
  assert.equal(await s.controller.publish(true), false);
  await s.controller.open();
  assert.equal(s.calls.length, 0);
  assert.equal(await s.controller.publish(false), false);
  assert.equal(await s.controller.publish(true), true);
  assert.deepEqual(s.calls, [{ expected_token: 'preview-token' }]);
  assert.equal(await s.controller.publish(true), false);
});
test('failed save, active generation and nonpublishable preview block publication', async () => {
  for (const overrides of [{ flush: async () => false }, { isBusy: () => true }, { get: async () => ({ can_publish: false }) }]) {
    const s = setup(overrides);
    await s.controller.open();
    assert.equal(await s.controller.publish(true), false);
    assert.equal(s.calls.length, 0);
  }
});
test('publication waits for latest edits and deduplicates double submit; closing cannot abandon submitted POST', async () => {
  const wait = deferred(); let n = 0;
  const s = setup({ flush: () => ++n === 1 ? Promise.resolve(true) : wait.promise });
  await s.controller.open();
  const first = s.controller.publish(true);
  assert.equal(await s.controller.publish(true), false);
  assert.equal(s.controller.close(), false);
  await tick(); assert.equal(s.calls.length, 0);
  wait.resolve(true); assert.equal(await first, true);
  assert.equal(s.calls.length, 1);
});
test('stale preview conflicts require a new preview and never retry automatically', async () => {
  let n = 0;
  const s = setup({ post: async () => { n++; throw new Error('草稿已更新'); } });
  await s.controller.open();
  assert.equal(await s.controller.publish(true), false);
  assert.equal(await s.controller.publish(true), false);
  assert.equal(n, 1); assert.deepEqual(s.errors, ['草稿已更新']);
});
test('a late GET cannot reopen or overwrite a newer preview', async () => {
  const wait = deferred(); let n = 0;
  const s = setup({ get: () => ++n === 1 ? wait.promise : Promise.resolve({ chapter: { title: 'new' }, can_publish: true }) });
  const first = s.controller.open(); await tick();
  await s.controller.open();
  wait.resolve({ chapter: { title: 'old' }, can_publish: true });
  assert.equal(await first, false); assert.equal(s.previews.at(-1).chapter.title, 'new');
  s.controller.close(); assert.equal(await s.controller.publish(true), false);
});
test('scheduling needs a preview, confirmation and a time, then posts the schedule action with the preview token', async () => {
  const s = setup();
  assert.equal(await s.controller.schedule(true, '2030-01-01T09:00'), false);
  await s.controller.open();
  assert.equal(await s.controller.schedule(false, '2030-01-01T09:00'), false);
  assert.equal(await s.controller.schedule(true, ''), false);
  assert.equal(await s.controller.schedule(true, '2030-01-01T09:00'), true);
  assert.deepEqual(s.calls, [{ action: 'schedule', expected_token: 'preview-token', publish_at: '2030-01-01T09:00' }]);
});
test('cancelling a schedule posts the cancel action without a preview and reports the server state', async () => {
  const s = setup({ post: async payload => { s.calls.push(payload); return { scheduled_publish_at: null }; } });
  assert.equal(await s.controller.cancelSchedule(), true);
  assert.deepEqual(s.calls, [{ action: 'cancel_schedule' }]);
});
test('a failed schedule keeps the preview closed state consistent and surfaces the message', async () => {
  const s = setup({ post: async () => { throw new Error('排程時間無效'); } });
  await s.controller.open();
  assert.equal(await s.controller.schedule(true, '2000-01-01T09:00'), false);
  assert.deepEqual(s.errors, ['排程時間無效']);
});

/* mount() 的對話框行為：完成的發布／排程要讓作者一眼看出已完成。 */
function mountDialog({ chapter = {}, post } = {}) {
  const focusin = [], doc = { activeElement: null, addEventListener(type, fn) { if (type === 'focusin') focusin.push(fn); } };
  function control() {
    const handlers = {};
    return {
      hidden: false, disabled: false, checked: false, value: '', textContent: '', dataset: {}, attributes: {},
      addEventListener(type, fn) { (handlers[type] = handlers[type] || []).push(fn); },
      dispatch(type, event = {}) {
        for (const fn of handlers[type] || []) fn({ target: this, preventDefault() {}, stopPropagation() {}, ...event });
      },
      setAttribute(name, value) { this.attributes[name] = String(value); },
      hasAttribute(name) { return Object.hasOwn(this.attributes, name); },
      focus() { doc.activeElement = this; },
    };
  }
  const parts = {
    '[data-publication-confirm]': control(), '[data-publication-submit]': control(),
    '[data-publication-status]': control(), '[data-publication-title]': control(),
    '[data-publication-content]': control(), '[data-publication-schedule-at]': control(),
    '[data-publication-schedule]': control(), '[data-publication-cancel-schedule]': control(),
    '[data-publication-scheduled]': control(), '[data-publication-close]': control(),
  };
  parts['[data-publication-close]'].attributes['data-publication-close'] = '';
  // 對話框裡可以聚焦的控制項，順序與模板相同；選擇器只需分辨 hidden 是否排除在外。
  const tabbable = ['close', 'confirm', 'submit', 'schedule-at', 'schedule', 'cancel-schedule']
    .map(name => parts['[data-publication-' + name + ']']);
  const dialog = Object.assign(control(), {
    hidden: true, ownerDocument: doc, querySelector: selector => parts[selector] || null,
    querySelectorAll: selector => tabbable.filter(part => !part.disabled && !(part.hidden && selector.includes(':not([hidden])'))),
    contains: target => target === dialog || Object.values(parts).includes(target),
  });
  Object.assign(dialog.dataset, {
    loading: '載入中', failed: '發布失敗', saveFailed: '先儲存', busy: '生成中', empty: '沒有內容',
    success: '已發布此版本', unchanged: '此稿件已發布', ready: '確認發布', submitting: '正在發布',
    scheduled: '已排程於 {at}', scheduleCancelled: '已取消排程',
  });
  const trigger = control(), reports = [], posts = [];
  const report = kind => (data, message) => reports.push({ kind, message, dialogHidden: dialog.hidden, focusOnTrigger: doc.activeElement === trigger });
  mount(dialog, trigger, {
    flush: async () => true, isBusy: () => false,
    get: async () => ({
      chapter: { id: 7, title: '章名', content: '正文', status: 'done', has_unpublished_changes: true,
        scheduled_publish_at: null, schedule_note: '', ...chapter },
      expected_token: 'preview-token', can_publish: true,
    }),
    post: async payload => { posts.push(payload); return post(payload); },
    onPublished: report('published'), onScheduled: report('scheduled'),
  });
  return {
    dialog, trigger, reports, posts, doc, part: name => parts['[data-publication-' + name + ']'],
    async open() { trigger.dispatch('click'); await tick(); },
    press(shiftKey = false) {
      let handled = false;
      dialog.dispatch('keydown', { key: 'Tab', shiftKey, preventDefault() { handled = true; } });
      return handled;
    },
    focusOutside(target) { doc.activeElement = target; focusin.forEach(fn => fn({ target })); },
    confirm() { parts['[data-publication-confirm]'].checked = true; parts['[data-publication-confirm]'].dispatch('change'); },
  };
}
const published = (extra = {}) => ({ chapter_id: 7, published_at: '2026-11-06T15:00:00+08:00', unchanged: false, scheduled_publish_at: null, schedule_note: '', ...extra });

test('a confirmed publication closes the dialog and returns focus before the page reports success', async () => {
  const s = mountDialog({ post: () => published() });
  await s.open();
  assert.equal(s.dialog.hidden, false);
  s.confirm();
  s.part('submit').dispatch('click');
  await tick();
  assert.deepEqual(s.posts, [{ expected_token: 'preview-token' }]);
  assert.equal(s.dialog.hidden, true, 'a finished publication must not leave the dialog looking unsubmitted');
  assert.equal(s.doc.activeElement, s.trigger);
  assert.deepEqual(s.reports, [{ kind: 'published', message: '已發布此版本', dialogHidden: true, focusOnTrigger: true }]);
});

test('republishing an unchanged draft reports that it was already published', async () => {
  const s = mountDialog({ chapter: { has_unpublished_changes: false }, post: () => published({ unchanged: true }) });
  await s.open();
  s.confirm();
  s.part('submit').dispatch('click');
  await tick();
  assert.equal(s.dialog.hidden, true);
  assert.deepEqual(s.reports.map(r => r.message), ['此稿件已發布']);
});

test('a rejected publication keeps the dialog open with the server message and reports nothing', async () => {
  const s = mountDialog({ post: () => { throw new Error('草稿已更新，請重新預覽'); } });
  await s.open();
  s.confirm();
  s.part('submit').dispatch('click');
  await tick();
  assert.equal(s.dialog.hidden, false);
  assert.equal(s.part('status').textContent, '草稿已更新，請重新預覽');
  assert.deepEqual(s.reports, []);
});

test('a confirmed schedule closes the dialog and reports the scheduled time', async () => {
  const s = mountDialog({ post: () => ({ chapter_id: 7, scheduled_publish_at: '2030-01-01T09:00:00+08:00', schedule_note: '' }) });
  await s.open();
  s.confirm();
  s.part('schedule-at').value = '2030-01-01T09:00';
  s.part('schedule-at').dispatch('input');
  s.part('schedule').dispatch('click');
  await tick();
  assert.deepEqual(s.posts, [{ action: 'schedule', expected_token: 'preview-token', publish_at: '2030-01-01T09:00' }]);
  assert.equal(s.dialog.hidden, true);
  assert.equal(s.reports.length, 1);
  assert.equal(s.reports[0].kind, 'scheduled');
  assert.match(s.reports[0].message, /^已排程於 \S/);
  assert.equal(s.reports[0].dialogHidden, true);
});

test('cancelling a schedule keeps the dialog open so the author can publish or reschedule', async () => {
  const s = mountDialog({ chapter: { scheduled_publish_at: '2030-01-01T09:00:00+08:00' },
    post: () => ({ chapter_id: 7, scheduled_publish_at: null, schedule_note: '' }) });
  await s.open();
  assert.equal(s.part('cancel-schedule').hidden, false);
  s.part('cancel-schedule').dispatch('click');
  await tick();
  assert.deepEqual(s.posts, [{ action: 'cancel_schedule' }]);
  assert.equal(s.dialog.hidden, false);
  assert.deepEqual(s.reports, [{ kind: 'scheduled', message: '已取消排程', dialogHidden: false, focusOnTrigger: false }]);
});

test('Tab stays inside the dialog although the cancel-schedule button is hidden', async () => {
  const s = mountDialog({ post: () => published() });
  await s.open();
  assert.equal(s.part('cancel-schedule').hidden, true);
  s.confirm();
  s.part('schedule-at').value = '2030-01-01T09:00';
  s.part('schedule-at').dispatch('input');
  s.part('close').focus();
  assert.equal(s.press(true), true);
  assert.equal(s.doc.activeElement, s.part('schedule'), 'Shift+Tab goes to the last visible control');
  assert.equal(s.press(), true);
  assert.equal(s.doc.activeElement, s.part('close'));
});

test('Tab walks through the date parts first, and focus that leaves the dialog comes back', async () => {
  const s = mountDialog({ post: () => published() });
  await s.open();
  s.part('schedule-at').focus();
  assert.equal(s.press(), false, 'the browser still has to step through year, month and day');
  s.focusOutside({ closest: () => null });
  assert.equal(s.doc.activeElement, s.part('close'));
  const other = { closest: () => ({}) };
  s.focusOutside(other);
  assert.equal(s.doc.activeElement, other, 'another dialog on top keeps its focus');
  s.part('close').dispatch('click', { target: s.part('close') });
  s.dialog.dispatch('click');
  assert.equal(s.dialog.hidden, true);
  const page = { closest: () => null };
  s.focusOutside(page);
  assert.equal(s.doc.activeElement, page, 'a closed dialog does not hold the focus');
});
