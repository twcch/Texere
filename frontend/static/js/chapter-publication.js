/* 發布預覽與明確確認；請求不進自動儲存重試佇列。 */
(function (root, factory) {
  'use strict';
  var publication = factory();
  if (typeof module === 'object' && module.exports) module.exports = publication;
  else (root.Texere = root.Texere || {}).chapterPublication = publication;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  function create(options) {
    var preview = null, active = false, busy = false, ticket = 0;
    function ready() {
      return options.flush().then(function (saved) {
        if (!saved) throw new Error(options.texts.saveFailed);
        if (options.isBusy()) throw new Error(options.texts.busy);
      });
    }
    function open() {
      if (busy) return Promise.resolve(false);
      active = true; preview = null;
      var current = ++ticket;
      options.onPreview(null); options.onBusy(true);
      return ready().then(options.get).then(function (data) {
        if (!active || current !== ticket) return false;
        preview = data;
        options.onPreview(data);
        return true;
      }).catch(function (error) {
        if (active && current === ticket) options.onError(error.message || options.texts.failed);
        return false;
      }).finally(function () { if (active && current === ticket) options.onBusy(false); });
    }
    function publish(confirmed) {
      if (!active || busy || !confirmed || !preview || !preview.can_publish) return Promise.resolve(false);
      var selected = preview;
      busy = true; options.onBusy(true);
      return ready().then(function () { return options.post({ expected_token: selected.expected_token }); })
        .then(function (data) { preview = null; options.onPublished(data); return true; })
        .catch(function (error) {
          preview = null; options.onPreview(null);
          options.onError(error.message || options.texts.failed);
          return false;
        }).finally(function () { busy = false; options.onBusy(false); });
    }
    function schedule(confirmed, publishAt) {
      if (!active || busy || !confirmed || !preview || !preview.can_publish || !publishAt) return Promise.resolve(false);
      var selected = preview;
      busy = true; options.onBusy(true);
      return ready().then(function () {
        return options.post({ action: 'schedule', expected_token: selected.expected_token, publish_at: publishAt });
      }).then(function (data) {
        if (options.onScheduled) options.onScheduled(data);
        return true;
      }).catch(function (error) {
        options.onError(error.message || options.texts.failed);
        return false;
      }).finally(function () { busy = false; options.onBusy(false); });
    }
    function cancelSchedule() {
      if (busy) return Promise.resolve(false);
      busy = true; options.onBusy(true);
      return options.post({ action: 'cancel_schedule' }).then(function (data) {
        if (options.onScheduled) options.onScheduled(data);
        return true;
      }).catch(function (error) {
        options.onError(error.message || options.texts.failed);
        return false;
      }).finally(function () { busy = false; options.onBusy(false); });
    }
    function close() {
      if (busy) return false;
      active = false; preview = null; ++ticket;
      return true;
    }
    return { open: open, publish: publish, schedule: schedule, cancelSchedule: cancelSchedule, close: close };
  }
  function mount(dialog, button, options) {
    var doc = dialog.ownerDocument;
    var confirm = dialog.querySelector('[data-publication-confirm]');
    var submit = dialog.querySelector('[data-publication-submit]');
    var status = dialog.querySelector('[data-publication-status]');
    var title = dialog.querySelector('[data-publication-title]');
    var content = dialog.querySelector('[data-publication-content]');
    var scheduleAt = dialog.querySelector('[data-publication-schedule-at]');
    var scheduleButton = dialog.querySelector('[data-publication-schedule]');
    var cancelButton = dialog.querySelector('[data-publication-cancel-schedule]');
    var scheduleState = dialog.querySelector('[data-publication-scheduled]');
    var canPublish = false, loading = false;
    var completed = null;   // 成功的發布／排程結果；請求結束後才交給頁面
    function formatAt(value) {
      var date = new Date(value);
      return isNaN(date.getTime()) ? String(value) : date.toLocaleString();
    }
    function renderSchedule(data) {
      if (!scheduleState) return;
      var at = data && data.scheduled_publish_at;
      scheduleState.textContent = at ? (dialog.dataset.scheduled || '{at}').replace('{at}', formatAt(at)) : '';
      scheduleState.hidden = !at;
      if (cancelButton) cancelButton.hidden = !at;
      if (data && data.schedule_note && dialog.dataset['scheduleNote' + data.schedule_note.charAt(0).toUpperCase() + data.schedule_note.slice(1)]) {
        status.textContent = dialog.dataset['scheduleNote' + data.schedule_note.charAt(0).toUpperCase() + data.schedule_note.slice(1)];
      }
    }
    function sync() {
      confirm.disabled = loading || !canPublish;
      submit.disabled = loading || !canPublish || !confirm.checked;
      if (scheduleButton) scheduleButton.disabled = loading || !canPublish || !confirm.checked || !(scheduleAt && scheduleAt.value);
      if (scheduleAt) scheduleAt.disabled = loading || !canPublish;
      if (cancelButton) cancelButton.disabled = loading;
    }
    var controller = create(Object.assign({}, options, {
      texts: dialog.dataset,
      onPreview: function (data) {
        confirm.checked = false; canPublish = !!(data && data.can_publish);
        title.textContent = data ? data.chapter.title : '';
        content.textContent = data ? data.chapter.content : '';
        if (data) status.textContent = !data.can_publish
          ? (data.chapter.status === 'generating' ? dialog.dataset.busy : dialog.dataset.empty)
          : (data.chapter.has_unpublished_changes ? '' : dialog.dataset.unchanged);
        if (data) renderSchedule(data.chapter);
        sync();
      },
      onScheduled: function (data) {
        renderSchedule(data);
        var message = data && data.scheduled_publish_at
          ? (dialog.dataset.scheduled || '').replace('{at}', formatAt(data.scheduled_publish_at))
          : (dialog.dataset.scheduleCancelled || '');
        status.textContent = message;
        completed = { report: options.onScheduled, data: data, message: message };
      },
      onBusy: function (value) {
        loading = value; dialog.setAttribute('aria-busy', String(value));
        if (value) status.textContent = dialog.dataset.loading;
        submit.textContent = value ? dialog.dataset.submitting : dialog.dataset.ready;
        sync();
      },
      onError: function (message) { status.textContent = message; },
      onPublished: function (data) {
        canPublish = false; confirm.checked = false; sync();
        var message = data.unchanged ? dialog.dataset.unchanged : dialog.dataset.success;
        status.textContent = message;
        renderSchedule(data);
        completed = { report: options.onPublished, data: data, message: message };
      },
    }));
    /* 發布或排程完成就關閉對話框、焦點回到觸發鈕，再把結果交給頁面顯示；
       若留在原地，只有頂端一行字改變，作者會以為還沒送出。頁面在對話框關閉後才更新，狀態列不會被遮住或漏讀。
       取消排程留在對話框，方便接著發布或重新排程。 */
    function settle(closeDialog) {
      return function (done) {
        if (!done || !completed) return;
        var result = completed; completed = null;
        if (closeDialog) close();
        if (result.report) result.report(result.data, result.message);
      };
    }
    /* 沒有排程時「取消排程」是隱藏的，算進圈限會讓 Tab 走出對話框、Shift+Tab 停在原地。 */
    function focusable() {
      return Array.from(dialog.querySelectorAll('button:not([disabled]):not([hidden]), input:not([disabled])'));
    }
    button.addEventListener('click', function () {
      dialog.hidden = false;
      dialog.querySelector('[data-publication-close]').focus();
      controller.open();
    });
    function close() { if (controller.close()) { dialog.hidden = true; button.focus(); } }
    dialog.addEventListener('click', function (event) {
      if (event.target === dialog || event.target.hasAttribute('data-publication-close')) close();
    });
    dialog.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
      if (event.key !== 'Tab') return;
      var controls = focusable(), first = controls[0], last = controls[controls.length - 1];
      if (event.shiftKey && doc.activeElement === first) { event.preventDefault(); last.focus(); }
      // 日期欄位裡還有年、月、日等子欄位，Tab 先交給瀏覽器；真的走出對話框時由下面的 focusin 帶回來。
      else if (!event.shiftKey && doc.activeElement === last && last !== scheduleAt) { event.preventDefault(); first.focus(); }
    });
    doc.addEventListener('focusin', function (event) {
      if (dialog.hidden || dialog.contains(event.target)) return;
      // 另一個對話框疊在上方時不搶焦點，與 form-assist 的圈限相同。
      var other = event.target && event.target.closest && event.target.closest('[role="dialog"], .dialog-backdrop');
      if (!other) focusable()[0].focus();
    });
    confirm.addEventListener('change', sync);
    submit.addEventListener('click', function () { controller.publish(confirm.checked).then(settle(true)); });
    if (scheduleAt) scheduleAt.addEventListener('input', sync);
    if (scheduleButton) scheduleButton.addEventListener('click', function () {
      controller.schedule(confirm.checked, scheduleAt ? scheduleAt.value : '').then(settle(true));
    });
    if (cancelButton) cancelButton.addEventListener('click', function () { controller.cancelSchedule().then(settle(false)); });
    return controller;
  }
  return { create: create, mount: mount };
});
