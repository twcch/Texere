/* 畫冊只在開啟時載入縮圖。選圖和首頁風景分開，不改動讀者的外觀設定。 */
(() => {
  'use strict';
  const album = document.getElementById('travel-album');
  const trigger = document.querySelector('[data-album-open]');
  if (!trigger || !album?.showModal) return;
  const strip = album.querySelector('.album-index');
  const items = Array.from(strip.querySelectorAll('[data-print]'));
  const frame = album.querySelector('.album-print');
  const name = album.querySelector('.album-toolbar strong');
  const counter = album.querySelector('.album-toolbar small');
  const download = album.querySelector('.album-download');
  let current = 0;

  function display(index) {
    items[current].setAttribute('aria-pressed', 'false');
    current = (index + items.length) % items.length;
    const item = items[current];
    item.setAttribute('aria-pressed', 'true');
    const picture = new Image();
    picture.alt = item.getAttribute('aria-label');
    picture.src = item.dataset.full;
    frame.replaceChildren(picture);
    name.textContent = picture.alt;
    counter.textContent = (current + 1) + ' / ' + items.length;
    download.href = picture.src;
    strip.scrollLeft = item.offsetLeft - (strip.clientWidth - item.offsetWidth) / 2;
  }

  trigger.addEventListener('click', () => {
    let scene = trigger.dataset.albumOpen;
    if (scene === 'home') {
      const hero = trigger.closest('.home-hero');
      scene = hero.dataset.scene;
      if (scene === 'meadow') scene = hero.classList.contains('is-night') ? 'night' : 'express';
    }
    album.showModal();
    display(Math.max(0, items.findIndex(item => item.dataset.print === scene)));
    for (const thumbnail of strip.querySelectorAll('[data-src]')) {
      thumbnail.src = thumbnail.dataset.src;
      thumbnail.removeAttribute('data-src');
    }
  });
  items.forEach((item, i) => item.addEventListener('click', () => display(i)));
  let touch;
  frame.addEventListener('pointerdown', event => {
    touch = event.pointerType === 'touch' && event.isPrimary ? event : null;
  });
  frame.addEventListener('pointercancel', () => { touch = null; });
  frame.addEventListener('pointerup', event => {
    if (touch?.pointerId !== event.pointerId) return;
    const dx = event.clientX - touch.clientX;
    const dy = event.clientY - touch.clientY;
    touch = null;
    if (Math.abs(dx) > Math.max(45, Math.abs(dy) * 1.5)) display(current + (dx < 0 ? 1 : -1));
  });
  for (const key of album.querySelectorAll('[data-step]')) {
    key.addEventListener('click', () => display(current + Number(key.dataset.step)));
  }
  album.addEventListener('keydown', event => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    display(current + (event.key === 'ArrowRight' ? 1 : -1));
    if (strip.contains(event.target)) items[current].focus({preventScroll: true});
  });
  album.addEventListener('click', event => {
    if (event.target !== album) return;
    const rect = album.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) album.close();
  });
  trigger.hidden = false;
})();
