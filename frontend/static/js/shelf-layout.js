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
    const selected = buttons.some(button => button.dataset.layout === mode) ? mode : fallback;
    results.dataset.layout = selected;
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.layout === selected)));
  }

  function restore() {
    try { display(localStorage.getItem(key)); }
    catch { display(fallback); }
  }

  function choose(button) {
    display(button.dataset.layout);
    try { localStorage.setItem(key, results.dataset.layout); } catch { /* 本頁仍可切換。 */ }
  }

  buttons.forEach((button, index) => {
    button.addEventListener('click', () => choose(button));
    button.addEventListener('keydown', event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const step = event.key === 'ArrowLeft' ? -1 : 1;
      const next = buttons[(index + step + buttons.length) % buttons.length];
      next.focus({ preventScroll: true });
      choose(next);
    });
  });
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) restore();
  });
  window.addEventListener('pageshow', event => { if (event.persisted) restore(); });
  restore();
  controls.hidden = false;
})();
