/* AI 故事構想：明確要求才付費，保留每個項目的構想與請求識別碼。 */
(function (root, factory) {
  'use strict';
  var ideas = factory();
  if (typeof module === 'object' && module.exports) module.exports = ideas;
  else (root.Texere = root.Texere || {}).ideaPanel = ideas;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var defaults = {
    loading: '正在依目前設定整理構想…',
    idle: '需要靈感時再取得 5 個構想，也可以直接寫要求並補完。',
    generate: '取得 5 個構想・最多 {cost} credits',
    refresh_paid: '重新構思・最多 {cost} credits',
    refresh: '重新產生',
    initial_cost: '首次產生預估 {cost} credits',
    cached: '已保留先前構想，重開不會再次扣費',
    no_ideas: '這次沒有可用構想，可以重新產生。',
    insert: '插入提示',
    reason: '呼應目前設定',
    inserted: '已加入提示，可以繼續修改。',
    failed: '構想未能完成，原有提示不受影響。',
    not_charged: '未能取得構想，這次未扣款。輸入內容仍會保留。',
    refunded: '未能完成這批構想，預扣 credit 已退回。輸入內容仍會保留。',
    unconfirmed: '尚未確認構想結果與扣款狀態，請查看同批結果；原稿仍會保留。',
    connection: '連線中斷，尚未確認結果。請重試取得結果，不會重複計費。',
    retry: '重試',
    pending: '構想仍在處理，可以稍後查看結果。',
    check_result: '查看結果',
    stale: '設定已更新，請重新產生符合目前設定的構想。',
    ready: '{count} 個構想',
    cost: '本次 {cost} credits',
    too_long: '加入後會超過提示上限，請先整理原稿。',
    unavailable: '目前無法插入或產生構想，請稍後再試。',
  };

  /* 設定快照只用來判斷「設定有沒有變」：長快照存指紋就夠，整份設定與正文不必寫進分頁暫存。
     短字串原樣保留；舊分頁裡存著的長快照讀回時同樣換成指紋，仍能正確比對。 */
  function compact(value) {
    if (value.length <= 64) return value;
    var a = 0xdeadbeef, b = 0x41c6ce57;
    for (var i = 0; i < value.length; i += 1) {
      var code = value.charCodeAt(i);
      a = Math.imul(a ^ code, 2654435761);
      b = Math.imul(b ^ code, 1597334677);
    }
    a = Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909);
    b = Math.imul(b ^ (b >>> 16), 2246822507) ^ Math.imul(a ^ (a >>> 13), 3266489909);
    return value.length + ':' + (a >>> 0).toString(16) + (b >>> 0).toString(16);
  }

  function create(options) {
    var panel = options.panel;
    var doc = panel.ownerDocument;
    var win = doc.defaultView;
    var state = panel.querySelector('#ai-fill-ideas-state');
    var list = panel.querySelector('#ai-fill-ideas-list');
    var refresh = panel.querySelector('#ai-fill-ideas-refresh');
    var error = panel.querySelector('#ai-fill-ideas-error');
    var cost = panel.querySelector('#ai-fill-ideas-cost');
    var texts = Object.assign({}, defaults, options.texts || {});
    var prefix = 'texere.aiFillIdeas.v1.' + encodeURIComponent(String(options.userId))
      + '.' + encodeURIComponent(String(options.bookId)) + '.';
    var entries = new Map();
    var active = null;
    var busy = false;

    if (typeof win.matchMedia === 'function' && win.matchMedia('(max-width: 960px)').matches) panel.open = false;

    function format(value, values) {
      return String(value).replace(/\{(\w+)\}/g, function (match, name) {
        return Object.prototype.hasOwnProperty.call(values, name) ? values[name] : match;
      });
    }
    function keyOf(descriptor) { return prefix + encodeURIComponent(String(descriptor.key)); }
    function snapshotOf(descriptor) { return compact(String(descriptor.snapshotKey == null ? '' : descriptor.snapshotKey)); }
    function descriptorRecord(descriptor) {
      return { key: String(descriptor.key), scope: descriptor.scope, resourceId: descriptor.resourceId,
        snapshotKey: snapshotOf(descriptor), context: descriptor.context };
    }
    function billingState(value) {
      return ['not_charged', 'reserved', 'charged', 'refunded'].indexOf(value) !== -1 ? value : 'unknown';
    }
    function normalizedIdeas(value) {
      if (!Array.isArray(value) || value.length > 5) return null;
      var result = [];
      for (var i = 0; i < value.length; i += 1) {
        var idea = value[i];
        var prompt = idea && (typeof idea.prompt === 'string' ? idea.prompt : idea.text);
        if (!idea || typeof idea.title !== 'string' || !idea.title.trim() || typeof prompt !== 'string' || !prompt.trim()) return null;
        result.push({ title: idea.title, prompt: prompt, reason: typeof idea.reason === 'string' ? idea.reason : '' });
      }
      return result;
    }
    function read(descriptor) {
      var key = keyOf(descriptor);
      if (entries.has(key)) return entries.get(key);
      try {
        var saved = JSON.parse(win.sessionStorage.getItem(key));
        if (!saved || saved.version !== 1 || typeof saved.snapshotKey !== 'string' ||
            typeof saved.prompt !== 'string' || typeof saved.requestKey !== 'string' || !saved.requestKey ||
            typeof saved.attemptKey !== 'string' || !saved.attemptKey ||
            ['ready', 'pending', 'error'].indexOf(saved.state) === -1) return null;
        var storedDescriptor = saved.descriptor;
        if (!storedDescriptor || typeof storedDescriptor !== 'object' || storedDescriptor.key !== String(descriptor.key) ||
            storedDescriptor.scope !== descriptor.scope || String(storedDescriptor.resourceId) !== String(descriptor.resourceId)) return null;
        var ideas = normalizedIdeas(saved.ideas);
        if (!ideas) return null;
        var entry = {
          key: key, descriptor: Object.assign({}, descriptor, storedDescriptor, { key: descriptor.key }),
          snapshotKey: compact(saved.snapshotKey),
          ideasSnapshot: compact(typeof saved.ideasSnapshot === 'string' ? saved.ideasSnapshot : saved.snapshotKey),
          prompt: saved.prompt, requestKey: saved.requestKey, attemptKey: saved.attemptKey, state: saved.state, ideas: ideas,
          contextVersion: typeof saved.contextVersion === 'string' ? saved.contextVersion : '',
          cost: Number.isFinite(saved.cost) && saved.cost >= 0 ? saved.cost : null,
          cached: !!saved.cached, retryable: !!saved.retryable,
          billingState: billingState(saved.billingState),
          error: typeof saved.error === 'string' ? saved.error : '', promise: null,
        };
        entries.set(key, entry);
        return entry;
      } catch (_) { return null; }
    }
    function persist(entry) {
      try {
        win.sessionStorage.setItem(entry.key, JSON.stringify({
          version: 1, descriptor: descriptorRecord(entry.descriptor), snapshotKey: entry.snapshotKey,
          ideasSnapshot: entry.ideasSnapshot, prompt: entry.prompt, requestKey: entry.requestKey, attemptKey: entry.attemptKey,
          state: entry.state === 'loading' ? 'pending' : entry.state, ideas: entry.ideas,
          contextVersion: entry.contextVersion, cost: entry.cost, cached: entry.cached,
          retryable: entry.retryable, error: entry.error,
          billingState: entry.billingState,
        }));
      } catch (_) { /* 卡片與請求仍保留於此頁；後端識別碼繼續防止同一請求重複計費。 */ }
    }
    function estimated(descriptor) {
      try {
        var value = typeof options.estimateCost === 'function' ? options.estimateCost(descriptor) : options.estimateCost;
        return Number.isFinite(value) && value >= 0 ? value.toLocaleString('zh-TW') : '—';
      } catch (_) { return '—'; }
    }
    function stale(entry) {
      return !!active && entry.ideas.length > 0 && entry.ideasSnapshot !== snapshotOf(active.descriptor);
    }
    function retryAction(entry) {
      if (!active) return false;
      return entry.state === 'pending' || (entry.state === 'error' && entry.retryable);
    }
    function failureState(entry) {
      if (entry.billingState === 'not_charged') return texts.not_charged;
      if (entry.billingState === 'refunded') return texts.refunded;
      return texts.unconfirmed;
    }
    function render() {
      if (!active) return;
      var entry = active.entry;
      var isStale = stale(entry);
      var loading = entry.state === 'loading';
      panel.dataset.state = loading ? 'loading' : (isStale ? 'stale' : entry.state);
      panel.setAttribute('aria-busy', String(loading));
      state.textContent = loading ? texts.loading : (entry.state === 'pending' ? texts.pending :
        (entry.state === 'error' ? failureState(entry) : (isStale ? texts.stale :
          (entry.state === 'idle' ? texts.idle : (entry.ideas.length ? format(texts.ready, { count: entry.ideas.length }) : texts.no_ideas)))));
      var canRetry = retryAction(entry);
      refresh.textContent = canRetry ? (entry.state === 'pending' ? texts.check_result : texts.retry) :
        format(entry.state === 'idle' ? texts.generate : texts.refresh_paid, { cost: estimated(active.descriptor) });
      refresh.disabled = busy || loading;
      cost.textContent = entry.state === 'ready' && (active.fromCache || entry.cached) ? texts.cached : (entry.state === 'ready' && entry.cost !== null
        ? format(texts.cost, { cost: entry.cost.toLocaleString('zh-TW') })
        : format(texts.initial_cost, { cost: estimated(active.descriptor) }));
      var message = active.message !== null ? active.message : entry.error;
      var tone = active.message !== null && active.messageTone === 'success' ? 'success' : 'error';
      error.textContent = message;
      error.hidden = !message;
      error.dataset.tone = tone;
      error.setAttribute('role', tone === 'success' ? 'status' : 'alert');
      list.replaceChildren();
      entry.ideas.forEach(function (idea) {
        var card = doc.createElement('li'); card.className = 'prompt-idea-card';
        var title = doc.createElement('h3'); title.className = 'prompt-idea-title'; title.textContent = idea.title;
        var body = doc.createElement('p'); body.className = 'prompt-idea-body'; body.textContent = idea.prompt;
        card.append(title, body);
        if (idea.reason) {
          var reason = doc.createElement('p'); reason.className = 'prompt-idea-reason';
          var reasonLabel = doc.createElement('span'); reasonLabel.className = 'prompt-idea-reason-label';
          reasonLabel.textContent = texts.reason;
          reason.append(reasonLabel, doc.createTextNode((texts.reason ? '：' : '') + idea.reason));
          card.appendChild(reason);
        }
        var insert = doc.createElement('button'); insert.type = 'button'; insert.className = 'prompt-idea-insert';
        insert.setAttribute('data-ai-fill-idea-insert', ''); insert.textContent = texts.insert;
        insert.disabled = busy || isStale;
        insert.addEventListener('click', function () {
          if (!active || active.entry !== entry || busy || stale(entry)) return;
          var result;
          try { result = options.insertText(idea.prompt); }
          catch (_) { result = { ok: false }; }
          active.message = result && result.ok ? texts.inserted :
            (result && result.reason === 'tooLong' ? texts.too_long : texts.unavailable);
          active.messageTone = result && result.ok ? 'success' : 'error';
          render();
        });
        card.appendChild(insert); list.appendChild(card);
      });
    }
    function request(entry) {
      if (entry.state === 'loading') return entry.promise;
      entry.state = 'loading'; entry.error = ''; entry.retryable = false; entry.billingState = 'unknown';
      if (active && active.entry === entry) { active.message = null; active.messageTone = 'error'; active.fromCache = false; }
      persist(entry); render();
      var payload = { descriptor: entry.descriptor, prompt: entry.prompt, requestKey: entry.requestKey, attemptKey: entry.attemptKey };
      if (entry.contextVersion) payload.contextVersion = entry.contextVersion;
      entry.promise = Promise.resolve().then(function () { return options.request(payload); }).then(function (result) {
        if (!result || typeof result !== 'object') {
          entry.state = 'error'; entry.retryable = true; entry.error = texts.connection; return;
        }
        if (result && typeof result.contextVersion === 'string') entry.contextVersion = result.contextVersion;
        if (result && Number.isFinite(result.cost) && result.cost >= 0) entry.cost = result.cost;
        entry.billingState = billingState(result.billingState);
        entry.cached = !!(result && result.cached);
        if (result && result.pending) { entry.state = 'pending'; return; }
        var ideas = result && result.ok ? normalizedIdeas(result.ideas) : null;
        if (!ideas) {
          entry.state = 'error'; entry.retryable = !!(result && result.retryable);
          entry.error = result && Object.prototype.hasOwnProperty.call(result, 'error')
            ? String(result.error == null ? '' : result.error) : texts.failed;
          return;
        }
        entry.ideas = ideas; entry.ideasSnapshot = entry.snapshotKey; entry.state = 'ready';
      }).catch(function () {
        entry.state = 'error'; entry.retryable = true; entry.error = texts.connection;
      }).finally(function () {
        entry.promise = null;
        persist(entry);
        if (active && active.entry === entry) render();
      });
      return entry.promise;
    }
    function fresh(descriptor, previous) {
      var attemptKey;
      try { attemptKey = options.newRequestKey(); }
      catch (_) { if (active) { active.message = texts.unavailable; active.messageTone = 'error'; render(); } return null; }
      if (typeof attemptKey !== 'string' || !attemptKey) {
        if (active) { active.message = texts.unavailable; active.messageTone = 'error'; render(); } return null;
      }
      var entry = {
        key: keyOf(descriptor), descriptor: Object.assign({}, descriptor), snapshotKey: snapshotOf(descriptor),
        ideasSnapshot: previous ? previous.ideasSnapshot : snapshotOf(descriptor),
        prompt: String(options.getPrompt()), requestKey: attemptKey, attemptKey: attemptKey, state: 'new',
        ideas: previous ? previous.ideas : [], contextVersion: '', cost: null, cached: false,
        retryable: false, billingState: 'not_charged', error: '', promise: null,
      };
      entries.set(entry.key, entry);
      return entry;
    }
    function open(descriptor) {
      if (!descriptor || descriptor.key === undefined || descriptor.key === null) return false;
      var entry = read(descriptor);
      var fromCache = !!entry;
      if (!entry) {
        entry = {
          key: keyOf(descriptor), descriptor: Object.assign({}, descriptor), snapshotKey: snapshotOf(descriptor),
          ideasSnapshot: snapshotOf(descriptor), state: 'idle', ideas: [], cost: null, cached: false,
          retryable: false, billingState: 'not_charged', error: '', promise: null,
        };
        entries.set(entry.key, entry);
      }
      active = { descriptor: descriptor, entry: entry, fromCache: fromCache, message: null, messageTone: 'error' };
      render();
      return true;
    }
    function close() { active = null; }
    function setBusy(value) { busy = !!value; render(); }
    refresh.addEventListener('click', function () {
      if (!active || busy || active.entry.state === 'loading') return;
      if (retryAction(active.entry)) { request(active.entry); return; }
      var entry = fresh(active.descriptor, active.entry);
      if (!entry) return;
      active.entry = entry; request(entry);
    });
    return { open: open, close: close, setBusy: setBusy };
  }
  return { create: create };
});
