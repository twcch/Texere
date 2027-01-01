/* 工作台設定與章名。每個欄位只採信自己收到的版本，避免更新 A 時把未看過的 B 也標為已讀。 */
(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else (root.Texere = root.Texere || {}).studioFields = factory();
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function same(a, b) { return JSON.stringify(a) === JSON.stringify(b); }

  function create(options) {
    var byUrl = new Map(), fields = new Map(), conflicts = new Map();
    var store = options.store;
    function safely(action) {
      try { if (store) return action(); }
      catch (_) { if (options.unavailable) options.unavailable(); }
    }
    function changed() { if (options.changed) options.changed(); }
    function release(slot) {
      if (!slot.recovering) return;
      store.discard(slot.recovering);
      slot.recovering = null;
    }
    function persist(slot) {
      if (slot.transient) return;
      safely(function () {
        if (store.put(JSON.stringify(slot.read()), slot.id)) release(slot);
      });
    }
    function saved(slot) { safely(function () { store.saved(slot.id); release(slot); }); }
    function register(scope, id, url, field, slot) {
      var versions = options.cfg.fieldVersions[scope] || {};
      if (scope === 'character' || scope === 'prop') versions = versions[id] || {};
      if (!byUrl.has(url)) byUrl.set(url, new Map());
      slot.url = url;
      slot.field = field;
      slot.id = [scope, id, field].join('.');
      slot.version = versions[field];
      slot.original = slot.read();
      fields.set(slot.id, slot);
      byUrl.get(url).set(field, slot);
      return function () { persist(slot); };
    }
    function unregister(url) {
      var group = byUrl.get(url);
      if (!group) return;
      group.forEach(function (slot) {
        conflicts.delete(slot);
        fields.delete(slot.id);
        saved(slot);
      });
      byUrl.delete(url);
      changed();
    }
    function get(url, key) { return byUrl.has(url) && byUrl.get(url).get(key); }
    function expected(url, keys) {
      var result = {};
      keys.forEach(function (key) {
        var slot = get(url, key);
        if (!slot) return;
        if (slot.version) (result.expected_versions || (result.expected_versions = {}))[key] = slot.version;
        else (result.expected_fields || (result.expected_fields = {}))[key] = slot.original;
      });
      return result;
    }
    function reset(url, key, value, version) {
      var slot = get(url, key);
      if (!slot || conflicts.has(slot)) return;
      slot.version = version;
      slot.original = value;
      // 前一筆較慢的回應不能抹掉等待期間繼續編輯的內容。
      if (same(slot.read(), value)) saved(slot);
    }
    function conflict(url, error) {
      if (!error || error.code !== 'field_conflict' || !error.current_values || !error.current_versions) return;
      Object.keys(error.current_values).forEach(function (key) {
        var slot = get(url, key);
        if (!slot || !error.current_versions[key]) return;
        conflicts.set(slot, error);
        persist(slot);
      });
      changed();
    }
    function write(url, data, submit) {
      var keys = Object.keys(data).filter(function (key) { return get(url, key); });
      if (!keys.length) return submit(data);
      var blocked = keys.find(function (key) { return conflicts.has(get(url, key)); });
      // 重試時沿用 409，不再次向伺服器送出舊版。
      if (blocked) return Promise.resolve(new Response(JSON.stringify({
        error: conflicts.get(get(url, blocked)),
      }), { status: 409, headers: { 'Content-Type': 'application/json' } }));
      return submit(Object.assign({}, data, expected(url, keys))).then(function (response) {
        if (!response.ok && response.status !== 409) return response;
        return response.clone().json().then(function (payload) {
          if (response.ok) {
            if (!payload.field_versions || keys.some(function (key) { return !payload.field_versions[key]; })) {
              throw new Error('Missing field version');
            }
            keys.forEach(function (key) { reset(url, key, data[key], payload.field_versions[key]); });
          } else conflict(url, payload.error);
          return response;
        });
      });
    }
    function candidates() {
      var list = [];
      conflicts.forEach(function (error, slot) {
        list.push({ slot: slot, error: error, local: slot.read(), current: error.current_values[slot.field] });
      });
      var drafts = safely(function () { return store.enabled() && store.list(); }) || [];
      drafts.forEach(function (draft) {
        var slot = fields.get(draft.id);
        if (!slot || slot.transient || conflicts.has(slot)) return;
        var local;
        try { local = JSON.parse(draft.text); } catch (_) { return; }
        if (slot.valid ? !slot.valid(local) : typeof local !== 'string') return;
        var current = slot.read();
        if (!same(local, current)) list.push({ slot: slot, draft: draft, local: local, current: current });
      });
      return list;
    }
    function resolve(pick, local) {
      var slot = pick.slot;
      if (!fields.has(slot.id)) return false;
      if (pick.error) {
        if (conflicts.get(slot) !== pick.error || !same(slot.read(), pick.local)) return false;
        conflicts.delete(slot);
        slot.version = pick.error.current_versions[slot.field];
        slot.original = pick.current;
        options.cancel(slot);
        if (!local) saved(slot);
      } else {
        // 預覽期間若原分頁已繼續編輯、關閉暫存或草稿已過期，不可套用過時的選擇。
        if (!candidates().some(function (item) {
          return item.draft && item.draft.key === pick.draft.key && item.draft.at === pick.draft.at
            && item.draft.text === pick.draft.text && same(item.current, pick.current);
        })) return false;
      }
      // 暫存空間用盡時，先保留原本那一份，交給新分頁的本機暫存或伺服器接手後才刪除。
      if (pick.draft && local) slot.recovering = pick.draft;
      if (pick.error || local) slot.apply(local ? pick.local : pick.current, local);
      else safely(function () { store.discard(pick.draft); });
      changed();
      return true;
    }
    return {
      register: register, unregister: unregister, write: write, expected: expected, reset: reset,
      conflict: conflict, candidates: candidates, resolve: resolve,
      blocked: function () { return conflicts.size > 0; },
      original: function (url, key) { return get(url, key).original; },
      clear: function (url, key) { saved(get(url, key)); },
    };
  }

  function mount(options) {
    function $(id) { return document.getElementById('studio-field-' + id); }
    var note = $('note'), dialog = $('dialog'), select = $('select'), discard = $('discard');
    var choices = [], unavailable = false, store;
    try {
      store = window.Texere.studioTools.createDraftStore(window.localStorage,
        { userId: options.cfg.userId, bookId: options.cfg.bookId, fields: true }, options.session);
    } catch (_) { unavailable = true; }
    var fields = create({
      cfg: options.cfg, store: store, cancel: options.cancel,
      unavailable: function () { unavailable = true; render(); },
      changed: function () {
        refresh();
        options.onChange();
        if (fields.blocked()) note.scrollIntoView({ block: 'center' });
      },
    });
    function render() {
      note.hidden = !choices.length && !unavailable;
      $('view').hidden = !choices.length;
      note.querySelector('span').textContent = fields.blocked() ? note.dataset.conflict
        : choices.length ? note.dataset.found : note.dataset.unavailable;
    }
    function refresh() {
      // 其他欄位的回應可能在閱讀差異時到達，已顯示的選項不可被偷換。
      if (!dialog.open) choices = fields.candidates();
      render();
    }
    function preview() {
      var pick = choices[select.selectedIndex];
      if (!pick) return;
      var format = pick.slot.format || String;
      $('status').textContent = pick.error ? note.dataset.conflict : new Date(pick.draft.at).toLocaleString('zh-TW');
      $('current').textContent = pick.error ? $('current').dataset.server : $('current').dataset.current;
      discard.textContent = pick.error ? discard.dataset.server : discard.dataset.discard;
      window.Texere.revisions.renderChanges($('preview'), format(pick.current), format(pick.local));
    }
    function open() {
      refresh();
      if (!choices.length || options.busy()) return;
      select.replaceChildren();
      choices.forEach(function (pick, index) {
        var suffix = pick.error ? '' : ' · ' + new Date(pick.draft.at).toLocaleTimeString('zh-TW', {
          hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
        });
        select.add(new Option(pick.slot.label() + suffix, index));
      });
      preview();
      dialog.showModal();
    }
    function resolve(keep) {
      var pick = choices[select.selectedIndex];
      if (!pick || options.busy()) return;
      options.settled(pick.slot.url).then(function () {
        if (!dialog.open || pick !== choices[select.selectedIndex]) return;
        dialog.close();
        if (!fields.resolve(pick, keep)) { refresh(); return; }
        if (keep) options.flush().then(refresh, refresh);
      });
    }
    select.addEventListener('change', preview);
    dialog.addEventListener('close', function () {
      select.replaceChildren();
      $('preview').replaceChildren();
      refresh();
    });
    $('view').addEventListener('click', open);
    discard.addEventListener('click', function () { resolve(false); });
    $('keep').addEventListener('click', function () { resolve(true); });
    function syncPreference() {
      if (dialog.open) dialog.close();
      refresh();
    }
    document.getElementById('studio-draft-enable').addEventListener('change', function () {
      // studio-tools 管理偏好與全帳號清除，待同一輪 change 事件完成再重新讀取。
      Promise.resolve().then(syncPreference);
    });
    window.addEventListener('storage', function (event) {
      if (event.key === 'texere.keepDrafts.' + options.cfg.userId) syncPreference();
    });
    fields.refresh = refresh;
    return fields;
  }

  return { create: create, mount: mount };
});
