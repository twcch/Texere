/* 僅更新短期數字。切回分頁時重讀，過期的管理員驗證不自動重新送出。 */
(function () {
  'use strict';
  const report = document.getElementById('operations-live');
  if (!report) return;
  let busy = false;
  const stamp = report.querySelector('[data-updated]');
  async function refresh() {
    if (document.hidden || busy) return;
    busy = true;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    try {
      const r = await fetch(report.dataset.url, {
        cache: 'no-store', redirect: 'manual', signal: controller.signal
      });
      if (!r.ok) throw new Error('unavailable');
      const values = await r.json();
      report.querySelectorAll('[data-live]').forEach(node => {
        const value = values[node.dataset.live];
        node.textContent = Number.isFinite(value) ? value.toLocaleString('zh-TW') : '—';
      });
      report.querySelector('[data-live="waiting"]').closest('div').classList.toggle('watch', values.waiting > 0);
      stamp.textContent = '即時指標更新於 ' + new Date().toLocaleTimeString('zh-TW') + '。';
    } catch (_) {
      stamp.textContent = '即時指標暫停更新，請重新整理或登入。';
    } finally {
      clearTimeout(timer);
      busy = false;
    }
  }
  document.addEventListener('visibilitychange', refresh);
  setInterval(refresh, 15000);
})();
