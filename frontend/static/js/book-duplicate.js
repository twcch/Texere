/* 複製整本的確認視窗：我的書櫃與工作台共用。
   複製成功直接打開副本；失敗留在視窗裡說明，原作維持原樣。 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./http.js'));
  else (root.Texere = root.Texere || {}).bookDuplicate = factory(root.Texere.http);
})(typeof globalThis !== 'undefined' ? globalThis : this, function (http) {
  'use strict';

  /* options：document、window；send(trigger) 送出複製請求。
     工作台另外給 blocked()（現在不能複製的原因）、prepare()（先完成自動儲存，回傳失敗原因）與 onBusy。 */
  function mount(dialog, options) {
    var doc = options.document;
    var panel = dialog.querySelector('[role="dialog"]');
    var confirm = dialog.querySelector('[data-duplicate-confirm]');
    var cancel = dialog.querySelector('[data-duplicate-cancel]');
    var error = dialog.querySelector('[data-duplicate-error]');
    var label = confirm.textContent;
    var trigger = null;
    var busy = false;

    function open(button, title) {
      if (busy) return;
      trigger = button;
      doc.getElementById('book-duplicate-body').textContent =
        dialog.dataset.bodyText.replace(/\{title\}/g, function () { return title; });
      error.hidden = true;
      dialog.hidden = false;
      cancel.focus();
    }
    function close() {
      if (busy) return;
      dialog.hidden = true;
      if (trigger) trigger.focus();
      trigger = null;
    }
    function setBusy(value) {
      busy = value;
      confirm.disabled = cancel.disabled = value;
      if (options.onBusy) options.onBusy(value);
      confirm.textContent = value ? dialog.dataset.busyText : label;
      panel.setAttribute('aria-busy', String(value));
      if (value) panel.focus();
    }
    function showError(message) {
      error.textContent = message;
      error.hidden = false;
    }
    function fail(message) {
      showError(message);
      setBusy(false);
      confirm.focus();
    }
    function send() {
      return options.send(trigger).then(http.readJSON).then(function (result) {
        if (!result.ok || !result.data.url) { fail(http.errorOf(result, dialog.dataset.errorText)); return; }
        options.window.location.href = result.data.url;
      });
    }

    dialog.addEventListener('click', function (event) {
      if (event.target === dialog || event.target === cancel) close();
    });
    doc.addEventListener('keydown', function (event) {
      if (dialog.hidden || !dialog.contains(event.target)) return;
      if (event.key === 'Escape') { event.preventDefault(); close(); }
      if (event.key === 'Tab') {
        event.preventDefault();
        if (busy) panel.focus();
        else (doc.activeElement === cancel ? confirm : cancel).focus();
      }
    });
    confirm.addEventListener('click', function () {
      if (!trigger || busy) return;
      var reason = options.blocked ? options.blocked() : '';
      if (reason) { showError(reason); return; }
      setBusy(true);
      error.hidden = true;
      (options.prepare ? options.prepare().then(function (failure) {
        return failure ? fail(failure) : send();
      }) : send()).catch(function () { fail(dialog.dataset.errorText); });
    });
    return { open: open };
  }
  return { mount: mount };
});
