/* 沉浸閱讀只影響目前分頁。全螢幕 API 不可用時仍能收起周邊導覽。 */
(() => {
  'use strict';
  const reader = document.querySelector('[data-reading-progress]');
  const prose = reader?.querySelector('#reader-prose');
  const button = reader?.querySelector('[data-reader-focus]');
  if (!prose || !button) return;
  const page = document.documentElement;
  const hint = reader.querySelector('[data-reader-focus-hint]');
  const label = button.querySelector('[data-reader-focus-label]');
  const key = 'texere.readerFocus.' + reader.dataset.readingBook;
  let focused = false;
  let native = false;

  function layout(enabled, initial = false) {
    if (enabled === focused) return;
    // 切換前後都保留目前看見的段落比例，頁首尚未開始閱讀時不主動跳頁。
    const rect = prose.getBoundingClientRect();
    const anchor = window.innerHeight / 4;
    const ratio = rect.height > 0 && rect.top < anchor ? Math.min(1, (anchor - rect.top) / rect.height) : null;
    window.dispatchEvent(new Event('reader:reflow'));
    focused = enabled;
    page.classList.toggle('reader-focused', enabled);
    const text = enabled ? button.dataset.exit : button.dataset.enter;
    button.setAttribute('aria-pressed', String(enabled));
    button.setAttribute('aria-label', text);
    button.title = label.textContent = text;
    hint.hidden = !enabled;
    try {
      if (enabled) sessionStorage.setItem(key, '1');
      else sessionStorage.removeItem(key);
    } catch { /* 封鎖儲存空間時只切換這一頁。 */ }
    if (initial) return;
    if (ratio !== null) {
      const next = prose.getBoundingClientRect();
      window.scrollTo({ top: window.scrollY + next.top + ratio * next.height - anchor, behavior: 'instant' });
    } else if (enabled) {
      window.scrollTo({ top: 0, behavior: 'instant' });
    }
    if (enabled) prose.focus({ preventScroll: true });
    else button.focus({ preventScroll: true });
  }

  function leave() {
    layout(false);
    if (native && document.fullscreenElement === page) {
      document.exitFullscreen().catch(() => {});
    }
    native = false;
  }
  button.addEventListener('click', async () => {
    if (focused) return leave();
    layout(true);
    if (document.fullscreenEnabled && !document.fullscreenElement && page.requestFullscreen) {
      native = true;
      try {
        await page.requestFullscreen();
        if (!focused && document.fullscreenElement === page) await document.exitFullscreen();
      } catch { native = false; }
    }
  });
  document.addEventListener('fullscreenchange', () => {
    if (native && document.fullscreenElement !== page) leave();
  });
  window.addEventListener('keydown', event => {
    if (!focused || event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return;
    if (event.target.closest?.('[data-reader-settings-panel], [role="dialog"]')) return;
    event.preventDefault();
    leave();
  });
  function restore() {
    try { layout(sessionStorage.getItem(key) === '1', true); } catch { /* 使用預設顯示。 */ }
  }
  restore();
  button.hidden = false;
  window.addEventListener('pageshow', event => { if (event.persisted) restore(); });

  // 僅辨識正文上的單指水平滑動，避開瀏覽器邊緣手勢、捲動、選字與雙指縮放。
  const swipeHint = reader.querySelector('[data-reader-swipe-hint]');
  if (!swipeHint) return;
  swipeHint.hidden = false;
  let start;
  function cancel() { start = null; }
  function selected() { return window.getSelection()?.isCollapsed === false; }
  prose.addEventListener('touchstart', event => {
    cancel();
    if (event.touches.length !== 1 || selected() || event.target.closest('a, button, input, select, textarea, [contenteditable]')) return;
    const point = event.touches[0];
    if (point.clientX < 26 || point.clientX > window.innerWidth - 26) return;
    start = { x: point.clientX, y: point.clientY, time: event.timeStamp };
  }, { passive: true });
  prose.addEventListener('touchmove', event => {
    if (!start) return;
    const point = event.touches[0];
    if (event.touches.length !== 1 || Math.abs(point.clientY - start.y) > 44) cancel();
  }, { passive: true });
  prose.addEventListener('touchcancel', cancel, { passive: true });
  prose.addEventListener('touchend', event => {
    const from = start;
    cancel();
    if (!from || event.defaultPrevented || event.touches.length || event.changedTouches.length !== 1
        || event.timeStamp - from.time > 700 || selected()) return;
    const dx = event.changedTouches[0].clientX - from.x;
    const dy = event.changedTouches[0].clientY - from.y;
    if (Math.abs(dx) < Math.max(58, Math.abs(dy) * 2.5) || Math.abs(dy) > 44) return;
    const link = reader.querySelector(dx < 0 ? '[data-reader-nav="next"]' : '[data-reader-nav="prev"]');
    if (link) link.click();
  }, { passive: true });
})();
