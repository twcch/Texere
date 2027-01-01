/* 風景偏好依淺色、深色各自保存。按鈕只選場景，不改變全站外觀。 */
(() => {
  'use strict';
  const hero = document.querySelector('.home-hero');
  const routes = hero?.querySelector('.express-routes');
  if (!routes) return;
  const art = hero.querySelector('.home-hero-art');
  const curtain = art.querySelector('.express-curtain');
  const buttons = Array.from(routes.querySelectorAll('button[data-route]'));
  const root = document.documentElement;
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  const isDark = () => root.dataset.colorScheme === 'dark';
  const key = () => 'texere.scenery.v1.' + (isDark() ? 'dark' : 'light');
  let request = 0;
  let fade;

  function reveal(scene, animate) {
    const night = scene === 'festival' || scene === 'galaxy' || (scene === 'meadow' && isDark());
    fade?.cancel();
    if (animate && !reduce.matches && curtain.animate) {
      // 舊景只保留於右側插畫，左側標題和底色同步切換，以免文字失去對比。
      curtain.style.backgroundImage = getComputedStyle(art).backgroundImage;
      fade = curtain.animate([{opacity: 1}, {opacity: 0}], {duration: 420, easing: 'ease-out'});
      for (const item of art.getAnimations({subtree: true})) {
        if (item.animationName) item.currentTime = 0;
      }
    }
    hero.dataset.scene = scene;
    hero.classList.toggle('is-night', night);
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.route === scene)));
  }

  function restore() {
    request++;
    let saved;
    try { saved = localStorage.getItem(key()); } catch { /* 無儲存權限仍可切換。 */ }
    const scene = buttons.some(button => button.dataset.route === saved) ? saved : (isDark() ? 'festival' : 'coast');
    reveal(scene, false);
  }

  async function select(scene) {
    const id = ++request;
    const source = scene === 'meadow' ? (isDark() ? 'night' : 'day') : scene;
    const url = getComputedStyle(art).getPropertyValue('--' + source).trim();
    const image = new Image();
    image.src = url.replace(/^url\(["']?|["']?\)$/g, '');
    // 高解析度插圖解碼後再換景。快速連點時，慢回來的舊圖不得覆蓋新選擇。
    try { await image.decode(); } catch { return; }
    if (id !== request) return;
    reveal(scene, true);
    try { localStorage.setItem(key(), scene); } catch { /* 僅在本頁生效。 */ }
  }

  buttons.forEach((button, index) => {
    button.addEventListener('click', () => select(button.dataset.route));
    button.addEventListener('keydown', event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const step = event.key === 'ArrowRight' ? 1 : -1;
      const next = buttons[(index + step + buttons.length) % buttons.length];
      next.focus({preventScroll: true});
      select(next.dataset.route);
    });
  });
  new MutationObserver(restore).observe(root, {attributes: true, attributeFilter: ['data-color-scheme']});
  window.addEventListener('storage', event => {
    if (event.key === key() || event.key === null) restore();
  });
  window.addEventListener('pageshow', event => { if (event.persisted) restore(); });
  reduce.addEventListener?.('change', () => fade?.cancel());
  restore();
  routes.hidden = false;
})();
