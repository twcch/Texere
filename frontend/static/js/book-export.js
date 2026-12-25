/* 匯出稿件下拉面板：放在工作台「瀏覽全文」分頁的目錄上方。
   以 fetch 取得檔案再下載，錯誤留在面板裡，不把使用者帶到 JSON 錯誤頁，也不觸發離頁提醒。
   工作台另設 Texere.bookExport.prepare，下載前先完成自動儲存並確認沒有生成中的章節。 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory(root, require('./http.js'));
  else {
    var bookExport = factory(root, root.Texere.http);
    root.Texere.bookExport = bookExport;
    if (root.document) bookExport.autoMount(root.document);
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function (root, http) {
  'use strict';
  var readJSON = http.readJSON;
  var errorOf = http.errorOf;

  /* options.prepare(form) 回傳（或以 Promise 回傳）錯誤訊息時停止下載；空值表示可以下載。
     options.request 是 http.createClient 形式的 client，options.window 提供 URL；測試時可注入。 */
  function mount(form, options) {
    options = options || {};
    var doc = form.ownerDocument;
    var win = options.window || doc.defaultView || root;
    var request = options.request || http.createClient();
    var button = form.querySelector('[data-export-submit]');
    var error = form.querySelector('[data-export-error]');
    var format = form.querySelector('select[name="format"]');
    var disclosure = form.closest('[data-export-disclosure]');
    var trigger = disclosure && disclosure.querySelector('summary');
    var label = button.textContent;
    var busy = false;

    function closeExport(restoreFocus) {
      if (!disclosure) return;
      disclosure.open = false;
      if (restoreFocus && trigger) trigger.focus();
    }
    if (disclosure) {
      doc.addEventListener('click', function (event) {
        if (disclosure.open && !disclosure.contains(event.target)) closeExport(false);
      });
      disclosure.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && disclosure.open) {
          event.preventDefault();
          event.stopPropagation();
          closeExport(true);
        }
      });
      disclosure.addEventListener('focusout', function (event) {
        if (event.relatedTarget && !disclosure.contains(event.relatedTarget)) closeExport(false);
      });
    }
    function fail(message) {
      error.textContent = message;
      error.hidden = false;
      if (disclosure) disclosure.open = true;
    }
    function download(fileFormat) {
      return request('GET', form.getAttribute('action') + '?format=' + encodeURIComponent(fileFormat)).then(function (response) {
        if (!response.ok || response.redirected) {
          return readJSON(response).then(function (result) { fail(errorOf(result, form.dataset.errorText)); });
        }
        var disposition = response.headers.get('Content-Disposition') || '';
        if (!/^attachment\b/i.test(disposition)) { fail(form.dataset.errorText); return; }
        var encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
        var plain = disposition.match(/filename="([^"\r\n]+)"/i);
        var filename = encoded ? decodeURIComponent(encoded[1]) : plain ? plain[1] : 'manuscript.' + fileFormat;
        return response.blob().then(function (blob) {
          var url = win.URL.createObjectURL(blob);
          var link = doc.createElement('a');
          link.href = url;
          link.download = filename;
          link.hidden = true;
          form.appendChild(link);
          try {
            link.click();
          } finally {
            link.remove();
            setTimeout(function () { win.URL.revokeObjectURL(url); }, 1000);
          }
          closeExport(disclosure && disclosure.contains(doc.activeElement));
        });
      });
    }
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      if (busy) return;
      error.hidden = true;
      var prepared;
      try {
        prepared = options.prepare ? options.prepare(form) : '';
      } catch (ignored) {
        fail(form.dataset.errorText);
        return;
      }
      // 同步回傳的訊息（例如此分頁正在生成）直接顯示，不進入準備中狀態，也不送出請求。
      if (typeof prepared === 'string' && prepared) { fail(prepared); return; }
      busy = true;
      // 停用目前聚焦的控制項會讓焦點落到 body；先留在可操作的匯出入口。
      if (trigger && disclosure.contains(doc.activeElement)) trigger.focus();
      button.disabled = format.disabled = true;
      button.textContent = form.dataset.busyText;
      var fileFormat = format.value;
      Promise.resolve(prepared).then(function (problem) {
        if (problem) { fail(problem); return; }
        return download(fileFormat);
      }).catch(function () { fail(form.dataset.errorText); }).then(function () {
        busy = false;
        button.disabled = format.disabled = false;
        button.textContent = label;
      });
    });
  }

  var api = { mount: mount, autoMount: autoMount, prepare: null };

  function autoMount(doc) {
    function run() {
      doc.querySelectorAll('[data-book-export]').forEach(function (form) {
        mount(form, { prepare: function (target) { return api.prepare ? api.prepare(target) : ''; } });
      });
    }
    if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', run, { once: true });
    else run();
  }

  return api;
});
