/* 大型關係圖只移動圖內的捲軸，避免跳離目前的頁面位置。 */
(function () {
  'use strict';
  const map = document.getElementById('cast-map');
  const focus = map.querySelector('a[aria-current] g');
  if (!focus) return;
  const frame = map.getBoundingClientRect();
  const node = focus.getBoundingClientRect();
  map.scrollLeft += node.x - frame.x + (node.width - frame.width) / 2;
  map.scrollTop += node.y - frame.y + (node.height - frame.height) / 2;
})();
