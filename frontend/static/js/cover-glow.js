/* 只在指標滑過可點選的書封時追蹤。每個畫面只量一次固定的連結邊界。 */
(() => {
  'use strict';
  const covers = 'a.book-cover-stage, a.reader-library-cover, a.library-book-cover';
  if (!document.querySelector(covers) || !window.matchMedia) return;
  const motion = window.matchMedia('(hover: hover) and (prefers-reduced-motion: no-preference)');
  let current, frame, x, y;

  function render() {
    frame = null;
    const rect = current.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    // 等待畫面更新時書列可能已被捲動，傾角仍限制在左右 6 度、上下 4 度。
    const dx = Math.max(-0.5, Math.min(0.5, (x - rect.left) / rect.width - 0.5));
    const dy = Math.max(-0.5, Math.min(0.5, (y - rect.top) / rect.height - 0.5));
    current.style.setProperty('--tilt-x', (-8 * dy).toFixed(1) + 'deg');
    current.style.setProperty('--tilt-y', (12 * dx).toFixed(1) + 'deg');
    current.style.setProperty('--foil-position', Math.round(50 - 48 * dx - 24 * dy) + '%');
  }

  function move(event) {
    x = event.clientX;
    y = event.clientY;
    if (frame == null) frame = window.requestAnimationFrame(render);
  }

  function reset() {
    if (!current) return;
    if (frame != null) window.cancelAnimationFrame(frame);
    frame = null;
    current.removeEventListener('pointermove', move);
    current.removeEventListener('pointerleave', reset);
    current.removeEventListener('pointercancel', reset);
    for (const key of ['--tilt-x', '--tilt-y', '--foil-position']) current.style.removeProperty(key);
    current = null;
  }

  document.addEventListener('pointerover', event => {
    if (!motion.matches || event.pointerType !== 'mouse') return;
    const link = event.target.closest(covers);
    if (!link || link === current) return;
    reset();
    current = link;
    link.addEventListener('pointermove', move, {passive: true});
    link.addEventListener('pointerleave', reset);
    link.addEventListener('pointercancel', reset);
    move(event);
  });
  motion.addEventListener?.('change', reset);
  window.addEventListener('blur', reset);
})();
