/* 公開書櫃和會員書房共用顯示偏好，作者的作品管理另存。 */
(() => {
  'use strict';
  const controls = document.querySelector('[data-shelf-layout]');
  const results = document.getElementById('shelf-results');
  if (!controls || !results) return;
  const buttons = Array.from(controls.querySelectorAll('[data-layout]'));
  const author = results.dataset.shelfScope === 'author';
  const key = author ? 'texere.authorShelfLayout.v1' : 'texere.shelfLayout.v1';
  const fallback = author || window.matchMedia?.('(max-width: 700px)').matches ? 'list' : 'grid';

  function display(mode) {
    const selected = ['grid', 'list', 'compact'].includes(mode) ? mode : fallback;
    results.dataset.layout = selected;
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.layout === selected)));
  }

  function restore() {
    try { display(localStorage.getItem(key)); }
    catch { display(fallback); }
  }

  buttons.forEach(button => {
    button.addEventListener('click', () => {
      display(button.dataset.layout);
      try { localStorage.setItem(key, results.dataset.layout); } catch { /* 本頁仍可切換。 */ }
    });
  });
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) restore();
  });
  window.addEventListener('pageshow', event => { if (event.persisted) restore(); });
  restore();
  controls.hidden = false;
})();
