/* 手機先呈現搜尋與作品；未啟用 JavaScript 時保留完整篩選表單。 */
(() => {
  'use strict';
  const panel = document.querySelector('[data-discovery-filters]');
  if (!panel || typeof window.matchMedia !== 'function') return;
  panel.open = !window.matchMedia('(max-width: 760px)').matches;
})();
