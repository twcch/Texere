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

  var duplicateDialog = document.getElementById('book-duplicate-dialog');
  if (duplicateDialog && window.Texere.bookDuplicate) {   // 舊頁面沒有載入這個模組時只少了複製，排序照常
    var duplicate = window.Texere.bookDuplicate.mount(duplicateDialog, {
      document: document, window: window,
      send: function (button) { return api('POST', button.dataset.duplicateUrl); },
    });
    list.addEventListener('click', function (event) {
      var button = event.target.closest('[data-book-duplicate]');
      if (button) duplicate.open(button, button.dataset.bookTitle);
    });
  }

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
  if (window.makeSortable) window.makeSortable(list, ITEM, saveOrder, {
    handle: '[data-book-grip]',
    disabled: function () { return saving; },
    horizontal: function () { return ['grid', 'shelf'].includes(list.dataset.layout); },
  });
})();
