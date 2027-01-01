/* 窄螢幕先呈現搜尋與作品。切回桌機時，摘要列會隱藏，必須同步展開欄位。 */
(() => {
  'use strict';
  const panel = document.querySelector('[data-discovery-filters]');
  if (!panel || typeof window.matchMedia !== 'function') return;

  const narrow = window.matchMedia('(max-width: 760px)');
  panel.open = !narrow.matches;
  function onResize() {
    if (!narrow.matches) panel.open = true;
  }
  if (narrow.addEventListener) narrow.addEventListener('change', onResize);
  else if (narrow.addListener) narrow.addListener(onResize);

  // 分類列可左右滑動，只移動該列，保留瀏覽器返回時的垂直捲動位置。
  const genres = document.querySelector('.discovery-category .filter-chips');
  const current = genres && genres.querySelector('[aria-current]');
  if (current && genres.scrollWidth > genres.clientWidth) {
    genres.scrollLeft += current.getBoundingClientRect().left - genres.getBoundingClientRect().left
      - (genres.clientWidth - current.offsetWidth) / 2;
  }
})();
