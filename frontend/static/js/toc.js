/* 綴章 — 章節目錄：收合（記住偏好）與自動捲到現在這章。閱讀器與工作台瀏覽全文共用。 */
(function () {
  'use strict';

  var STORAGE_KEY = 'texere.tocClosed';
  var smallScreen = window.matchMedia ? window.matchMedia('(max-width: 1024px)') : { matches: false };

  function storageKey() { return smallScreen.matches ? STORAGE_KEY + '.mobile' : STORAGE_KEY; }

  function isClosed() {
    try {
      var value = localStorage.getItem(storageKey());
      return value === null ? smallScreen.matches : value === '1';
    } catch (err) { return smallScreen.matches; }
  }
  function remember(closed) {
    try {
      localStorage.setItem(storageKey(), closed ? '1' : '0');
    } catch (err) { /* 私密視窗等拿不到 storage 就只影響這一頁 */ }
  }

  document.querySelectorAll('[data-toc]').forEach(function (toc) {
    var root = toc.closest('[data-toc-root]') || toc;
    var toggle = toc.querySelector('[data-toc-toggle]');
    var scroller = toc.querySelector('[data-toc-scroll]');

    function alignCurrent() {
      var current = scroller && scroller.querySelector('.is-current');
      if (scroller && current) scroller.scrollTop = Math.max(0, current.offsetTop - scroller.clientHeight / 2);
    }

    function apply(closed) {
      // 工作台在手機由自己的清單切換鈕控制，避免再套一層隱藏目錄。
      if (smallScreen.matches && !root.classList.contains('reading-shell')) closed = false;
      toc.classList.toggle('is-closed', closed);
      root.classList.toggle('toc-closed', closed);
      if (toggle) {
        toggle.textContent = closed ? '»' : '«';
        toggle.title = closed ? toggle.dataset.labelOpen : toggle.dataset.labelClose;
        toggle.setAttribute('aria-label', toggle.title);
        toggle.setAttribute('aria-expanded', closed ? 'false' : 'true');
      }
      if (!closed) alignCurrent();
    }

    apply(isClosed());
    if (smallScreen.addEventListener) smallScreen.addEventListener('change', function () { apply(isClosed()); });
    if (toggle) {
      toggle.addEventListener('click', function () {
        var closed = !toc.classList.contains('is-closed');
        apply(closed);
        remember(closed);
      });
    }

    // 章節一多，現在這章可能在清單很下面：只捲目錄自己，不動整頁
  });

  var reading = document.querySelector('.reading-shell, .studio-book');
  var controls = document.querySelector('[data-reading-controls]');
  if (reading && controls) {
    var sizes = [16, 18, 20, 22];
    var index = 1;
    try {
      var stored = sizes.indexOf(Number(localStorage.getItem('texere.readerFontSize')));
      if (stored !== -1) index = stored;
    } catch (err) { /* 字級仍可在此頁調整 */ }
    var buttons = controls.querySelectorAll('[data-reading-size]');
    function applySize() {
      reading.style.setProperty('--reader-font-size', sizes[index] + 'px');
      buttons.forEach(function (button) {
        button.disabled = Number(button.dataset.readingSize) < 0 ? index === 0 : index === sizes.length - 1;
      });
    }
    buttons.forEach(function (button) {
      button.addEventListener('click', function () {
        index = Math.max(0, Math.min(sizes.length - 1, index + Number(button.dataset.readingSize)));
        applySize();
        try { localStorage.setItem('texere.readerFontSize', String(sizes[index])); } catch (err) { /* 不阻擋閱讀 */ }
      });
    });
    controls.hidden = false;
    applySize();
  }
})();
