/* 作者版本紀錄：讀取預覽後明確確認，還原請求不進自動儲存重試佇列。 */
(function (root, factory) {
  'use strict';
  var revisions = factory();
  if (typeof module === 'object' && module.exports) module.exports = revisions;
  else (root.Texere = root.Texere || {}).revisions = revisions;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // 段落對齊前先剝離相同的頭尾。超長重寫稿改為整段比較，避免建立過大的矩陣。
  function compareParagraphs(before, after) {
    var a = before.replace(/\r\n?/g, '\n').split('\n');
    var b = after.replace(/\r\n?/g, '\n').split('\n');
    var start = 0, endA = a.length, endB = b.length;
    while (start < endA && start < endB && a[start] === b[start]) start++;
    while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }
    var changes = [];
    function add(kind, lines) {
      if (!lines.length) return;
      var last = changes[changes.length - 1];
      if (last && last.kind === kind) last.text += '\n' + lines.join('\n');
      else changes.push({ kind: kind, text: lines.join('\n') });
    }
    add('same', a.slice(0, start));
    var rows = endA - start, cols = endB - start, width = cols + 1;
    if (!rows || !cols || (rows + 1) * width > 250000) {
      add('removed', a.slice(start, endA));
      add('added', b.slice(start, endB));
    } else {
      var cells = new Uint32Array((rows + 1) * width);
      var i, j, n;
      for (i = rows - 1; i >= 0; i--) {
        for (j = cols - 1; j >= 0; j--) {
          n = i * width + j;
          cells[n] = a[start + i] === b[start + j] ? 1 + cells[n + width + 1]
            : Math.max(cells[n + width], cells[n + 1]);
        }
      }
      i = j = 0;
      while (i < rows || j < cols) {
        n = i * width + j;
        if (i < rows && j < cols && a[start + i] === b[start + j]) {
          add('same', [a[start + i++]]); j++;
        } else if (i < rows && (j === cols || cells[n + width] >= cells[n + 1])) {
          add('removed', [a[start + i++]]);
        } else add('added', [b[start + j++]]);
      }
    }
    add('same', a.slice(endA));
    return changes;
  }

  // 同段改字再標出共同字首、字尾之間的區間。短段落用使用者看到的字元分界，長稿保留段落標記。
  var segmenter = typeof Intl !== 'undefined' && Intl.Segmenter ? new Intl.Segmenter('zh-TW') : null;
  function difference(before, after) {
    if (before.length + after.length > 4096) return null;
    function units(text) {
      return segmenter ? Array.from(segmenter.segment(text), function (s) { return s.segment; }) : Array.from(text);
    }
    var a = units(before), b = units(after);
    var start = 0, last = a.length, end = b.length;
    while (start < last && start < end && a[start] === b[start]) start++;
    while (last > start && end > start && a[last - 1] === b[end - 1]) { last--; end--; }
    return { prefix: a.slice(0, start).join(''), suffix: a.slice(last).join(''),
      removed: a.slice(start, last).join(''), added: b.slice(start, end).join('') };
  }

  function renderChanges(node, before, after) {
    node.replaceChildren();
    var blocks = [], pair;
    compareParagraphs(before, after).forEach(function (group, index, groups) {
      var part = document.createElement({ same: 'span', removed: 'del', added: 'ins' }[group.kind]);
      var next = groups[index + 1];
      if (group.kind === 'removed' && next && next.kind === 'added') pair = difference(group.text, next.text);
      if (pair && pair[group.kind]) {
        var mark = document.createElement('mark');
        mark.textContent = pair[group.kind];
        part.append(pair.prefix, mark, pair.suffix);
      } else part.textContent = group.text || '\u00a0';
      if (group.kind === 'added') pair = null;
      if (group.kind !== 'same') {
        if (!index || groups[index - 1].kind === 'same') blocks.push([]);
        blocks[blocks.length - 1].push(part);
      }
      node.appendChild(part);
    });
    return blocks;
  }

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
        if (!Array.isArray(data.revisions)) throw new Error(options.texts.failed);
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
        if (!data.revision || data.revision.id !== id || !data.current_version) throw new Error(options.texts.failed);
        selected = { revision: data.revision, version: data.current_version };
        options.onSelect(data.revision, data.current);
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
    var compare = dialog.querySelector('[data-revision-compare]');
    var legend = dialog.querySelector('[data-revision-legend]');
    var same = dialog.querySelector('[data-revision-same]');
    var target = dialog.querySelector('[data-revision-target]');
    var actions = dialog.querySelector('.revision-actions');
    var explain = dialog.querySelector('[data-revision-explain]');
    var steps = dialog.querySelector('.revision-steps');
    var previous = dialog.querySelector('[data-revision-prev]');
    var next = dialog.querySelector('[data-revision-next]');
    var blocks = [], position = -1, ticket = 0;
    var latestDraft = null;
    var manuscript = null;
    var current = null;
    function goTo(offset) {
      if (!blocks.length) return;
      if (position >= 0) blocks[position].forEach(function (part) { part.removeAttribute('data-active'); });
      position = (offset + blocks.length) % blocks.length;
      var block = blocks[position];
      block.forEach(function (part) { part.setAttribute('data-active', ''); });
      dialog.querySelector('[data-revision-step]').textContent = (position + 1) + ' / ' + blocks.length;
      content.scrollTop += block[0].getBoundingClientRect().top - content.getBoundingClientRect().top - 32;
    }
    previous.addEventListener('click', function () { goTo(position - 1); });
    next.addEventListener('click', function () { goTo(position + 1); });
    function showChanges(on) {
      if (!compare) return;
      ++ticket;
      compare.hidden = !current || !manuscript;
      compare.setAttribute('aria-pressed', String(on));
      compare.textContent = on ? compare.dataset.original : compare.dataset.compare;
      target.parentElement.hidden = !on;
      actions.hidden = on && !!target.value;
      explain.hidden = !actions.hidden;
      if (actions.hidden) {
        confirm.checked = false;
        restore.disabled = true;
      }
      same.hidden = !on || current.title !== manuscript.title || current.content !== manuscript.content;
      legend.hidden = !on || !same.hidden;
      blocks = [];
      position = -1;
      if (on) {
        renderChanges(title, current.title, manuscript.title);
        blocks = renderChanges(content, current.content, manuscript.content);
      } else {
        target.value = '';
        manuscript = latestDraft;
        title.textContent = current ? current.title : dialog.dataset.select;
        content.textContent = current ? current.content : '';
      }
      content.scrollTop = 0;
      steps.hidden = blocks.length < 2;
      goTo(0);
    }
    target.addEventListener('change', async function () {
      var pending = ++ticket;
      var selected = target.value;
      actions.hidden = true;
      confirm.checked = false;
      toggleRestore();
      if (selected) {
        message(dialog.dataset.loading);
        content.replaceChildren();
        title.textContent = current.title;
        same.hidden = legend.hidden = steps.hidden = true;
        try {
          var data = await options.get(selected);
          if (pending !== ticket) return;
          if (!data.revision || String(data.revision.id) !== selected) throw new Error(dialog.dataset.failed);
          manuscript = data.revision;
        } catch (error) {
          if (pending !== ticket) return;
          message(error.message || dialog.dataset.failed, true);
          showChanges(false);
          return;
        }
      } else manuscript = latestDraft;
      message('');
      showChanges(true);
    });
    if (compare) compare.addEventListener('click', function () {
      message('');
      showChanges(compare.getAttribute('aria-pressed') !== 'true');
    });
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
        target.options.length = 1;
        message(items.length ? '' : dialog.dataset.empty);
        items.forEach(function (revision) {
          target.add(new Option(stamp(revision) + ' · ' + revision.title, String(revision.id)));
          var item = document.createElement('button');
          item.type = 'button'; item.className = 'revision-item'; item.dataset.revisionId = revision.id;
          var name = document.createElement('strong'); name.textContent = revision.title;
          var info = document.createElement('span'); info.textContent = stamp(revision);
          item.append(name, info);
          item.addEventListener('click', function () { history.select(revision.id); });
          list.appendChild(item);
        });
      },
      onSelect: function (revision, latest) {
        current = revision;
        latestDraft = manuscript = latest;
        Array.from(target.options).forEach(function (item) {
          item.disabled = !!current && item.value === String(current.id);
        });
        title.textContent = revision ? revision.title : dialog.dataset.select;
        meta.textContent = revision ? stamp(revision) : '';
        content.textContent = revision ? revision.content : '';
        showChanges(false);
        confirm.checked = false; confirm.disabled = !revision;
        list.querySelectorAll('[data-revision-id]').forEach(function (item) {
          item.setAttribute('aria-current', String(!!revision && String(revision.id) === item.dataset.revisionId));
        });
        toggleRestore();
      },
      onRestoring: function (busy) {
        close.disabled = confirm.disabled = target.disabled = compare.disabled = busy;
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
      ++ticket;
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
      var focusable = Array.from(dialog.querySelectorAll('button:enabled, input:enabled, select:enabled'))
        .filter(function (element) { return !element.closest('[hidden]'); });
      if (!focusable.length) { event.preventDefault(); panel.focus(); return; }
      var first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    });
    return history;
  }
  return { createHistory: createHistory, mount: mount, compareParagraphs: compareParagraphs,
    renderChanges: renderChanges, difference: difference };
});
