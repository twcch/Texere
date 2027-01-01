/* 工作台作者工具。正文復原只使用作者這部裝置的暫存，明確選定後才交回原本的儲存流程。 */
(function (root, factory) {
  'use strict';
  var tools = factory();
  if (typeof module === 'object' && module.exports) module.exports = tools;
  else (root.Texere = root.Texere || {}).studioTools = tools;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var day = 24 * 60 * 60 * 1000;
  function $(id) { return document.getElementById(id); }

  function createDraftStore(storage, cfg, session, now) {
    now = now || Date.now;
    var member = 'texere.manuscript.v1.' + cfg.userId + '.';
    var chapter = member + cfg.bookId + '.' + (cfg.fields ? 'fields' : cfg.chapterId) + '.';
    // 不同分頁失去連線時不能互相蓋掉未存稿。
    var mine = chapter + session;
    function mineKey(id) { return id ? mine + '.' + id : mine; }
    var preference = 'texere.keepDrafts.' + cfg.userId;
    function enabled() { return !!storage && storage.getItem(preference) !== 'off'; }
    function list() {
      if (!storage) return [];
      var drafts = [];
      for (var i = storage.length - 1; i >= 0; i--) {
        var key = storage.key(i);
        if (!key || !key.startsWith(member)) continue;
        var record;
        try { record = JSON.parse(storage.getItem(key)); } catch (_) { record = null; }
        if (!record || typeof record.text !== 'string' || !Number.isFinite(record.at)
            || record.at > now() || now() - record.at >= day) {
          storage.removeItem(key);
        } else if (key.startsWith(chapter) && key !== mineKey(record.id)) {
          var draft = { key: key, at: record.at, text: record.text };
          if (record.id) draft.id = record.id;
          drafts.push(draft);
        }
      }
      return drafts.sort(function (a, b) { return b.at - a.at; });
    }
    function clearMember() {
      if (!storage) return;
      for (var i = storage.length - 1; i >= 0; i--) {
        var key = storage.key(i);
        if (key && key.startsWith(member)) storage.removeItem(key);
      }
    }
    return {
      enabled: enabled,
      enable: function (value) {
        if (!storage) return;
        if (!value) clearMember();
        storage.setItem(preference, value ? 'on' : 'off');
      },
      put: function (text, id) {
        if (!enabled()) return false;
        storage.setItem(mineKey(id), JSON.stringify({ text: text, at: now(), id: id }));
        return true;
      },
      saved: function (id) { if (storage) storage.removeItem(mineKey(id)); },
      discard: function (item) {
        // 預覽後若另一分頁仍在編輯，不移除更新過的資料。
        if (list().some(function (entry) {
          return entry.key === item.key && entry.at === item.at && entry.text === item.text;
        })) storage.removeItem(item.key);
      },
      list: list,
    };
  }

  // 此層在 autosave.inOrder 之內運作。上一筆回應確認版本後，下一筆才帶入它的 token。
  function createGuard(text, version, options) {
    var blocked = null;
    function reset(value, token) {
      blocked = null;
      text = value;
      version = token;
    }
    function conflict(error) {
      if (!error || error.code !== 'content_conflict' || typeof error.current_content !== 'string'
          || typeof error.current_version !== 'string') return;
      blocked = new Response(JSON.stringify({ error: error }), { status: 409, headers: { 'Content-Type': 'application/json' } });
      options.conflict(error);
    }
    function expected() { return version ? { expected_content_version: version } : { expected_content: text }; }
    function write(data, submit) {
      if (blocked) return Promise.resolve(blocked.clone());
      return submit(Object.assign({}, data, expected())).then(function (response) {
        if (response.ok) {
          var confirmed = response.headers.get('X-Content-Version');
          // 登入逾時時 fetch 可能跟隨重新導向取得 200 的登入頁，不能視為存檔成功。
          if (!confirmed) throw new Error('Missing content version');
          reset(data.content, confirmed);
          options.saved(text);
        } else if (response.status === 409) {
          return response.clone().json().then(function (payload) {
            conflict(payload.error);
            return response;
          });
        }
        return response;
      });
    }
    return {
      write: write, reset: reset, current: function () { return text; },
      expected: expected, conflict: conflict, blocked: function () { return !!blocked; },
    };
  }

  function mountDraft(options) {
    var cfg = options.cfg, editor = $('content-editor'), store, candidate, conflict;
    var notice = $('studio-draft-note'), view = $('studio-draft-view'), dialog = $('studio-restore-dialog');
    var keep = $('studio-draft-keep'), discard = $('studio-draft-discard'), enable = $('studio-draft-enable');
    var timer, unavailable = false, pick, recovering;
    var guard = createGuard(editor.value, cfg.contentVersion, {
      saved: function (text) {
        if (text === editor.value) {
          clearTimeout(timer); timer = null;
          safe(function () { store.saved(); releaseDraft(); });
        }
      },
      conflict: function (error) {
        conflict = error;
        persist();
        render();
        options.onChange();
        notice.scrollIntoView({ block: 'center' });
      },
    });

    function safe(fn) {
      try { fn(); } catch (_) { unavailable = true; render(); }
    }
    function releaseDraft() {
      if (!recovering) return;
      store.discard(recovering);
      recovering = null;
    }
    function refresh() {
      candidate = null;
      safe(function () {
        var existing = store.list();
        if (!enable.checked) return;
        candidate = existing.find(function (entry) { return entry.text !== guard.current(); });
      });
      render();
    }
    function render() {
      notice.hidden = !(conflict || candidate || unavailable);
      notice.querySelector('span').textContent = conflict ? notice.dataset.conflict
        : candidate ? notice.dataset.found : notice.dataset.unavailable;
      view.hidden = !(candidate || conflict);
    }
    function persist() {
      clearTimeout(timer); timer = null;
      if (!enable.checked || (editor.readOnly && !conflict)) return;
      safe(function () { if (store.put(editor.value)) releaseDraft(); });
    }
    safe(function () {
      store = createDraftStore(window.localStorage, cfg, options.session || Date.now() + '-' + Math.random());
      enable.checked = store.enabled();
    });
    if (unavailable) enable.disabled = true;
    enable.addEventListener('change', function () {
      safe(function () { store.enable(enable.checked); });
      if (enable.checked && editor.value !== guard.current()) persist();
      refresh();
    });
    window.addEventListener('storage', function (event) {
      if (event.key !== 'texere.keepDrafts.' + cfg.userId) return;
      safe(function () { enable.checked = store.enabled(); });
      if (!enable.checked && dialog.open && !conflict) { dialog.close(); pick = null; }
      refresh();
    });
    editor.addEventListener('input', function () {
      clearTimeout(timer);
      timer = setTimeout(persist, 120);
    });
    function finishPending() { if (timer != null) persist(); }
    window.addEventListener('pagehide', finishPending);
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'hidden') finishPending();
    });
    view.addEventListener('click', function () {
      refresh();
      if ((!conflict && !candidate) || options.busy()) return;
      pick = conflict ? { text: editor.value, conflict: conflict } : candidate;
      pick.before = editor.value;
      var remote = conflict ? conflict.current_content : editor.value;
      $('studio-restore-time').textContent = conflict ? notice.dataset.conflict : new Date(pick.at).toLocaleString('zh-TW');
      discard.textContent = conflict ? discard.dataset.server : discard.dataset.discard;
      window.Texere.revisions.renderChanges($('studio-restore-preview'), remote, pick.text);
      dialog.showModal();
    });
    function resolve(useLocal) {
      if (!pick || options.busy()) return;
      var selected = pick;
      options.settled(cfg.urls.chapter).then(function () {
        if (dialog.open && pick === selected) apply(useLocal, selected);
      });
    }
    function apply(useLocal, selection) {
      dialog.close();
      if (selection.before !== editor.value || selection.conflict !== conflict) { refresh(); return; }
      if (selection.conflict) {
        guard.reset(selection.conflict.current_content, selection.conflict.current_version);
        conflict = undefined;
      } else {
        refresh();
        if (!candidate || candidate.key !== selection.key || candidate.at !== selection.at || candidate.text !== selection.text) return;
        if (useLocal) recovering = selection;
        else safe(function () { store.discard(selection); });
      }
      if (selection.conflict || useLocal) {
        options.apply(useLocal ? selection.text : guard.current());
        persist();
      }
      pick = null;
      refresh();
    }
    dialog.addEventListener('close', function () {
      pick = null;
      $('studio-restore-preview').replaceChildren();
    });
    discard.addEventListener('click', function () { resolve(false); });
    keep.addEventListener('click', function () { resolve(true); });
    refresh();
    return guard;
  }

  function movedOrder(ids, selected, before) {
    var keep = ids.filter(function (id) { return !selected.has(id); });
    var insert = keep.indexOf(before);
    if (insert < 0) insert = keep.length;
    return keep.slice(0, insert).concat(ids.filter(function (id) { return selected.has(id); }), keep.slice(insert));
  }

  function mountManager(options) {
    var list = document.querySelector('[data-chapter-list]'), manager = $('studio-manager');
    var search = $('studio-chapter-search'), results = $('studio-manager-list'), selectAll = $('studio-select-visible');
    var volume = $('studio-volume-name'), move = $('studio-order-before');
    var status = manager.querySelector('.studio-manager-status'), apply = $('studio-volume-apply');
    var collapsed = new Set(), checked = new Set(), busy = false, rows = [];
    function links() { return Array.from(list.querySelectorAll('[data-chapter-item]')); }
    function id(link) { return Number(link.dataset.chapterItem); }
    function label(link) {
      return link.querySelector('[data-ch-no]').textContent + '　' + link.querySelector('[data-ch-title]').textContent;
    }
    function headings() {
      list.querySelectorAll('[data-volume-toggle]').forEach(function (button) { button.remove(); });
      var groups = [];
      links().forEach(function (link) {
        link.hidden = false;
        var name = link.dataset.chVolume;
        var group = groups[groups.length - 1];
        if (!group || group.name !== name) { group = { name: name, items: [] }; groups.push(group); }
        group.items.push(link);
      });
      if (!groups.some(function (group) { return group.name; })) return;
      groups.forEach(function (group) {
        var first = group.items[0], key = first.dataset.chapterItem;
        var button = document.createElement('button');
        button.type = 'button'; button.dataset.volumeToggle = key;
        button.textContent = (group.name || manager.dataset.unset) + ' · ' + group.items.length;
        function toggle() {
          button.setAttribute('aria-expanded', String(!collapsed.has(key)));
          group.items.forEach(function (link) { link.hidden = collapsed.has(key); });
        }
        toggle();
        button.addEventListener('click', function () {
          if (collapsed.has(key)) collapsed.delete(key); else collapsed.add(key);
          toggle();
        });
        list.insertBefore(button, first);
      });
    }
    function selection() {
      var visible = rows.filter(function (item) { return !item.row.hidden; });
      var selected = visible.filter(function (item) { return checked.has(item.id); });
      selectAll.checked = visible.length > 0 && selected.length === visible.length;
      selectAll.indeterminate = selected.length > 0 && selected.length < visible.length;
      selectAll.disabled = !visible.length || busy;
      $('studio-no-results').hidden = visible.length > 0;
      $('studio-select-count').textContent = manager.dataset.selected.replace('{n}', checked.size);
      $('studio-deselect').disabled = !checked.size || busy;
      manager.querySelector('fieldset').disabled = !checked.size || busy;
      apply.disabled = !volume.value.trim();
      var old = move.value;
      move.replaceChildren(new Option(manager.dataset.end, ''));
      rows.forEach(function (item) { if (!checked.has(item.id)) move.add(new Option(item.name, String(item.id))); });
      move.value = old;
      if (move.selectedIndex < 0) move.selectedIndex = 0;
    }
    function filter() {
      var q = search.value.trim().toLocaleLowerCase();
      rows.forEach(function (item) {
        item.row.hidden = !item.query.includes(q);
        item.box.checked = checked.has(item.id);
      });
      selection();
    }
    function render() {
      var names = new Set();
      results.replaceChildren();
      rows = links().map(function (link, index) {
        var row = document.createElement('div'), box = document.createElement('input');
        var open = document.createElement('a'), info = document.createElement('span');
        var key = id(link), name = label(link), group = link.dataset.chVolume;
        box.type = 'checkbox'; box.setAttribute('aria-label', name); box.dataset.chapterSelect = key;
        box.addEventListener('change', function () {
          if (box.checked) checked.add(key); else checked.delete(key);
          selection();
        });
        open.href = link.getAttribute('href'); open.textContent = name;
        open.addEventListener('click', function (event) {
          if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button > 0) return;
          event.preventDefault();
          if (!busy) { manager.close(); link.click(); }
        });
        info.textContent = group || manager.dataset.unset;
        if (group) names.add(group);
        row.append(box, open, info); results.appendChild(row);
        return { id: key, name: name, row: row, box: box,
          query: [index + 1, name, group, link.querySelector('[data-ch-tag]').textContent].join(' ').toLocaleLowerCase() };
      });
      $('studio-volumes').replaceChildren();
      names.forEach(function (name) { $('studio-volumes').appendChild(new Option(name, name)); });
      filter();
    }
    function open() {
      checked.clear(); search.value = volume.value = status.textContent = '';
      render(); manager.showModal(); search.focus();
    }
    function change(kind) {
      if (busy || !checked.size || options.busy()) return;
      var chosen = new Set(checked);
      var target = Number(move.value), name = kind === 'clear' ? '' : volume.value.trim();
      var items = links(), ordered = movedOrder(items.map(id), chosen, target);
      busy = true;
      manager.querySelector('[data-tool-close]').disabled = true;
      status.textContent = options.cfg.texts.saveSaving; status.dataset.error = 'false';
      results.inert = true;
      selection();
      options.flush().then(function (done) {
        if (!done) throw new Error(options.cfg.texts.saveFailed);
        var volumes = {};
        items.forEach(function (item) {
          if (chosen.has(id(item))) volumes[id(item)] = item.dataset.chVolume || '';
        });
        return options.update(kind === 'move' ? ordered : null, Array.from(chosen), name, items.map(id), volumes);
      }).then(function (data) {
        if (kind === 'move') {
          var byId = new Map(items.map(function (item) { return [id(item), item]; }));
          ordered.forEach(function (key) { list.appendChild(byId.get(key)); });
          options.relabel(data.chapters);
        } else {
          items.forEach(function (link) { if (chosen.has(id(link))) link.dataset.chVolume = data.volume; });
          headings();
        }
        checked.clear();
        volume.value = '';
        status.textContent = manager.dataset.saved;
        render();
      }).catch(function (error) {
        status.dataset.error = 'true'; status.textContent = error.message || options.cfg.texts.errNetwork;
      }).finally(function () {
        busy = false; manager.querySelector('[data-tool-close]').disabled = false; results.inert = false; selection();
      });
    }
    manager.addEventListener('cancel', function (event) { if (busy) event.preventDefault(); });
    $('studio-chapters').addEventListener('click', open);
    search.addEventListener('input', filter);
    volume.addEventListener('input', function () { apply.disabled = !volume.value.trim(); });
    selectAll.addEventListener('change', function () {
      rows.forEach(function (item) {
        if (!item.row.hidden) { if (selectAll.checked) checked.add(item.id); else checked.delete(item.id); }
      });
      filter();
    });
    $('studio-deselect').addEventListener('click', function () { checked.clear(); filter(); });
    apply.addEventListener('click', function () { change('assign'); });
    $('studio-volume-clear').addEventListener('click', function () { change('clear'); });
    $('studio-order-move').addEventListener('click', function () { change('move'); });
    headings();
    return { headings: headings, open: open };
  }

  function shortcut(event, focused) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.repeat) return '';
    if (focused && event.key === 'Escape') return 'exit';
    if (event.code === 'KeyK' && (event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey) return 'search';
    if (!event.altKey || !event.shiftKey || event.metaKey || event.ctrlKey) return '';
    return ({ KeyF: 'focus', KeyK: 'search', ArrowLeft: 'prev', ArrowRight: 'next' })[event.code] || '';
  }

  function keyboardHeight(viewport, layoutHeight) {
    // 縮放或網址列收合不算鍵盤。沒有 VisualViewport 時沿用 dvh 及瀏覽器的原生捲動。
    if (!viewport || viewport.scale > 1.05 || layoutHeight - viewport.height < 100) return 0;
    return Math.round(viewport.height);
  }

  function mountKeyboard(shell, editor, options) {
    var viewport = window.visualViewport;
    if (!viewport) return;
    var frame, active = false;
    function update() {
      frame = null;
      var height = document.activeElement === editor ? keyboardHeight(viewport, window.innerHeight) : 0;
      if (height) {
        shell.style.setProperty('--writing-height', height + 'px');
        shell.style.setProperty('--writing-keyboard', (window.innerHeight - height) + 'px');
        shell.style.setProperty('--writing-top', Math.max(0, viewport.offsetTop) + 'px');
        shell.classList.add('has-writing-keyboard');
        // 僅在鍵盤剛展開時把編輯框帶進可見範圍，之後保留手勢捲動與輸入法的選字位置。
        if (!active) editor.scrollIntoView({ block: 'start' });
      } else if (active) {
        shell.classList.remove('has-writing-keyboard');
        shell.style.removeProperty('--writing-height');
        shell.style.removeProperty('--writing-keyboard');
        shell.style.removeProperty('--writing-top');
        options.resize();
      }
      active = !!height;
    }
    function schedule() { if (!frame) frame = window.requestAnimationFrame(update); }
    viewport.addEventListener('resize', schedule);
    viewport.addEventListener('scroll', schedule);
    editor.addEventListener('focus', schedule);
    editor.addEventListener('blur', schedule);
    if (window.ResizeObserver) {
      // 首次輸入會展開儲存狀態，跨裝置提示也會自行收合。只有這些列改變高度才校正可見範圍。
      var bar = document.querySelector('.studio-focus-bar');
      var notes = new ResizeObserver(function () {
        if (!active || document.activeElement !== editor || !$('studio-draft-note').hidden) return;
        var rect = editor.getBoundingClientRect();
        if (rect.bottom > viewport.offsetTop + viewport.height || rect.top < viewport.offsetTop + bar.offsetHeight) {
          editor.scrollIntoView({ block: 'start' });
        }
      });
      notes.observe($('content-save-note'));
      notes.observe($('studio-sync-note'));
    }
    schedule();
  }

  function mount(options) {
    var grid = $('workspace-grid'), shell = grid.closest('.workspace-shell'), editor = $('content-editor');
    var focusButton = $('studio-focus'), focusBar = document.querySelector('.studio-focus-bar');
    var manager = mountManager(options), guard = mountDraft(options), focused = false;
    var save = $('studio-focus-save');
    var focusKey = 'texere:studio-focus:' + options.cfg.userId + ':' + options.cfg.chapterId;
    mountKeyboard(shell, editor, options);
    function setFocus(value) {
      if (value && options.busy()) return;
      focused = value;
      shell.classList.toggle('is-writing', focused);
      focusBar.hidden = !focused;
      focusButton.setAttribute('aria-pressed', String(focused));
      try {
        if (focused) window.sessionStorage.setItem(focusKey, '1');
        else window.sessionStorage.removeItem(focusKey);
      } catch (_) { /* 隱私模式仍可使用當頁的專注功能。 */ }
      if (focused) { options.edit(); syncFocusBar(); }
      else focusButton.focus({ preventScroll: true });
      options.resize();
      if (focused && !shell.classList.contains('has-writing-keyboard')
          && (!editor.selectionStart || editor.scrollHeight <= window.innerHeight)) {
        shell.scrollIntoView({ block: 'start' });
      }
    }
    focusButton.addEventListener('click', function () { setFocus(true); });
    $('studio-focus-exit').addEventListener('click', function () { setFocus(false); });
    save.addEventListener('click', async function () {
      if (save.disabled) return;
      save.disabled = true;
      try {
        if (!await options.flush()) {
          if (guard.blocked()) $('studio-draft-view').click();
          else if (!$('studio-field-view').parentElement.hidden) {
            setFocus(false);
            $('studio-field-view').click();
          }
        }
      } finally { save.disabled = false; }
    });
    $('studio-shortcuts').addEventListener('click', function () { $('studio-keys-dialog').showModal(); });
    document.querySelectorAll('[data-tool-close]').forEach(function (button) {
      button.addEventListener('click', function () { button.closest('dialog').close(); });
    });
    document.addEventListener('keydown', function (event) {
      if (grid.dataset.tab !== 'write' || document.querySelector('dialog[open], .dialog-backdrop:not([hidden])')) return;
      var action = shortcut(event, focused);
      if (!action) return;
      event.preventDefault();
      if (action === 'exit' || action === 'focus') setFocus(!focused);
      else if (action === 'search') manager.open();
      else if (!options.busy()) {
        var entries = options.cfg.chapters;
        var at = entries.findIndex(function (entry) { return entry.id === options.cfg.chapterId; });
        var chapter = entries[at + (action === 'next' ? 1 : -1)];
        if (chapter) document.querySelector('[data-chapter-item="' + chapter.id + '"]').click();
      }
    });
    function syncFocusBar() {
      var count = $('content-editor-count');
      $('studio-focus-count').textContent = count.dataset.words + ' ' + options.cfg.texts.wordsSuffix;
      $('studio-focus-count').title = count.textContent;
      var status = $('workspace-save-status');
      save.dataset.saveState = status.parentElement.dataset.saveState;
      save.querySelector('span').textContent = save.dataset.saveState === 'ready' ? save.title : status.textContent;
      save.setAttribute('aria-label', save.title + ' · ' + status.textContent);
    }
    var observer = new MutationObserver(syncFocusBar);
    ['content-editor-count', 'workspace-save-status'].forEach(function (id) {
      observer.observe($(id), { childList: true, subtree: true, characterData: true });
    });
    editor.addEventListener('focus', function () { if (focused) options.resize(); });
    document.querySelector('[data-studio-tools]').hidden = false;
    var resume = false;
    try { resume = window.sessionStorage.getItem(focusKey) === '1'; } catch (_) {}
    if (resume && grid.dataset.tab === 'write') setFocus(true);
    return { guard: guard, headings: manager.headings };
  }
  return { createDraftStore: createDraftStore, createGuard: createGuard, movedOrder: movedOrder,
    shortcut: shortcut, keyboardHeight: keyboardHeight, mount: mount };
});
