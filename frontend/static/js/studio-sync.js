/* 工作台的稿件同步。只讀取已存稿件，絕不把同步回應重新排入自動存檔。 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else (root.Texere = root.Texere || {}).studioSync = factory();
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  async function pull(options, manual) {
    if (options.busy && options.busy()) return 'busy';
    if (manual && !await options.flush()) return 'pending';
    var before = options.snapshot();
    if (!before) return 'pending';
    var data = await options.fetch(before);
    // 讀取期間可能已開始打字、完成另一次儲存、打開復原視窗，或正在生成。
    var after = options.snapshot();
    if (!after || before.content !== after.content || before.title !== after.title) return 'pending';
    if (data.busy) return 'busy';
    if (data.unchanged) return 'current';
    if (data.id !== options.id || typeof data.content !== 'string' || typeof data.title !== 'string'
        || !data.content_version || !data.title_version || !['draft', 'done'].includes(data.status)) return 'failed';
    options.apply(data);
    return 'updated';
  }

  function mount(options) {
    var button = document.getElementById('studio-sync'), status = document.getElementById('studio-sync-note');
    var hiddenAt = 0, running = false, clear;
    function notify(state) {
      clearTimeout(clear);
      status.dataset.state = state;
      status.textContent = status.dataset[state] || '';
      if (state && state !== 'check') clear = setTimeout(function () { status.textContent = ''; }, 9000);
    }
    async function refresh(manual) {
      if (running || document.hidden || document.getElementById('workspace-grid').dataset.tab !== 'write') return;
      if (!manual && navigator.onLine === false) return;
      running = true;
      button.disabled = true;
      if (manual) notify('check');
      try {
        var state = await pull(options, manual);
        if (manual || state === 'updated' || state === 'failed') notify(state);
      } catch (_) {
        if (manual) notify('failed');
      } finally {
        button.disabled = running = false;
      }
    }
    button.hidden = false;
    ['content-editor', 'title-edit-input'].forEach(function (id) {
      document.getElementById(id).addEventListener('input', function () {
        if (status.textContent) notify('');
      });
    });
    button.addEventListener('click', function () { refresh(true); });
    window.addEventListener('online', function () { refresh(false); });
    window.addEventListener('pageshow', function (event) { if (event.persisted) refresh(false); });
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) hiddenAt = Date.now();
      else if (hiddenAt && Date.now() - hiddenAt >= 5000) refresh(false);
    });
    window.setInterval(function () { refresh(false); }, 60000);
  }

  return { pull: pull, mount: mount };
});
