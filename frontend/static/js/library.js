/* 綴章 — 我的書櫃：複製小說本與拖動排序。

   排序只影響作者自己的書櫃，不動公開書櫃。存檔失敗時把畫面搬回原本的順序，
   不留一個「看起來排好了、其實沒存到」的畫面。 */
(function () {
  'use strict';

  var list = document.querySelector('[data-book-list]');
  if (!list) return;

  var ITEM = '[data-book-item]';
  var hint = document.querySelector('[data-book-order-hint]');
  var csrfInput = document.querySelector('input[name="csrfmiddlewaretoken"]');
  var saving = false;
  var api = window.Texere.http.createClient({
    csrf: function () { return csrfInput ? csrfInput.value : ''; },
  });
  var readJSON = window.Texere.http.readJSON;
  var errorOf = window.Texere.http.errorOf;

  /* 複製完成後直接打開副本；失敗留在確認視窗，書櫃仍保留原樣。 */
  (function () {
    var dialog = document.getElementById('book-duplicate-dialog');
    if (!dialog) return;
    var panel = dialog.querySelector('[role="dialog"]');
    var confirm = dialog.querySelector('[data-duplicate-confirm]');
    var cancel = dialog.querySelector('[data-duplicate-cancel]');
    var error = dialog.querySelector('[data-duplicate-error]');
    var label = confirm.textContent;
    var source = null;
    var busy = false;

    function close() {
      if (busy) return;
      dialog.hidden = true;
      if (source) source.focus();
      source = null;
    }
    function setBusy(value) {
      busy = value;
      confirm.disabled = cancel.disabled = value;
      confirm.textContent = value ? dialog.dataset.busyText : label;
      panel.setAttribute('aria-busy', String(value));
      if (value) panel.focus();
    }
    function showFailure(message) {
      error.textContent = message;
      error.hidden = false;
      setBusy(false);
      confirm.focus();
    }
    list.addEventListener('click', function (event) {
      var button = event.target.closest('[data-book-duplicate]');
      if (!button || busy) return;
      source = button;
      document.getElementById('book-duplicate-body').textContent =
        dialog.dataset.bodyText.replace(/\{title\}/g, function () { return button.dataset.bookTitle; });
      error.hidden = true;
      dialog.hidden = false;
      cancel.focus();
    });
    dialog.addEventListener('click', function (event) {
      if (event.target === dialog || event.target === cancel) close();
    });
    document.addEventListener('keydown', function (event) {
      if (dialog.hidden || !dialog.contains(event.target)) return;
      if (event.key === 'Escape') { event.preventDefault(); close(); }
      if (event.key === 'Tab') {
        event.preventDefault();
        if (busy) panel.focus();
        else (document.activeElement === cancel ? confirm : cancel).focus();
      }
    });
    confirm.addEventListener('click', function () {
      if (!source || busy) return;
      setBusy(true);
      error.hidden = true;
      api('POST', source.dataset.duplicateUrl).then(readJSON).then(function (result) {
        if (!result.ok || !result.data.url) {
          showFailure(errorOf(result, dialog.dataset.errorText));
          return;
        }
        window.location.href = result.data.url;
      }).catch(function () {
        showFailure(dialog.dataset.errorText);
      });
    });
  })();

  function items() {
    return Array.prototype.slice.call(list.querySelectorAll(ITEM));
  }
  function currentIds() {
    return items().map(function (el) { return Number(el.dataset.bookItem); });
  }

  function setHint(message, isError) {
    if (!hint) return;
    hint.textContent = message;
    hint.classList.toggle('is-error', !!isError);
  }

  var defaultHint = hint ? hint.textContent : '';
  var hintTimer = null;
  function flashHint(message, isError) {
    setHint(message, isError);
    clearTimeout(hintTimer);
    if (isError) return;                      // 錯誤訊息留著，別自己消失
    hintTimer = setTimeout(function () { setHint(defaultHint, false); }, 2400);
  }

  /* 存檔前的順序，失敗時照這份搬回去 */
  function restore(order) {
    order.forEach(function (el) { list.appendChild(el); });
  }

  // 篩選清單不包含全部作品，不能拿部分 IDs 覆蓋作者的完整順序。
  if (list.dataset.orderingEnabled === 'false') return;

  function syncMoveButtons() {
    var ordered = items();
    ordered.forEach(function (item, index) {
      var up = item.querySelector('[data-book-move="up"]');
      var down = item.querySelector('[data-book-move="down"]');
      if (up) up.disabled = saving || index === 0;
      if (down) down.disabled = saving || index === ordered.length - 1;
    });
  }

  function saveOrder(before, focused) {
    if (saving) return;
    var ids = currentIds();
    saving = true;
    syncMoveButtons();
    setHint(list.dataset.savingText, false);

    api('PUT', '/api/books/order/', { ids: ids }).then(readJSON).then(function (result) {
      if (!result.ok) {
        restore(before);
        flashHint(errorOf(result, list.dataset.errorText), true);
        return;
      }
      flashHint(list.dataset.savedText, false);
    }).catch(function () {
      restore(before);
      flashHint(list.dataset.errorText, true);
    }).then(function () {
      saving = false;
      syncMoveButtons();
      // 移動到邊界時改聚焦同卡片可用的箭頭，鍵盤操作可連續進行。
      if (focused && focused.isConnected !== false) {
        var target = focused.disabled
          ? focused.closest(ITEM).querySelector('[data-book-move]:not([disabled])') : focused;
        if (target && (document.activeElement === document.body || document.activeElement === focused)) target.focus();
      }
    });
  }

  list.addEventListener('click', function (event) {
    var button = event.target.closest('[data-book-move]');
    if (!button || button.disabled || saving) return;
    var before = items(), item = button.closest(ITEM), index = before.indexOf(item);
    var direction = button.dataset.bookMove;
    if (direction === 'up' && index > 0) list.insertBefore(item, before[index - 1]);
    else if (direction === 'down' && index < before.length - 1) list.insertBefore(before[index + 1], item);
    else return;
    saveOrder(before, button);
  });
  syncMoveButtons();
  if (window.makeSortable) window.makeSortable(list, ITEM, saveOrder, { handle: '[data-book-grip]', disabled: function () { return saving; } });
})();
