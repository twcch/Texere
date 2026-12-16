/* 補值離開前等待儲存；任務只在相同會員／作品／章節的分頁暫存，返回不自動扣款。 */
(function (root, factory) {
  'use strict';
  var taskReturn = factory();
  if (typeof module === 'object' && module.exports) module.exports = taskReturn;
  else (root.Texere = root.Texere || {}).taskReturn = taskReturn;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  var tabs = ['write', 'settings', 'characters', 'props', 'book'];
  function create(options) {
    var key = 'texere.taskReturn.v1.' + [options.userId, options.bookId, options.chapterId].map(encodeURIComponent).join('.');
    var now = options.now || Date.now;
    var pending = false;
    function normalized(value) {
      if (!value || tabs.indexOf(value.tab) === -1) return null;
      var operation = ['composer', 'generation', ''].indexOf(value.operation) !== -1 ? value.operation : '';
      var composerKey = typeof value.composerKey === 'string' && /^(global|chapter:[1-9]\d*|character:[1-9]\d*|prop:[1-9]\d*)$/.test(value.composerKey) ? value.composerKey : '';
      var regen = value.regen;
      if (!regen || typeof regen.prompt !== 'string' || regen.prompt.length > 12000 || ['rewrite', 'expand'].indexOf(regen.mode) === -1) return null;
      return { tab: value.tab, operation: operation, composerKey: composerKey, regen: { prompt: regen.prompt, mode: regen.mode } };
    }
    function prepare(getState) {
      if (pending || !options.token) return Promise.resolve(false);
      pending = true;
      return Promise.resolve().then(options.flush).then(function (saved) {
        if (!saved || !options.persistDraft()) return false;
        var safe = normalized(typeof getState === 'function' ? getState() : getState);
        if (!safe) return false;
        var raw = JSON.stringify({ version: 1, savedAt: now(), state: safe });
        options.storage.setItem(key, raw);
        return options.storage.getItem(key) === raw;
      }).catch(function () { return false; }).finally(function () { pending = false; });
    }
    function restore() {
      try {
        var raw = JSON.parse(options.storage.getItem(key));
        if (!raw || raw.version !== 1 || !Number.isFinite(raw.savedAt) || now() < raw.savedAt || now() - raw.savedAt > 7200000) return null;
        var safe = normalized(raw.state);
        if (safe) options.storage.removeItem(key);
        return safe;
      } catch (_) { return null; }
    }
    return { prepare: prepare, restore: restore };
  }
  return { create: create };
});
