/* 參考範文頁的自動儲存：已存在的範文一改就排入儲存，頂列顯示和工作台相同的儲存狀態。
   新增與刪除仍用按鈕送出。離開頁面、送出其他表單前先送出排程中的修改；存不進去就留在頁面並提示。
   同一篇的寫入依序送出，較慢的舊請求不會蓋掉新值；伺服器回報的錯誤顯示在該篇卡片裡，原稿留在欄位中。 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(require('./http.js'), require('./autosave.js'));
  } else {
    var samples = factory(root.Texere.http, root.Texere.autosave);
    root.Texere.samples = samples;
    if (root.document) samples.autoMount(root.document, root);
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function (http, autosave) {
  'use strict';

  function fieldValues(form) {
    var active = form.querySelector('[name="is_active"]');
    return {
      title: form.querySelector('[name="title"]').value,
      focus: form.querySelector('[name="focus"]').value,
      content: form.querySelector('[name="content"]').value,
      is_active: !!(active && active.checked),
    };
  }

  function setText(element, value) {
    if (element && typeof value === 'string' && element.textContent !== value) element.textContent = value;
  }

  /* options 供測試注入：request（http client 形式）、setTimeout／clearTimeout（自動儲存的延遲）。 */
  function mount(doc, win, options) {
    options = options || {};
    var forms = Array.prototype.slice.call(doc.querySelectorAll('form[data-sample-autosave]'));
    if (!forms.length) return null;
    var page = doc.querySelector('[data-save-error]');
    var fallbackError = (page && page.getAttribute('data-save-error')) || '';
    var budget = doc.querySelector('[data-samples-budget]');
    var status = doc.getElementById('workspace-save-status');
    var bar = status && status.parentElement;
    var retry = doc.getElementById('workspace-save-retry');
    var readyText = status ? status.textContent : '';
    var tokenField = forms[0].querySelector('input[name="csrfmiddlewaretoken"]');
    var send = options.request || http.createClient({ csrf: tokenField ? tokenField.value : '' });

    var cards = new Map();
    var conflicts = new Set();
    var state = { queued: 0, pending: 0, failed: 0 };
    var touched = false;
    function showState(next) {
      state = next;
      if (!status) return;
      if (next.queued || next.pending || next.failed) touched = true;
      var name = next.failed ? 'failed' : next.pending ? 'saving' : next.queued ? 'pending' : touched ? 'saved' : 'ready';
      var texts = { ready: readyText, pending: bar.getAttribute('data-text-pending'),
        saving: bar.getAttribute('data-text-saving'), saved: bar.getAttribute('data-text-saved'),
        failed: bar.getAttribute('data-text-failed') };
      // 只在文字真的改變時寫入，避免螢幕報讀器在每次按鍵重複播報同一句。
      setText(status, texts[name] || readyText);
      bar.setAttribute('data-save-state', name);
      // 衝突的原稿留在欄位裡，只有其他暫時性失敗仍需提供重試。
      if (retry) retry.hidden = next.failed <= conflicts.size;
    }

    // 等前一筆回應解讀完才取得版本，連續輸入排隊時不會帶著第一筆的舊版本送出。
    function write(method, url, fields) {
      var card = cards.get(url);
      if (conflicts.has(url)) return { ok: false };
      var payload = Object.assign({}, fields, { expected_version: card.version.value });
      return send(method, url, payload).then(function (response) {
        return response.redirected ? { ok: false, data: {} } : http.readJSON(response);
      }).then(function (result) {
        var data = result.data;
        if (!result.ok || typeof data.label !== 'string' || typeof data.version !== 'string' || !data.version) {
          if (result.status === 409 && data.error && data.error.code === 'conflict') conflicts.add(url);
          card.showError(http.errorOf(result, fallbackError));
          return { ok: false };
        }
        card.version.value = data.version;
        card.showError('');
        card.update(data);
        if (typeof data.budget === 'string') setText(budget, data.budget);
        return { ok: true };
      });
    }

    var saves = autosave.createCoordinator(autosave.inOrder(write), {
      onStateChange: showState,
      setTimeout: options.setTimeout,
      clearTimeout: options.clearTimeout,
    });

    forms.forEach(function (form) {
      var url = form.getAttribute('data-sample-autosave');
      var article = form.closest('article') || form;
      var error = form.querySelector('[data-sample-error]');
      var saveButton = form.querySelector('[data-sample-save]');
      if (saveButton) saveButton.hidden = true;
      cards.set(url, {
        version: form.querySelector('input[name="expected_version"]'),
        showError: function (message) {
          if (!error) return;
          setText(error, message);
          error.hidden = !message;
        },
        update: function (data) {
          setText(article.querySelector('[data-sample-label]'), data.label);
          setText(article.querySelector('[data-sample-chars]'), data.chars);
          setText(article.querySelector('[data-sample-updated]'), data.updated_at);
          var inactive = article.querySelector('[data-sample-inactive]');
          if (inactive) inactive.hidden = !!data.is_active;
        },
      });
      function save() {
        return saves.request('PATCH', url, fieldValues(form)).catch(function () {});
      }
      function schedule() { if (!conflicts.has(url)) saves.debounce(url, save); }
      form.addEventListener('input', schedule);
      form.addEventListener('change', schedule);
      // 在欄位按 Enter 會送出表單：改成立即儲存，不重新載入頁面。
      form.addEventListener('submit', function (event) {
        event.preventDefault();
        saves.flush().catch(function () {});
      });
    });

    function unsaved() { return !!(state.queued || state.pending || state.failed); }
    function flushThen(next) {
      saves.flush().then(function (saved) { if (saved) next(); }).catch(function () {});
    }

    win.addEventListener('beforeunload', function (event) {
      if (!unsaved()) return undefined;
      event.preventDefault();
      event.returnValue = '';
      return '';
    });
    doc.addEventListener('click', function (event) {
      if (event.defaultPrevented || !unsaved() || event.ctrlKey || event.metaKey
          || event.shiftKey || event.altKey || event.button > 0) return;
      var link = event.target && event.target.closest ? event.target.closest('a[href]') : null;
      if (!link || link.hasAttribute('download') || link.getAttribute('target') === '_blank') return;
      var href = link.getAttribute('href');
      if (!href || href.charAt(0) === '#') return;
      event.preventDefault();
      flushThen(function () { win.location.href = href; });
    });
    // 新增範文、刪除確認等 POST 表單：先存好排程中的修改再送出。在捕獲階段攔下，
    // form-assist 的重複送出鎖才不會先鎖住表單。
    doc.addEventListener('submit', function (event) {
      var form = event.target;
      if (event.defaultPrevented || !unsaved() || !form || form.hasAttribute('data-sample-autosave')
          || String(form.getAttribute('method') || '').toLowerCase() !== 'post') return;
      event.preventDefault();
      flushThen(function () { form.submit(); });
    }, true);
    // Ctrl／Cmd+S：攔下瀏覽器的另存網頁，立即送出所有待存修改；組字中不觸發。
    doc.addEventListener('keydown', function (event) {
      if (event.isComposing || event.keyCode === 229 || event.altKey || event.shiftKey) return;
      if (!(event.ctrlKey || event.metaKey) || String(event.key).toLowerCase() !== 's') return;
      event.preventDefault();
      saves.flush().catch(function () {});
    });
    // 切到背景或關閉分頁前先送出排程中的修改；行動版 Safari 不一定觸發 beforeunload。
    function flushInBackground() { if (unsaved()) saves.flush().catch(function () {}); }
    doc.addEventListener('visibilitychange', function () {
      if (doc.visibilityState === 'hidden') flushInBackground();
    });
    win.addEventListener('pagehide', flushInBackground);
    if (retry) retry.addEventListener('click', function () {
      retry.disabled = true;
      saves.flush().catch(function () {}).then(function () { retry.disabled = false; });
    });

    return { flush: saves.flush, state: function () { return state; } };
  }

  function autoMount(doc, win) {
    function run() { mount(doc, win); }
    if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', run, { once: true });
    else run();
  }

  return { mount: mount, autoMount: autoMount, fieldValues: fieldValues };
});
