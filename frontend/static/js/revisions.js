/* 作者版本紀錄：讀取預覽後明確確認，還原請求不進自動儲存重試佇列。 */
(function (root, factory) {
  'use strict';
  var revisions = factory();
  if (typeof module === 'object' && module.exports) module.exports = revisions;
  else (root.Texere = root.Texere || {}).revisions = revisions;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function createHistory(options) {
    var selected = null;
    var active = false;
    var restoring = false;
    var ticket = 0;
    function failure(error) { options.onError(error.message || options.texts.failed); }
    function ready() {
      return options.flush().then(function (saved) {
        if (!saved) throw new Error(options.texts.saveFailed);
        if (options.isBusy()) throw new Error(options.texts.busy);
      });
    }
    function open() {
      active = true;
      selected = null;
      var current = ++ticket;
      options.onSelect(null);
      options.onLoading(true);
      return ready().then(options.list).then(function (data) {
        if (active && current === ticket) options.onList(data.revisions);
        return true;
      }).catch(function (error) {
        if (active && current === ticket) failure(error);
        return false;
      }).finally(function () {
        if (active && current === ticket) options.onLoading(false);
      });
    }
    function select(id) {
      if (!active || restoring) return Promise.resolve(false);
      var current = ++ticket;
      selected = null;
      options.onSelect(null);
      options.onLoading(true);
      return options.get(id).then(function (data) {
        if (!active || current !== ticket) return false;
        selected = { revision: data.revision, version: data.current_version };
        options.onSelect(data.revision);
        return true;
      }).catch(function (error) {
        if (active && current === ticket) failure(error);
        return false;
      }).finally(function () {
        if (active && current === ticket) options.onLoading(false);
      });
    }
    function restore(confirmed) {
      if (!active || restoring || !confirmed || !selected) return Promise.resolve(false);
      var snapshot = selected;
      restoring = true;
      options.onRestoring(true);
      return ready().then(function () {
        return options.restore(snapshot.revision.id, { expected_version: snapshot.version });
      }).then(function () {
        options.onRestored();
        return true;
      }).catch(function (error) {
        selected = null;
        options.onSelect(null);
        failure(error);
        return false;
      }).finally(function () { restoring = false; options.onRestoring(false); });
    }
    function close() {
      if (restoring) return false;
      active = false;
      selected = null;
      ++ticket;
      return true;
    }
    return { open: open, select: select, restore: restore, close: close,
      isRestoring: function () { return restoring; } };
  }

  function mount(dialog, button, options) {
    var list = dialog.querySelector('[data-revision-list]');
    var title = dialog.querySelector('[data-revision-title]');
    var meta = dialog.querySelector('[data-revision-meta]');
    var content = dialog.querySelector('[data-revision-content]');
    var status = dialog.querySelector('[data-revision-status]');
    var confirm = dialog.querySelector('[data-revision-confirm]');
    var restore = dialog.querySelector('[data-revision-restore]');
    var close = dialog.querySelector('[data-revision-close]');
    var panel = dialog.querySelector('[role="dialog"]');
    var current = null;
    function source(value) { return dialog.dataset[({ ai_partial: 'aiPartial', restore: 'restore' })[value] || value] || value; }
    function stamp(revision) {
      return new Date(revision.created_at).toLocaleString('zh-TW') + ' · ' + source(revision.source)
        + ' · ' + Number(revision.word_count).toLocaleString('zh-TW') + ' ' + (dialog.dataset.words || '');
    }
    function message(value, error) {
      status.textContent = value;
      status.dataset.error = String(!!error);
    }
    function toggleRestore() { restore.disabled = !current || !confirm.checked || history.isRestoring(); }
    var history = createHistory({
      texts: { failed: dialog.dataset.failed, saveFailed: dialog.dataset.saveFailed, busy: dialog.dataset.busy },
      flush: options.flush, isBusy: options.isBusy, list: options.list, get: options.get, restore: options.restore,
      onError: function (value) { message(value, true); },
      onLoading: function (busy) {
        panel.setAttribute('aria-busy', String(busy));
        if (busy) message(dialog.dataset.loading);
        else if (status.textContent === dialog.dataset.loading) message('');
      },
      onList: function (items) {
        list.replaceChildren();
        message(items.length ? '' : dialog.dataset.empty);
        items.forEach(function (revision) {
          var item = document.createElement('button');
          item.type = 'button'; item.className = 'revision-item'; item.dataset.revisionId = revision.id;
          var name = document.createElement('strong'); name.textContent = revision.title;
          var info = document.createElement('span'); info.textContent = stamp(revision);
          item.append(name, info);
          item.addEventListener('click', function () { history.select(revision.id); });
          list.appendChild(item);
        });
      },
      onSelect: function (revision) {
        current = revision;
        title.textContent = revision ? revision.title : dialog.dataset.select;
        meta.textContent = revision ? stamp(revision) : '';
        content.textContent = revision ? revision.content : '';
        confirm.checked = false; confirm.disabled = !revision;
        list.querySelectorAll('[data-revision-id]').forEach(function (item) {
          item.setAttribute('aria-current', String(!!revision && String(revision.id) === item.dataset.revisionId));
        });
        toggleRestore();
      },
      onRestoring: function (busy) {
        close.disabled = confirm.disabled = busy;
        list.querySelectorAll('button').forEach(function (item) { item.disabled = busy; });
        restore.textContent = busy ? restore.dataset.restoring : restore.dataset.ready;
        panel.setAttribute('aria-busy', String(busy));
        if (!busy) confirm.disabled = !current;
        toggleRestore();
      },
      onRestored: options.onRestored,
    });
    function dismiss() {
      if (!history.close()) return;
      dialog.hidden = true;
      button.focus();
    }
    button.hidden = false;
    button.addEventListener('click', function () {
      list.replaceChildren();
      dialog.hidden = false;
      close.focus();
      history.open();
    });
    confirm.addEventListener('change', toggleRestore);
    restore.addEventListener('click', function () { history.restore(confirm.checked); });
    close.addEventListener('click', dismiss);
    dialog.addEventListener('click', function (event) { if (event.target === dialog) dismiss(); });
    dialog.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') { event.preventDefault(); dismiss(); }
      if (event.key !== 'Tab') return;
      var focusable = Array.from(dialog.querySelectorAll('button:not([disabled]), input:not([disabled])'));
      if (!focusable.length) { event.preventDefault(); panel.focus(); return; }
      var first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    });
    return history;
  }
  return { createHistory: createHistory, mount: mount };
});
