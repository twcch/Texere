/* 綴章 — 創作工作台前端邏輯。

   整頁只載入一次：六個分頁（全局設定、角色、物件、收益、內文撰寫、瀏覽全文）都在同一份
   HTML 裡，切換只是顯示與隱藏，之後的所有互動都走 API，不再重新載入頁面。
   伺服器把這一頁要用的東西一次組成 #studio-data 交過來（見 books.views.studio），
   文案也在裡面——營運端在後台改了字，這裡的按鈕與提示跟著變。

   幾個貫穿全檔的做法：
   * 欄位改完自動存，統一走 debounce()，同一個 key 後到的蓋掉先到的。
   * 生成走 SSE：邊收邊把字寫進畫面；開始前先拍一份快照（snapshotChapterUI），
     失敗或斷線時整個還原回去，不留半截殘稿在眼前。
   * 模型輸出一律以 textContent 寫入，不進 HTML。 */
(function () {
  'use strict';

  var cfg = JSON.parse(document.getElementById('studio-data').textContent);
  var T = cfg.texts;
  var limits = cfg.limits || {};

  function $(id) { return document.getElementById(id); }
  function fmt(template, vars) {
    return template.replace(/\{(\w+)\}/g, function (_, key) {
      return vars[key] !== undefined ? vars[key] : '{' + key + '}';
    });
  }
  function num(n) { return Number(n).toLocaleString(); }

  /* 共用編輯輔助（form-assist.js）。測試替身或舊頁面沒有時照常運作，只少了計數與焦點圈限。 */
  var assist = window.Texere.formAssist || null;
  // 每次載入一個編修工作階段：同一分頁 10 分鐘內的連續修改在伺服器合併成一筆版本。
  var editSession = (function () {
    try {
      return window.crypto && typeof window.crypto.randomUUID === 'function' ? window.crypto.randomUUID() : '';
    } catch (_) { return ''; }
  })();
  function withSession(payload) {
    if (editSession) payload.edit_session = editSession;
    return payload;
  }
  /* 長度上限與伺服器同單位（code point）；字數與計費規則相同，不計空白。 */
  function charCount(value) {
    return assist ? assist.countChars(value) : Array.from(String(value || '')).length;
  }
  function wordCount(value) {
    return assist ? assist.countWords(value) : String(value || '').replace(/\s+/g, '').length;
  }
  function sessionStore() {
    try { return window.sessionStorage || null; } catch (_) { return null; }
  }
  function readSession(key) {
    var store = sessionStore();
    try { return store ? store.getItem(key) : null; } catch (_) { return null; }
  }
  function writeSession(key, value) {
    var store = sessionStore();
    try {
      if (!store) return false;
      if (value === null) store.removeItem(key);
      else store.setItem(key, value);
      return true;
    } catch (_) { return false; }
  }
  function refreshDocumentTitle() {
    document.title = cfg.bookTitle + '・' + cfg.chapterDisplayNo + ' — ' + cfg.siteName;
  }
  function applyBookState(data) {
    if (data.title !== undefined) {
      document.querySelectorAll('[data-book-title]').forEach(function (el) {
        el.textContent = data.title;
        el.setAttribute('title', data.title);
      });
      cfg.bookTitle = data.title;
      refreshDocumentTitle();
    }
    if (data.is_public !== undefined) {
      $('pub-tag').className = 'tag ' + (data.is_public ? 'tag-accent' : 'tag-neutral');
      $('pub-tag').textContent = data.is_public ? T.public : T.private;
      $('fin-tag').className = 'tag ' + (data.is_finished ? 'tag-accent' : 'tag-outline');
      $('fin-tag').textContent = data.is_finished ? T.finished : T.serial;
    }
    if (data.genre !== undefined) {
      $('genre-tag').textContent = data.genre;
      $('genre-tag').hidden = !data.genre;
    }
  }
  var entityRetryHandlers = [];
  function retrySucceeded(method, url, payload, response) {
    return readJSON(response.clone()).then(function (result) {
      var data = result.data;
      if (url === cfg.urls.chapter) {
        if (payload.content !== undefined && payload.content === contentEditor.value) {
          applyContentState(data);
          setSaveNote(fmt(T.contentSaved, { n: num(data.word_count) }), false);
        }
        if (payload.title !== undefined) applyChapterTitle(data.title);
        applyPublicationState(data);
      }
      if (url === cfg.urls.book) applyBookState(data);
      if (url === cfg.urls.chapterOrder && data.chapters) applyChapterOrder(data.chapters);
      entityRetryHandlers.forEach(function (handle) { handle(url, data); });
      bookLoaded = false;
    });
  }

  var touched = false;
  /* 不能送出的欄位（空白書名、超過長度上限）：保留原文、不排入自動儲存，存檔指示顯示第一個原因。 */
  var invalidFields = new Map();
  function firstInvalid() {
    var first = null;
    invalidFields.forEach(function (entry) { if (!first) first = entry; });
    return first;
  }
  function setInvalid(key, field, message) {
    invalidFields.set(key, { field: field, message: message });
    if (field && typeof field.setAttribute === 'function') field.setAttribute('aria-invalid', 'true');
    showSaveState(lastSaveState);
  }
  function clearInvalid(key) {
    var entry = invalidFields.get(key);
    if (!entry) return;
    invalidFields.delete(key);
    if (entry.field && typeof entry.field.setAttribute === 'function') entry.field.setAttribute('aria-invalid', 'false');
    showSaveState(lastSaveState);
  }
  function saveBlockedMessage() {
    var invalid = firstInvalid();
    return invalid ? invalid.message : T.saveFailed;
  }
  function focusFirstInvalid() {
    var invalid = firstInvalid();
    if (invalid && invalid.field && typeof invalid.field.focus === 'function') invalid.field.focus();
  }
  function overLimitMessage(limit) {
    return fmt(T.fieldOverLimit || '{limit}', { limit: num(limit) });
  }
  /* 超過上限時取消該欄的排程、標示原因；回到上限內才允許排入自動儲存。 */
  function withinLimit(key, field, limit) {
    if (limit && charCount(field.value) > limit) {
      cancelDebounce(key);
      setInvalid(key, field, overLimitMessage(limit));
      return false;
    }
    clearInvalid(key);
    return true;
  }
  var lastSaveState = { queued: 0, pending: 0, failed: 0 };
  function showSaveState(state) {
    lastSaveState = state;
    var status = $('workspace-save-status');
    var retry = $('workspace-save-retry');
    if (!status) return;
    if (state.queued || state.pending || state.failed) touched = true;
    var invalid = firstInvalid();
    var name = invalid ? 'invalid' : state.failed ? 'failed'
      : state.pending ? 'saving'
      : state.queued ? 'pending' : touched ? 'saved' : 'ready';
    var labels = {
      ready: T.saveReady, pending: T.savePending, saving: T.saveSaving,
      saved: T.saveSaved, failed: T.saveFailed,
      invalid: invalid ? invalid.message : T.bookTitleRequired,
    };
    // 只在文字真的改變時寫入，避免螢幕報讀器在每次按鍵重複播報同一句。
    if (status.textContent !== labels[name]) status.textContent = labels[name];
    if (status.parentElement) status.parentElement.dataset.saveState = name;
    if (retry) retry.hidden = !!invalid || !state.failed;
    // 存檔恢復正常時，清掉先前「尚未儲存」的錯誤提示，不讓過期訊息留在畫面上。
    if (name === 'saved' || name === 'ready') clearSaveErrors();
  }

  /* 同一資源的設定、正文與重試依序寫入，避免較慢的舊請求覆蓋新值。
     不同資源保留並行；角色 AI 註記的合併佇列也透過此入口送出。 */
  var send = window.Texere.http.createClient({ csrf: cfg.csrf });
  var resourceWriteChains = new Map();
  function sendStudioRequest(method, url, data, init) {
    if (method !== 'PATCH' && method !== 'PUT') {
      return init === undefined ? send(method, url, data) : send(method, url, data, init);
    }
    var writing = (resourceWriteChains.get(url) || Promise.resolve()).catch(function () {}).then(function () {
      return send(method, url, data);
    });
    resourceWriteChains.set(url, writing);
    function clear() { if (resourceWriteChains.get(url) === writing) resourceWriteChains.delete(url); }
    writing.then(clear, clear);
    return writing;
  }

  /* Coordinator 即時追蹤包含排隊等待的 HTTP Promise，匯出／導航會等最新正文。 */
  var saves = window.Texere.autosave.createCoordinator(
    sendStudioRequest,
    {
      // 複製作品是一次性的建立動作，不可由共用排程在離頁時重送。
      exclude: function (method, url) {
        return url === cfg.urls.duplicate_book;
      },
      // 排序與單選設定失敗後畫面已還原，不可在離頁時自動重送舊值。
      retryable: function (method, url, data) {
        if ([cfg.urls.chapterOrder, cfg.urls.characterOrder, cfg.urls.propOrder].indexOf(url) !== -1) return false;
        return !(url === cfg.urls.book && data && ['default_model_id', 'genre_id', 'is_public', 'is_finished']
          .some(function (key) { return Object.prototype.hasOwnProperty.call(data, key); }));
      },
      pending: function () { return Object.values(characterAiNoteSaveChains); },
      onStateChange: showSaveState,
      onRetrySuccess: retrySucceeded,
    }
  );
  var api = saves.request;
  var readJSON = window.Texere.http.readJSON;
  var errorOf = window.Texere.http.errorOf;
  var debounce = saves.debounce;
  var cancelDebounce = saves.cancel;

  function flushEdits() {
    if (invalidFields.size) {
      // 其他合法欄位照常送出；有欄位不能存時仍回報失敗，導航、生成與匯出因此停下。
      return saves.flush().catch(function () { return false; }).then(function () { return false; });
    }
    return saves.flush().then(function (done) {
      if (!done || invalidFields.size) return false;
      // 續寫位置也要先存好，離開後回來才會停在同一章與分頁。
      return (workspaceVisitChain || Promise.resolve()).then(function () { return true; });
    });
  }

  function hasUnsavedEdits() {
    return invalidFields.size || lastSaveState.queued || lastSaveState.pending || lastSaveState.failed;
  }
  window.addEventListener('beforeunload', function (event) {
    // 串流進行中離開也提醒：連線會中斷，已送出的文字仍會計費。等待伺服器確認結果時不再攔阻。
    if (!hasUnsavedEdits() && !(generating && !awaitingOutcome)) return;
    event.preventDefault();
    event.returnValue = '';
  });
  document.addEventListener('click', function (event) {
    if (event.defaultPrevented || (!hasUnsavedEdits() && !workspaceVisitPending) || event.ctrlKey || event.metaKey
        || event.shiftKey || event.altKey || event.button > 0) return;
    var link = event.target.closest('a[href]');
    if (!link || isTaskTopupLink(link) || link.hasAttribute('data-tab-link') || link.hasAttribute('download')
        || link.getAttribute('target') === '_blank') return;
    var href = link.getAttribute('href');
    if (!href || href.charAt(0) === '#') return;
    event.preventDefault();
    flushEdits().then(function (saved) {
      if (saved) window.location.href = href;
      else { showSaveError(saveBlockedMessage()); focusFirstInvalid(); }
    }).catch(function () { showSaveError(T.saveFailed); });
  });

  /* Ctrl／Cmd+S：攔下瀏覽器的另存網頁，立即送出所有待存修改；組字中不觸發。 */
  document.addEventListener('keydown', function (event) {
    if (event.isComposing || event.keyCode === 229 || event.altKey || event.shiftKey) return;
    if (!(event.ctrlKey || event.metaKey) || String(event.key).toLowerCase() !== 's') return;
    event.preventDefault();
    flushEdits().then(function (saved) {
      if (!saved) { showSaveError(saveBlockedMessage()); focusFirstInvalid(); }
    }).catch(function () { showSaveError(T.saveFailed); });
  });
  /* 切到背景或關閉分頁前先送出排程中的修改；行動版 Safari 不一定觸發 beforeunload。 */
  function flushInBackground() {
    if (!lastSaveState.queued && !lastSaveState.pending && !lastSaveState.failed) return;
    saves.flush().catch(function () {});
  }
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') flushInBackground();
  });
  window.addEventListener('pagehide', flushInBackground);

  var saveRetry = $('workspace-save-retry');
  if (saveRetry) saveRetry.addEventListener('click', function () {
    saveRetry.disabled = true;
    flushEdits().then(function () { saveRetry.disabled = false; });
  });

  function closeWorkspaceNavigation() {
    var grid = document.querySelector('.studio-grid');
    var toggle = $('workspace-nav-toggle');
    if (grid) grid.classList.remove('workspace-nav-open');
    if (toggle) {
      toggle.setAttribute('aria-expanded', 'false');
      toggle.textContent = T.navOpen;
    }
  }

  (function () {
    var grid = document.querySelector('.studio-grid');
    if (!grid) return;
    grid.classList.add('workspace-enhanced');
    var toggle = $('workspace-nav-toggle');
    var picker = $('workspace-chapter-select');
    toggle.hidden = grid.dataset.tab === 'settings';
    toggle.addEventListener('click', function () {
      var open = !grid.classList.contains('workspace-nav-open');
      grid.classList.toggle('workspace-nav-open', open);
      toggle.setAttribute('aria-expanded', String(open));
      toggle.textContent = open ? T.navClose : T.navOpen;
    });
    function navigate(url) {
      picker.disabled = true;
      flushEdits().then(function (saved) {
        if (saved) window.location.href = url;
        else {
          picker.disabled = false;
          var current = cfg.chapters.find(function (chapter) { return chapter.id === cfg.chapterId; });
          if (current) picker.value = current.url;
          showSaveError(saveBlockedMessage());
          focusFirstInvalid();
        }
      });
    }
    function withTab(url) {
      var tab = grid.dataset.tab;
      if (!tab || tab === 'write') return url;
      return url + (url.indexOf('?') === -1 ? '?' : '&') + 'tab=' + encodeURIComponent(tab);
    }
    picker.addEventListener('change', function () { navigate(withTab(picker.value)); });
    var shell = document.querySelector('.workspace-shell');
    shell.addEventListener('click', function (event) {
      var link = event.target.closest('[data-chapter-item], .workspace-back');
      if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button > 0) return;
      event.preventDefault();
      navigate(link.getAttribute('href'));
    });
  })();

  function setBalance(balance) {
    cfg.balance = balance;
    document.querySelectorAll('[data-credit-balance]').forEach(function (el) {
      el.textContent = num(balance);
    });
  }

  function selectedModel() {
    var radio = document.querySelector('input[name="model"]:checked');
    if (!radio) return null;
    return { id: radio.value, rate: Number(radio.dataset.rate), name: radio.dataset.name };
  }

  function bodyEstimate() {
    var m = selectedModel();
    if (!m) return 0;
    // 與後端 estimate_cost / cost_for_chars 一致：無條件進位
    return Math.max(1, Math.ceil(cfg.defaultChars * m.rate / 1000));
  }

  function hasChapterCharacters() {
    var forms = document.querySelectorAll('[data-character-form]');
    if (!forms.length) return !!cfg.hasChapterCharacters;
    return Array.prototype.some.call(forms, function (form) {
      if (form.dataset.characterRole === 'lead') return true;
      var picks = form.querySelector('[data-chapter-picks]');
      if (!picks) return true;
      var selected = Array.prototype.filter.call(picks.querySelectorAll('[data-chapter-pick]'), function (box) { return box.checked; });
      return !selected.length || selected.some(function (box) { return Number(box.value) === cfg.chapterId; });
    });
  }

  function notesEstimate() {
    var m = selectedModel();
    if (!m || !hasChapterCharacters()) return 0;
    return Math.max(1, Math.ceil((cfg.characterAiNotesEstimateChars || 1000) * m.rate / 1000));
  }

  /* 生成後自動更新前情摘要：又一次模型呼叫，預扣上限與後端 recap_estimate_for 一致 */
  function recapEstimate() {
    var m = selectedModel();
    if (!m || !cfg.autoRecap) return 0;
    return Math.max(1, Math.ceil((cfg.recapEstimateChars || 1200) * m.rate / 1000));
  }

  function estimate() { return bodyEstimate() + notesEstimate() + recapEstimate(); }

  function refreshCostUI() {
    var m = selectedModel();
    if (!m) return;
    var est = estimate();
    $('rate-line').textContent = m.rate + ' ' + T.rateUnit;
    $('est-line').textContent = fmt(T.estimateValue, { n: est });
    var breakdown = $('generation-estimate-breakdown');
    if (breakdown && T.generationCostEstimate !== undefined) {
      breakdown.textContent = fmt(T.generationCostEstimate, { body: num(bodyEstimate()), notes: num(notesEstimate()), total: num(est) });
    }
    var notesHint = $('character-ai-notes-cost-hint');
    if (notesHint && T.characterAiNotesCostHint !== undefined && T.characterAiNotesNoCost !== undefined) {
      notesHint.textContent = notesEstimate() ? fmt(T.characterAiNotesCostHint, { n: num(notesEstimate()) }) : T.characterAiNotesNoCost;
    }
    var recapHint = $('recap-cost-hint');
    if (recapHint && T.recapCostHint !== undefined) {
      recapHint.hidden = !recapEstimate();
      recapHint.textContent = recapEstimate() ? fmt(T.recapCostHint, { n: num(recapEstimate()) }) : '';
    }
    var modelName = $('workspace-model-name');
    if (modelName && T.workspaceModel !== undefined) modelName.textContent = fmt(T.workspaceModel, { model: m.name });
    if (!generating) {
      $('generate-btn').textContent = cfg.chapterStatus === 'done'
        ? fmt(T.regen, { cost: est })
        : fmt(T.generateBtn, { cost: est });
    }
    var regen = $('regen-btn');
    if (regen) regen.textContent = fmt(T.regen, { cost: est });
  }

  function showGenerationCosts(event) {
    var status = $('generation-cost-status');
    if (!status || typeof event.cost !== 'number' || T.generationCosts === undefined) return;
    status.textContent = fmt(T.generationCosts, {
      body: num(typeof event.chapter_cost === 'number' ? event.chapter_cost : event.cost),
      notes: num(typeof event.character_ai_notes_cost === 'number' ? event.character_ai_notes_cost : 0),
      total: num(event.cost),
    });
    if (typeof event.recap_cost === 'number' && event.recap_cost > 0 && T.recapCost !== undefined) {
      status.textContent += fmt(T.recapCost, { n: num(event.recap_cost) });
    }
    status.hidden = false;
  }

  /* 對話框：開啟時聚焦安全的按鈕、Tab 圈限、Escape 關閉並回到觸發的按鈕（form-assist.js）。 */
  function dialogController(dialog, options) {
    if (!dialog) return null;
    options = options || {};
    if (assist) return assist.trapDialog(dialog, Object.assign({ document: document }, options));
    var opened = false, back = null;
    function target() {
      return typeof options.initialFocus === 'function' ? options.initialFocus() : options.initialFocus;
    }
    function open(trigger) {
      back = trigger || document.activeElement;
      dialog.hidden = false;
      opened = true;
      if (options.onOpen) options.onOpen();
      var focus = target();
      if (focus && typeof focus.focus === 'function') focus.focus();
    }
    function close(force) {
      if (!opened) return true;
      if (force !== true && options.canClose && !options.canClose()) return false;
      dialog.hidden = true;
      opened = false;
      if (options.onClose) options.onClose();
      if (back && typeof back.focus === 'function') back.focus();
      back = null;
      return true;
    }
    dialog.addEventListener('click', function (event) { if (event.target === dialog) close(); });
    dialog.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') { event.preventDefault(); close(); }
    });
    return { open: open, close: close, isOpen: function () { return opened; } };
  }

  /* 浮動錯誤提示只保留一個：可關閉、不自動消失，避免使用者來不及讀完。 */
  var toast = null;
  function showToast(message, kind) {
    if (!toast) {
      toast = document.createElement('div');
      toast.className = 'error-toast';
      toast.setAttribute('role', 'alert');
      var text = document.createElement('span');
      text.className = 'error-toast-text';
      toast.appendChild(text);
      var close = document.createElement('button');
      close.type = 'button';
      close.className = 'error-toast-close';
      close.setAttribute('aria-label', T.toastClose || '×');
      close.textContent = '×';
      close.addEventListener('click', function () { toast.hidden = true; });
      toast.appendChild(close);
      toast.message = text;
      document.body.appendChild(toast);
    }
    toast.message.textContent = message;
    toast.dataset.kind = kind || '';
    toast.hidden = false;
  }

  var saveErrorShown = false;
  function showError(message, kind) {
    var box = $('gen-error');
    if (box) {
      box.textContent = message;
      box.hidden = false;
      box.dataset.kind = kind || '';
    }
    // 錯誤發生在別的分頁（刪整本、角色排序…）時 #gen-error 整個被藏著，
    // 改用浮動提示，不能讓人按了沒反應
    if (!box || !box.offsetParent) showToast(message, kind);
  }
  function showSaveError(message) {
    saveErrorShown = true;
    showError(message, 'save');
  }
  function clearSaveErrors() {
    if (!saveErrorShown) return;
    saveErrorShown = false;
    var box = $('gen-error');
    if (box && box.dataset.kind === 'save') { box.hidden = true; box.textContent = ''; box.dataset.kind = ''; }
    if (toast && toast.dataset.kind === 'save') toast.hidden = true;
  }

  /* 角色 AI 註記可能在作者打字的同時由章節生成更新。這一個欄位的 PATCH
     依角色排隊送出，避免較早、較慢的請求最後抵達而蓋掉後來合併的內容。 */
  var characterAiNoteSaveChains = {};

  function characterUrl(id) {
    return cfg.urls.character.replace('{id}', id);
  }

  function queueCharacterAiNotesSave(id, value) {
    var key = String(id);
    var previous = characterAiNoteSaveChains[key] || Promise.resolve();
    var next = previous.then(function () {
      // 排隊期間角色可能已刪除；null 表示這筆本機工作取消，沒有發送 HTTP。
      if (!document.querySelector('[data-character-form="' + key + '"]')) return null;
      return api('PATCH', characterUrl(id), { ai_notes: value })
        .then(readJSON)
        .catch(function () { return { status: 0, ok: false, data: {} }; });
    });
    characterAiNoteSaveChains[key] = next;
    next.then(function () {
      if (characterAiNoteSaveChains[key] === next) delete characterAiNoteSaveChains[key];
    });
    return next;
  }

  function appendAiNote(local, appended) {
    var addition = String(appended || '').trim();
    if (!addition || local.indexOf(addition) !== -1) return local;
    if (!local) return addition;
    return local + (/\n$/.test(local) ? '\n' : '\n\n') + addition;
  }

  function setCharacterSaveNote(id, text) {
    var form = document.querySelector('[data-character-form="' + id + '"]');
    var el = form && form.querySelector('[data-character-note]');
    if (!el) return;
    el.textContent = text || '';
    el.hidden = !text;
  }

  function applyCharacterAiNoteUpdates(updates) {
    if (!Array.isArray(updates)) return;
    updates.forEach(function (update) {
      if (!update) return;
      var id = Number(update.id);
      if (!Number.isInteger(id) || id <= 0) return;
      var form = document.querySelector('[data-character-form="' + id + '"]');
      var field = form && form.querySelector('[data-field="ai_notes"]');
      if (!field) return;   // 角色已刪除，或這頁還沒有那張角色卡

      var timerKey = 'character' + id + 'ai_notes';
      cancelDebounce(timerKey);

      var before = update.before == null ? '' : String(update.before);
      var serverValue = update.ai_notes == null ? before : String(update.ai_notes);
      var localValue = field.value;
      var hadQueuedSave = !!characterAiNoteSaveChains[String(id)];
      var merged;
      var needsPatch;

      if (localValue === before) {
        // 作者沒有在生成期間改這格，可以直接採用伺服器完成的版本。
        merged = serverValue;
        // 若舊的自動儲存已經送出但還沒回來，最後再補一筆以維持正確順序。
        needsPatch = hadQueuedSave;
      } else {
        // 作者正在改：他的全文保留，只把 AI 這次新增的片段接在後面。
        merged = appendAiNote(localValue, update.appended);
        needsPatch = true;
      }
      field.value = merged;

      if (needsPatch) {
        setCharacterSaveNote(id, T.characterSaving);
        queueCharacterAiNotesSave(id, merged).then(function (result) {
          if (!result || !document.querySelector('[data-character-form="' + id + '"]')) return;
          if (!result.ok) {
            setCharacterSaveNote(id, errorOf(result, T.errNetwork));
            showError(errorOf(result, T.errNetwork));
            return;
          }
          setCharacterSaveNote(id, T.characterSaved);
        });
      }
    });
  }

  /* 長文欄位下方的「已用／上限」；hideWhenOk 只在接近上限時出現，避免細項欄位滿是數字。 */
  var assistTexts = assist ? assist.readTexts(document) : null;
  function attachLimitCounter(field, limit, options) {
    if (!assist || !field || !limit || typeof field.insertAdjacentElement !== 'function') return null;
    options = options || {};
    return assist.attachCounter(field, {
      limit: limit, element: options.element, hideWhenOk: !!options.hideWhenOk,
      template: options.template || assistTexts.count, nearText: assistTexts.near,
      overText: assistTexts.over, withinText: assistTexts.within,
      announce: assist.createAnnouncer(document, window), document: document, window: window,
    });
  }

  /* 拖動排序的實作在 js/sortable.js（與我的書櫃共用），由模板先載入 */
  var makeSortable = window.makeSortable;
  var workspaceVisitChain = Promise.resolve();
  var workspaceVisitPending = 0;
  function rememberWorkspace(tab) {
    if (!cfg.workspaceVisitUrl) return;
    workspaceVisitPending += 1;
    workspaceVisitChain = workspaceVisitChain.then(function () {
      return send('POST', cfg.workspaceVisitUrl, { chapter_id: cfg.chapterId, tab: tab }, { keepalive: true });
    }).catch(function () {}).then(function () { workspaceVisitPending -= 1; });
  }

  var details = window.Texere.details.createEditor({
    limits: cfg.detailLimits,
    texts: T,
    debounce: debounce,
    countChars: charCount,
    onInvalid: function (key, field) {
      cancelDebounce(key);
      setInvalid(key, field, overLimitMessage(cfg.detailLimits.value));
    },
    onValid: function (key) { clearInvalid(key); },
    attachCounter: function (field) { attachLimitCounter(field, cfg.detailLimits && cfg.detailLimits.value, { hideWhenOk: true }); },
    undoTexts: { removed: T.detailRemoved, undo: T.detailUndo },
  });
  var detailRows = details.rows;
  var newDetailRow = details.createRow;
  var bindDetailBlock = details.bind;
  var regrowDetails = details.regrow;

  /* 四種設定共用長文編輯器，草稿依會員、作品與對象隔離。
     請求仍走原本補完端點；成功套用設定後才清除這次草稿。 */
  var ideaPanel;
  var aiTargets = Object.create(null);
  var returnComposerKey = '';
  var lastTaskOperation = '';
  var aiComposer = window.Texere.promptComposer.create({
    dialog: $('ai-fill-dialog'),
    userId: cfg.userId,
    bookId: cfg.bookId,
    maxChars: cfg.aiInstructionLimit,
    texts: cfg.aiComposerTexts,
    onOpen: function (descriptor) { lastTaskOperation = 'composer'; returnComposerKey = descriptor.key; ideaPanel.open(descriptor); },
    onClose: function () { ideaPanel.close(); },
    onBusy: function (busy) { if (ideaPanel) ideaPanel.setBusy(busy); },
    onFailure: function (result) {
      if (result.code === 'insufficient_credits') {
        aiComposer.close();
        window.showInsufficientDialog(result.balance);
      }
    },
    onSubmit: function (instruction, descriptor) {
      var target = descriptor.target;
      // 先等自動儲存結束，避免較早的欄位寫入蓋過 AI 補完結果。
      return flushEdits().then(function (saved) {
        if (!saved) return { ok: false, error: T.saveFailed };
        var rows = detailRows(target.block);
        return api('POST', target.url, {
          instruction: instruction,
          labels: rows.map(function (r) { return r.label; }),
          values: rows.map(function (r) { return r.value; }),
          supplement: target.supplement.value,
        }).then(readJSON).then(function (result) {
          if (!result.ok) {
            var err = result.data && result.data.error || {};
            if (err.code === 'insufficient_credits') setBalance(err.balance);
            return { ok: false, error: errorOf(result, T.errSuggest), code: err.code, balance: err.balance };
          }
          // 伺服器此時已保存並結算，畫面套用失敗不能誘使作者再次付費呼叫。
          setBalance(result.data.balance);
          try { applyFill(target, result.data); }
          catch (_) {
            if (target.note) {
              target.note.textContent = T.aiFillReload;
              target.note.hidden = false;
            }
            showError(T.aiFillReload);
          }
          return { ok: true };
        });
      });
    },
  });

  // 構想請求有自己的防重送收據，不能交給自動儲存排程重試，
  // 也不能讓尚在構思的模型阻擋作者送出已寫好的補完要求。
  var requestIdeas = window.Texere.http.createClient({ csrf: cfg.csrf });
  ideaPanel = window.Texere.ideaPanel.create({
    panel: $('ai-fill-ideas'), userId: cfg.userId, bookId: cfg.bookId,
    texts: cfg.ideaTexts,
    newRequestKey: function () { return window.crypto.randomUUID(); },
    getPrompt: function () { return aiComposer.getText(); },
    insertText: function (text) { return aiComposer.insertText(text); },
    estimateCost: function () {
      var model = selectedModel();
      return model ? Math.max(1, Math.ceil((cfg.ideaEstimateChars || 1800) * model.rate / 1000)) : 0;
    },
    request: function (attempt) {
      return flushEdits().then(function (saved) {
        if (!saved) return { ok: false, error: T.saveFailed, retryable: false, billingState: 'not_charged' };
        var payload = {
          scope: attempt.descriptor.scope, resource_id: attempt.descriptor.resourceId,
          instruction: attempt.prompt, request_key: attempt.requestKey,
        };
        if (attempt.contextVersion) payload.context_version = attempt.contextVersion;
        if (attempt.attemptKey) payload.attempt_key = attempt.attemptKey;
        return requestIdeas('POST', cfg.urls.promptIdeas, payload).then(readJSON).then(function (result) {
          if (!result.ok) {
            var error = result.data && result.data.error || {};
            if (error.code === 'insufficient_credits') {
              setBalance(error.balance);
              if (!aiComposer.isBusy()) { aiComposer.close(); window.showInsufficientDialog(error.balance); }
            }
            var billingState = error.billing_state || 'unknown';
            return {
              ok: false, error: errorOf(result, T.errSuggest), billingState: billingState,
              retryable: billingState === 'unknown' || billingState === 'reserved',
            };
          }
          if (result.data.status === 'ready') setBalance(result.data.balance);
          return {
            ok: true, ideas: result.data.ideas, cost: result.data.cost,
            cached: result.data.cached, contextVersion: result.data.context_version,
            pending: result.data.status === 'pending',
            billingState: result.data.billing_state,
          };
        });
      });
    },
  });

  function ideaSnapshot() {
    var fields = [];
    document.querySelectorAll('[data-detail-label-input], [data-detail-value], [data-field], [data-chapter-pick], input[name="model"], input[name="genre"]').forEach(function (field) {
      fields.push([field.value, field.checked === undefined ? null : field.checked]);
    });
    return JSON.stringify([
      cfg.ideaStoryVersion, cfg.chapterStatus, selectedModel(),
      $('book-title').value, $('book-blurb').value, $('global-prompt').value,
      $('chapter-title').textContent, $('chapter-prompt').value, $('content-editor').value, fields,
    ]);
  }

  /* 欄位由模型自己整理，數量、名稱與順序都可能變，整組重建才對得上 */
  function applyFill(target, data) {
    var rows = target.block.querySelector('[data-detail-rows]');
    var prepared = (data.details || []).map(function (row) {
      var el = newDetailRow(row.label);
      el.querySelector('[data-detail-value]').value = row.value;
      return el;
    });
    rows.textContent = '';
    prepared.forEach(function (el) { rows.appendChild(el); });
    regrowDetails(target.block);
    target.supplement.value = data.supplement || '';
    // 細項之外的欄位（章名、角色名…）由各自的編輯區決定怎麼套
    if (target.extras) target.extras(data);
    if (target.note) {
      target.note.textContent = data.note;
      if (cfg.urls.settingHistory && T.aiFillHistoryLink && typeof document.createTextNode === 'function') {
        var link = document.createElement('a');
        link.href = cfg.urls.settingHistory;
        link.textContent = T.aiFillHistoryLink;
        target.note.appendChild(document.createTextNode(' '));
        target.note.appendChild(link);
      }
      target.note.hidden = false;
    }
    if (target.after) target.after();
  }

  function bindAiButton(target) {
    var btn = target.block && target.block.querySelector('[data-detail-ai]');
    if (!btn) return;
    aiTargets[target.key] = target;
    btn.addEventListener('click', function () {
      aiComposer.open({
        key: target.key, scope: target.scope, resourceId: target.resourceId,
        snapshotKey: ideaSnapshot(), context: target.context(), target: target,
      });
    });
  }

  /* 全局提示與本章提示各一區，位置固定 */
  var globalBlock = document.querySelector('[data-tab-panel="settings"] [data-detail-block="global"]');
  var chapterBlock = document.querySelector('[data-view-panel="prompt"] [data-detail-block="chapter"]');
  bindDetailBlock({
    block: globalBlock,
    key: 'global-details',
    save: function (rows) { api('PATCH', cfg.urls.book, { prompt_details: rows }); },
  });
  bindDetailBlock({
    block: chapterBlock,
    key: 'chapter-details',
    save: function (rows) { api('PATCH', cfg.urls.chapter, { prompt_details: rows }); },
  });
  bindAiButton({
    key: 'global',
    scope: 'global', resourceId: cfg.bookId,
    context: function () { return fmt(T.aiTargetGlobal, { title: cfg.bookTitle }); },
    block: globalBlock,
    supplement: $('global-prompt'),
    url: cfg.urls.bookPromptSuggestions,
    note: $('prompt-note'),
  });
  bindAiButton({
    key: 'chapter:' + cfg.chapterId,
    scope: 'chapter', resourceId: cfg.chapterId,
    context: function () {
      return fmt(T.aiTargetChapter, { number: cfg.chapterDisplayNo, title: $('chapter-title').textContent });
    },
    block: chapterBlock,
    supplement: $('chapter-prompt'),
    url: cfg.urls.promptSuggestions,
    note: $('suggest-note'),
    // 未命名的章由模型順便取名
    extras: function (data) { applyChapterTitle(data.title); },
  });

  /* 單選設定一改就存；失敗時把畫面還原到最後一次存妥的選項並說明，不留下看似已存的錯誤狀態。 */
  var choiceSequence = {};
  function bindChoice(name, payloadFor, handlers) {
    handlers = handlers || {};
    var radios = Array.prototype.slice.call(document.querySelectorAll('input[name="' + name + '"]'));
    var savedValue = null;
    radios.forEach(function (radio) { if (radio.checked) savedValue = radio.value; });
    choiceSequence[name] = 0;
    radios.forEach(function (radio) {
      radio.addEventListener('change', function () {
        var value = radio.value;
        var sequence = ++choiceSequence[name];
        if (handlers.changed) handlers.changed(value);
        api('PATCH', cfg.urls.book, payloadFor(value)).then(readJSON).then(function (result) {
          if (!result.ok) throw result;
          if (sequence === choiceSequence[name]) savedValue = value;
          if (handlers.saved) handlers.saved(result.data);
        }).catch(function (result) {
          if (sequence !== choiceSequence[name]) return;   // 已有更新的選擇，由那一筆決定結果
          radios.forEach(function (other) { other.checked = other.value === savedValue; });
          if (handlers.changed && savedValue !== null) handlers.changed(savedValue);
          showError(result && result.data ? errorOf(result, T.settingReverted || T.errNetwork) : (T.settingReverted || T.errNetwork));
        });
      });
    });
  }
  function highlightModel(value) {
    document.querySelectorAll('[data-model-card]').forEach(function (card) {
      card.style.borderColor = card.dataset.modelCard === value ? 'var(--color-accent)' : 'var(--color-divider)';
    });
    refreshCostUI();
  }

  /* ── 模型選擇 ── */
  bindChoice('model', function (value) { return { default_model_id: Number(value) }; }, { changed: highlightModel });

  /* ── 提示自動儲存：超過上限時保留原文、不送出，回到上限內再存 ── */
  attachLimitCounter($('global-prompt'), limits.globalPrompt);
  attachLimitCounter($('chapter-prompt'), limits.chapterPrompt);
  $('global-prompt').addEventListener('input', function () {
    var value = this.value;
    if (!withinLimit('global', this, limits.globalPrompt)) return;
    debounce('global', function () {
      api('PATCH', cfg.urls.book, { global_prompt: value });
    });
  });
  $('chapter-prompt').addEventListener('input', function () {
    var value = this.value;
    if (!withinLimit('chapter', this, limits.chapterPrompt)) return;
    debounce('chapter', function () {
      api('PATCH', cfg.urls.chapter, { prompt: value });
    });
  });

  /* 發布狀態：未發布、已發布、已發布但草稿有未發布的修改；伺服器以 draft_matches_publication 判斷。 */
  function renderPublicationState() {
    var state = $('chapter-publication-state');
    var name = !cfg.chapterPublished ? 'draft' : cfg.chapterUnpublishedChanges ? 'changed' : 'published';
    var scheduled = !!cfg.chapterScheduledAt && name !== 'published';
    if (state) {
      var text = name === 'draft' ? T.publishUnpublished : name === 'changed' ? T.publishChanged : T.publishPublished;
      if (scheduled && T.publishScheduled !== undefined) {
        var when = new Date(cfg.chapterScheduledAt);
        text = fmt(T.publishScheduled, { at: isNaN(when.getTime()) ? cfg.chapterScheduledAt : when.toLocaleString() });
      }
      if (text !== undefined && state.textContent !== text) state.textContent = text;
      state.dataset.publication = scheduled ? 'scheduled' : name;
    }
    var marker = document.querySelector('[data-chapter-item="' + cfg.chapterId + '"] [data-ch-publication]');
    if (marker) {
      var label = scheduled ? T.publishMarkerScheduled
        : name === 'changed' ? T.publishMarkerChanged
        : name === 'draft' && cfg.chapterStatus === 'done' ? T.publishMarkerNew : '';
      marker.textContent = label || '';
      marker.hidden = !label;
    }
  }
  /* 發布或排程完成時對話框已關閉：在觸發鈕旁的狀態列標示結果，下次重繪發布狀態時回到一般樣式。 */
  function showPublicationOutcome(message) {
    var state = $('chapter-publication-state');
    if (!state || !message) return;
    state.textContent = message;
    state.dataset.publication = 'done';
  }
  function applyPublicationState(data) {
    if (!data) return;
    if (Object.prototype.hasOwnProperty.call(data, 'published_at')) cfg.chapterPublished = !!data.published_at;
    if (typeof data.has_unpublished_changes === 'boolean') cfg.chapterUnpublishedChanges = data.has_unpublished_changes;
    if (Object.prototype.hasOwnProperty.call(data, 'scheduled_publish_at')) cfg.chapterScheduledAt = data.scheduled_publish_at || '';
    renderPublicationState();
  }

  /* 章名出現在標題、左欄清單、瀏覽全文的目錄裡，改了要一起同步 */
  function applyChapterTitle(title) {
    if (!title) return;
    $('chapter-title').textContent = title;
    var item = document.querySelector('[data-chapter-item="' + cfg.chapterId + '"] [data-ch-title]');
    if (item) item.textContent = title;
    var tocTitle = document.querySelector('[data-book-toc-item="' + cfg.chapterId + '"] [data-toc-title]');
    if (tocTitle) tocTitle.textContent = title;
    var option = document.querySelector('[data-chapter-option="' + cfg.chapterId + '"]');
    if (option) option.textContent = cfg.chapterDisplayNo + '〈' + title + '〉';
    bookLoaded = false;   // 全文內的章名也要跟上，下次切過去重抓
  }

  /* ── 章名編輯 ── */
  var titleCancelled = false;
  var titleClosedAt = 0;
  function setTitleError(message) {
    var box = $('title-edit-error');
    if (!box) return;
    box.textContent = message || '';
    box.hidden = !message;
  }
  function closeTitleRow(returnFocus) {
    $('title-edit-row').hidden = true;
    $('edit-title-btn').setAttribute('aria-expanded', 'false');
    titleClosedAt = Date.now();
    setTitleError('');
    if (returnFocus) $('edit-title-btn').focus();
  }
  $('edit-title-btn').addEventListener('click', function () {
    var row = $('title-edit-row');
    // 編輯框開著時按這顆按鈕：失焦已先收起，這次點擊不能又把它打開。
    if (row.hidden && Date.now() - titleClosedAt < 400) return;
    row.hidden = !row.hidden;
    this.setAttribute('aria-expanded', String(!row.hidden));
    if (!row.hidden) {
      $('title-edit-input').value = $('chapter-title').textContent;
      setTitleError('');
      $('title-edit-input').focus();
    }
  });
  $('title-edit-input').addEventListener('keydown', function (e) {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter') { e.preventDefault(); this.blur(); }
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      titleCancelled = true;
      this.value = $('chapter-title').textContent;
      this.blur();
    }
  });
  $('title-edit-input').addEventListener('blur', function () {
    var input = this;
    if (titleCancelled) { titleCancelled = false; closeTitleRow(true); return; }
    var title = input.value.trim();
    if (!title || title === $('chapter-title').textContent) { closeTitleRow(false); return; }
    api('PATCH', cfg.urls.chapter, withSession({ title: title })).then(readJSON).then(function (result) {
      if (!result.ok) {
        // 失敗時保留編輯列與輸入的章名，讓作者可以直接再試。
        $('title-edit-row').hidden = false;
        $('edit-title-btn').setAttribute('aria-expanded', 'true');
        setTitleError(errorOf(result, T.titleSaveFailed || T.errNetwork));
        return;
      }
      applyChapterTitle(result.data.title);
      applyPublicationState(result.data);
      closeTitleRow(document.activeElement === document.body || !document.activeElement);
    }).catch(function () {
      $('title-edit-row').hidden = false;
      $('edit-title-btn').setAttribute('aria-expanded', 'true');
      setTitleError(T.titleSaveFailed || T.errNetwork);
    });
  });

  function applyChapterOrder(chapters) {
    var list = document.querySelector('[data-chapter-list]');
    if (!list) return;
    var ids = chapters.map(function (chapter) { return chapter.id; });
    chapters.forEach(function (c) {
      var item = list.querySelector('[data-chapter-item="' + c.id + '"]');
      var no = item && item.querySelector('[data-ch-no]');
      if (no) no.textContent = c.display_no;
      if (c.id === cfg.chapterId) {
        cfg.chapterDisplayNo = c.display_no;
        refreshDocumentTitle();
        var heading = document.querySelector('[data-current-ch-no]');
        if (heading) heading.textContent = c.display_no;
      }
      // 角色分頁「出現的章節」的勾選標籤也要跟上新章次
      var title = item && item.querySelector('[data-ch-title]');
      var option = document.querySelector('[data-chapter-option="' + c.id + '"]');
      if (option && title) {
        option.textContent = c.display_no + '〈' + title.textContent + '〉';
        option.parentElement.appendChild(option);
      }
      document.querySelectorAll(
        '[data-chapter-pick][value="' + c.id + '"]'
      ).forEach(function (box) {
        var label = box.closest('label').querySelector('.chapter-pick-label');
        if (label && title) label.textContent = c.display_no + '〈' + title.textContent + '〉';
      });
    });
    // 瀏覽全文的目錄照新順序重排、章次跟著換；內文快取失效，下次切過去重抓
    var toc = document.querySelector('[data-book-toc]');
    if (toc) {
      chapters.forEach(function (c) {
        var entry = toc.querySelector('[data-book-toc-item="' + c.id + '"]');
        if (!entry) return;
        entry.querySelector('[data-toc-no]').textContent = c.display_no;
        toc.appendChild(entry);
      });
    }
    bookLoaded = false;
    // 「續寫下一章」照畫面上的新順序走
    cfg.chapters.sort(function (a, b) { return ids.indexOf(a.id) - ids.indexOf(b.id); });
  }

  function bindStudioOrder(list, selector, save, id, name) {
    return window.Texere.studioAccessibility.bindOrder(list, selector, save, {
      id: id, name: name, label: T.orderSelect, up: T.orderUp, down: T.orderDown,
      saving: T.orderSaving, saved: T.orderSaved, failed: T.orderFailed,
      error: function (error) { showError(error && typeof error.message === 'string' ? error.message : T.errNetwork); },
    });
  }

  /* ── 章節拖動排序：放開即存，章次照新順序重編 ── */
  (function () {
    var list = document.querySelector('[data-chapter-list]');
    if (!list) return;
    bindStudioOrder(list, '[data-chapter-item]', function (items) {
      var ids = items.map(function (el) { return Number(el.dataset.chapterItem); });
      return api('PUT', cfg.urls.chapterOrder, { ids: ids }).then(readJSON).then(function (result) {
        if (!result.ok) throw new Error(errorOf(result, T.errNetwork));
        applyChapterOrder(result.data.chapters);
      });
    }, function (el) { return el.dataset.chapterItem; }, function (el) {
      return el.querySelector('[data-ch-title]').textContent;
    });
  })();

  /* ── 新增章節／續寫下一章 ── */
  var addingChapter = false;
  function setAddingChapter(on) {
    addingChapter = on;
    ['add-chapter-btn', 'mobile-add-chapter-btn'].forEach(function (id) {
      var button = $(id);
      if (button) button.disabled = on;
    });
  }
  function addChapter() {
    // 請求進行中不再送第二次，避免連點建立兩章。
    if (addingChapter) return;
    setAddingChapter(true);
    flushEdits().then(function (saved) {
      if (!saved) { showSaveError(saveBlockedMessage()); focusFirstInvalid(); return null; }
      return api('POST', cfg.urls.chapters, {}).then(readJSON);
    }).then(function (result) {
      if (!result) { setAddingChapter(false); return; }
      if (result.ok) { window.location.href = result.data.url; return; }
      setAddingChapter(false);
      showError(errorOf(result, T.errNetwork));
    }).catch(function () { setAddingChapter(false); showError(T.errNetwork); });
  }
  $('add-chapter-btn').addEventListener('click', addChapter);
  var mobileAddChapter = $('mobile-add-chapter-btn');
  if (mobileAddChapter) mobileAddChapter.addEventListener('click', addChapter);
  var nextBtn = $('next-chapter-btn');
  if (nextBtn) {
    nextBtn.addEventListener('click', function () {
      var next = cfg.chapters.find(function (c) { return c.status !== 'done'; });
      if (next) flushEdits().then(function (saved) {
        if (saved) window.location.href = next.url;
        else showError(T.saveFailed);
      });
      else addChapter();
    });
  }

  /* ── 章節生成（SSE 串流） ── */
  var generating = false;
  var generationPreparing = false;
  var awaitingOutcome = false;
  var activeStop = null;
  var stopButton = $('gen-stop-btn');
  if (stopButton) stopButton.addEventListener('click', function () { if (activeStop) activeStop(); });
  var reloadButton = $('gen-reload-btn');
  if (reloadButton) reloadButton.addEventListener('click', function () { window.location.reload(); });

  /* 串流每個片段只排一次重繪；沒有 requestAnimationFrame 的環境立即重繪。 */
  var renderFrame = null;
  var pendingRender = null;
  function flushRender() {
    if (renderFrame !== null && typeof window.cancelAnimationFrame === 'function') window.cancelAnimationFrame(renderFrame);
    renderFrame = null;
    if (pendingRender === null) return;
    var text = pendingRender;
    pendingRender = null;
    renderContent(text);
  }
  function cancelRender() {
    pendingRender = null;
    flushRender();
  }
  function scheduleRender(text) {
    pendingRender = text;
    if (typeof window.requestAnimationFrame !== 'function') { flushRender(); return; }
    if (renderFrame === null) renderFrame = window.requestAnimationFrame(function () { renderFrame = null; flushRender(); });
  }

  function renderContent(buffer) {
    var container = $('chapter-content');
    var paras = buffer.split(/\n+/).filter(function (p) { return p.trim(); });
    container.innerHTML = '';
    paras.forEach(function (text, index) {
      var p = document.createElement('p');
      p.className = 'prose-para';
      p.dataset.paraIndex = String(index);
      p.textContent = text;
      container.appendChild(p);
    });
    $('content-editor').value = buffer;   // 生成完馬上接手編輯時，編輯器要是最新的稿
  }

  /* 章節在「開始生成」前的畫面狀態，任何失敗路徑都據此還原，避免 UI 卡在「生成中」。 */
  function snapshotChapterUI() {
    var item = document.querySelector('[data-chapter-item="' + cfg.chapterId + '"]');
    var tag = item && item.querySelector('[data-ch-tag]');
    var meta = item && item.querySelector('[data-ch-meta]');
    return {
      status: cfg.chapterStatus,
      metaText: $('chapter-meta').textContent,
      html: $('chapter-content').innerHTML,
      contentValue: $('content-editor').value,
      emptyHidden: $('empty-state').hidden,
      doneHidden: $('done-actions').hidden,
      tagText: tag ? tag.textContent : '',
      tagClass: tag ? tag.className : '',
      sidebarMeta: meta ? meta.textContent : '',
    };
  }

  function restoreChapterUI(snap) {
    cancelRender();   // 尚未畫出的串流片段不能蓋回已還原的內容
    cfg.chapterStatus = snap.status;
    $('chapter-meta').textContent = snap.metaText;
    $('chapter-content').innerHTML = snap.html;
    $('content-editor').value = snap.contentValue;
    $('empty-state').hidden = snap.emptyHidden;
    setDoneActionsHidden(snap.doneHidden);
    updateSidebarItem(snap.tagText, snap.sidebarMeta, snap.tagClass);
    refreshCostUI();
  }

  function setGeneratingUI(on, modelName) {
    generating = on;
    var genBtn = $('generate-btn');
    genBtn.disabled = on;
    $('edit-content-btn').disabled = on;
    deleteBtn.disabled = on;
    // 生成期間正文唯讀並收起編輯框，畫面改看串流文字；作者的編輯偏好保留。
    contentEditor.readOnly = on;
    if (on && editingContent) setContentEditing(false, { remember: false });
    if (!on && stopButton) stopButton.hidden = true;
    refreshDblclickHint();
    if (on) genBtn.textContent = T.generatingBtn;
    $('gen-indicator').hidden = !on;
    if (on) {
      $('empty-state').hidden = true;
      $('gen-error').hidden = true;
      setDoneActionsHidden(true);
      $('gen-status-text').textContent = fmt(T.generatingNote, { model: modelName });
      $('chapter-meta').textContent = T.statusGenerating + ' · ' + modelName;
      updateSidebarItem(T.statusGenerating, modelName, 'tag tag-neutral');
    } else {
      refreshCostUI();
    }
  }

  /* 「重新生成」在內文上方、「續寫下一章」在內文下方，兩者只在本章已生成時出現，一起切換。 */
  function setDoneActionsHidden(hidden) {
    $('done-actions').hidden = hidden;
    $('regen-btn').hidden = hidden;
  }

  function updateSidebarItem(tagText, metaText, tagClass) {
    var item = document.querySelector('[data-chapter-item="' + cfg.chapterId + '"]');
    if (!item) return;
    var tag = item.querySelector('[data-ch-tag]');
    var meta = item.querySelector('[data-ch-meta]');
    if (tag) { tag.textContent = tagText; tag.className = tagClass; }
    if (meta) meta.textContent = metaText;
  }

  /* 延伸加長的預估費用：目標篇幅＝至少預設單章字數，原文更長就至少再加 25% */
  function expandEstimate() {
    var m = selectedModel();
    if (!m) return 0;
    var target = Math.max(cfg.defaultChars, Math.ceil(cfg.chapterWords * cfg.expandGrowth));
    return Math.max(1, Math.ceil(target * m.rate / 1000));   // 與後端 estimate_cost 同樣保底 1
  }
  function costFor(mode) { return (mode === 'expand' ? expandEstimate() : bodyEstimate()) + notesEstimate() + recapEstimate(); }

  function generate(extraPrompt, mode) {
    if (generating || generationPreparing) return;
    generationPreparing = true;
    return flushEdits().then(function (saved) {
      if (!saved) { showError(T.saveFailed); return; }
      refreshCostUI();
      return generateSaved(extraPrompt, mode);
    }).catch(function () { showError(T.errGenerate); }).finally(function () { generationPreparing = false; });
  }

  function generateSaved(extraPrompt, mode) {
    if (generating) return;
    lastTaskOperation = 'generation'; returnComposerKey = '';
    var model = selectedModel();
    if (!model) return;
    // 出場角色與其他分頁的餘額可能已改變，預扣資格由伺服器在同交易判斷。
    var snap = snapshotChapterUI();
    var costStatus = $('generation-cost-status');
    if (costStatus) costStatus.hidden = true;
    showView('content');        // 生成中要看得到文字一段段長出來
    bookLoaded = false;         // 全文快取失效，下次切過去重抓
    setGeneratingUI(true, model.name);
    var buffer = '';
    var started = false;   // 收到第一段內容才清空舊稿，生成失敗時舊內容留在畫面上
    var finished = false;
    var stopRequested = false;
    var controller = typeof window.AbortController === 'function' ? new window.AbortController() : null;

    function setStopVisible(visible) {
      if (!stopButton) return;
      stopButton.hidden = !visible || !controller;
      stopButton.disabled = false;
    }
    function endStop() {
      setStopVisible(false);
      activeStop = null;
    }
    // 停止只中斷這個瀏覽器的串流；伺服器依已送出的文字結算，結果再向伺服器確認。
    activeStop = function () {
      if (finished || stopRequested || !controller) return;
      stopRequested = true;
      if (stopButton) stopButton.disabled = true;
      $('gen-status-text').textContent = fmt(T.genStopping || '{n}', { n: num(wordCount(buffer)) });
      controller.abort();
    };
    setStopVisible(true);

    function fail(message) {
      endStop();
      showError(message);
      setGeneratingUI(false, model.name);
      restoreChapterUI(snap);
    }
    /* 串流在完成前結束（使用者停止或連線中斷）：伺服器可能已保留片段或還原原稿，以伺服器狀態為準。 */
    function awaitOutcome(kind) {
      finished = true;
      endStop();
      flushRender();
      if (!cfg.urls.publication) {
        showError(T.errStream);
        setGeneratingUI(false, model.name);
        if (!started) restoreChapterUI(snap);
        return;
      }
      $('gen-status-text').textContent = kind === 'stopped'
        ? fmt(T.genStopping || '{n}', { n: num(wordCount(buffer)) }) : (T.genInterrupted || T.errStream);
      watchOutcome({ before: snap.contentValue, stopped: kind === 'stopped', modelName: model.name });
    }

    var payload = {
      extra_prompt: extraPrompt || '',
      mode: mode === 'expand' ? 'expand' : 'rewrite',
    };
    var started_request = controller
      ? api('POST', cfg.urls.generations, payload, { signal: controller.signal })
      : api('POST', cfg.urls.generations, payload);
    return started_request.then(function (resp) {
      var type = (resp.headers.get('Content-Type') || '').toLowerCase();
      if (type.indexOf('application/json') !== -1) {
        return resp.json().then(function (data) {
          var err = data.error || {};
          if (err.code === 'insufficient_credits') {
            endStop();
            setBalance(err.balance);
            setGeneratingUI(false, model.name);
            restoreChapterUI(snap);
            window.showInsufficientDialog(err.balance);
          } else {
            fail(errorOf({ data: data }, T.errGenerate));
          }
        });
      }
      if (!window.Texere.stream.isEventStream(resp)) {
        // 登入逾期重導、CSRF 403、500 錯誤頁等都會走到這裡，必須明確收尾而非卡住
        fail(T.errGenerate);
        return;
      }
      function handleEvent(event) {
        if (event.ai_notes_updating) {
          // 正文已定稿並結算，之後只剩角色註記；這時不再提供停止。
          endStop();
          $('gen-status-text').textContent = typeof event.message === 'string'
            ? event.message : fmt(T.generatingNote, { model: model.name });
        }
        if (event.recap_updating) {
          // 正文與角色註記都已定案，剩下前情摘要；同樣不再提供停止。
          endStop();
          $('gen-status-text').textContent = typeof event.message === 'string'
            ? event.message : fmt(T.generatingNote, { model: model.name });
        }
        if (event.character_ai_note_updates) {
          applyCharacterAiNoteUpdates(event.character_ai_note_updates);
        }
        if (event.ai_notes_warning) showError(event.ai_notes_warning);
        if (event.recap_warning) showError(event.recap_warning);
        if (event.delta) {
          if (!started) { started = true; renderContent(''); }
          buffer += event.delta;
          scheduleRender(buffer);
        } else if (Object.prototype.hasOwnProperty.call(event, 'error')) {
          finished = true;
          endStop();
          flushRender();
          // 重複迴圈自動停止時，伺服器只保存迴圈前的草稿；畫面與編輯器改用它，重複的文字不留在編輯器裡。
          if (typeof event.content === 'string') {
            buffer = event.content;
            renderContent(buffer);
          }
          if (typeof event.balance === 'number') setBalance(event.balance);
          showGenerationCosts(event);
          showError(event.error);
          setGeneratingUI(false, model.name);
          cfg.chapterStatus = event.status || 'draft';
          if (cfg.chapterStatus === 'done') {
            restoreChapterUI(snap);   // 伺服器已還原原有內容，畫面同步復原
          } else {
            updateSidebarItem(T.statusDraft, T.notGenerated, 'tag tag-neutral');
            $('chapter-meta').textContent = fmt(T.draftEstimate, { n: num(cfg.defaultChars) });
            $('empty-state').hidden = !!buffer;
            refreshCostUI();
          }
        } else if (event.done) {
          finished = true;
          endStop();
          flushRender();
          // 自動續寫出狀況（例如重複迴圈）時，伺服器只保存刪掉重複後的正文；畫面改用它重繪。
          if (typeof event.content === 'string') {
            buffer = event.content;
            renderContent(buffer);
          }
          setGeneratingUI(false, model.name);
          setBalance(event.balance);
          showGenerationCosts(event);
          cfg.chapterStatus = 'done';
          cfg.chapterWords = event.words;
          cfg.chapterModel = event.model;
          var chapterInfo = cfg.chapters.find(function (c) { return c.id === cfg.chapterId; });
          if (chapterInfo) chapterInfo.status = 'done';
          $('chapter-meta').textContent = T.statusDone + ' · ' + num(event.words) + ' ' + T.wordsSuffix + ' · ' + event.model;
          updateSidebarItem(T.statusDone, num(event.words) + ' ' + T.wordsSuffix, 'tag tag-accent');
          setDoneActionsHidden(false);
          // 已發布的章節重新生成後，草稿就與發布版本不同。
          if (cfg.chapterPublished) applyPublicationState({ has_unpublished_changes: true });
          refreshCostUI();
        }
      }

      return window.Texere.stream.consumeJSON(resp, handleEvent).then(function () {
        if (finished) return;
        if (started || stopRequested) awaitOutcome(stopRequested ? 'stopped' : 'interrupted');
        else fail(T.errStream);
      });
    }).catch(function () {
      if (!generating || finished) return;
      if (started || stopRequested) { awaitOutcome(stopRequested ? 'stopped' : 'interrupted'); return; }
      endStop();
      showError(T.errStream);
      setGeneratingUI(false, model.name);
      restoreChapterUI(snap);
    });
  }

  /* 向伺服器確認生成結束後的章節狀態（作者限定、不快取的發布預覽 API），結束後重新載入更新餘額與註記。 */
  var noticeKey = 'texere:studio-notice:' + cfg.userId + ':' + cfg.chapterId;
  var outcomeClient = null;
  function readChapterState() {
    if (!outcomeClient) outcomeClient = window.Texere.http.createClient({ csrf: cfg.csrf });
    return outcomeClient('GET', cfg.urls.publication).then(readJSON).catch(function () { return null; });
  }
  function outcomeKind(before, chapter) {
    var content = chapter.content || '';
    if (chapter.status === 'done') return content === before ? 'restored' : 'completed';
    if (content.trim() && content !== before) return 'partial';
    return 'empty';
  }
  function showGenerationNotice(notice) {
    var box = $('gen-notice');
    if (!box || !notice) return;
    var messages = {
      restored: T.genStoppedRestored, completed: T.genStoppedCompleted,
      partial: T.genStoppedPartial, empty: T.genStoppedEmpty,
    };
    var text = messages[notice.kind];
    if (!text) return;
    var billing = notice.kind !== 'empty' && T.genStopBilling ? ' ' + T.genStopBilling : '';
    box.textContent = fmt(text, { n: num(notice.n || 0) }) + billing;
    box.hidden = false;
  }
  function showStopPending() {
    $('gen-status-text').textContent = T.genStopPending || T.errStream;
    if (reloadButton) reloadButton.hidden = false;
  }
  function settleOutcome(options, chapter) {
    var notice = options.observe ? null : { kind: outcomeKind(options.before, chapter), n: wordCount(chapter.content || '') };
    setGeneratingUI(false, options.modelName || '');
    if (notice === null || writeSession(noticeKey, JSON.stringify(notice))) {
      flushEdits().then(function () { window.location.reload(); }, function () { window.location.reload(); });
      return;
    }
    // 瀏覽器不給暫存提示時就地更新畫面，並提供重新整理取得最新餘額。
    renderContent(chapter.content || '');
    applyContentState({ status: chapter.status, word_count: chapter.word_count });
    applyPublicationState(chapter);
    showGenerationNotice(notice);
    if (reloadButton) reloadButton.hidden = false;
  }
  function watchOutcome(options) {
    awaitingOutcome = true;
    var startedAt = Date.now();
    var delays = [800, 1500, 2000, 3000, 5000];
    var attempt = 0;
    var pendingShown = false;
    function schedule() {
      var elapsed = Date.now() - startedAt;
      if (elapsed > 90000 && !pendingShown) { pendingShown = true; showStopPending(); }
      // 上游讀取逾時為 300 秒；超過六分鐘仍未結束就停止輪詢，留下重新整理按鈕。
      if (elapsed > 360000) return;
      var delay = elapsed > 90000 ? 15000 : delays[Math.min(attempt, delays.length - 1)];
      attempt += 1;
      setTimeout(poll, delay);
    }
    function poll() {
      readChapterState().then(function (result) {
        if (result && result.status === 404) { window.location.reload(); return; }
        if (!result || !result.ok || !result.data || !result.data.chapter) { schedule(); return; }
        if (result.data.chapter.status === 'generating') { schedule(); return; }
        settleOutcome(options, result.data.chapter);
      });
    }
    poll();
  }

  /* ── 重新生成：先確認並讓作者當場追加要求 ── */
  var regenDialog = $('regen-dialog');
  var regenPrompt = $('regen-prompt');
  var regenController = dialogController(regenDialog, { initialFocus: function () { return regenPrompt; } });
  attachLimitCounter(regenPrompt, limits.regen);

  function closeRegenDialog() { regenController.close(); }

  function regenMode() {
    var picked = regenDialog.querySelector('input[name="regen-mode"]:checked');
    return picked ? picked.value : 'rewrite';
  }

  /* 說明與費用跟著選的模式走：重寫照預設篇幅、延伸照擴寫目標 */
  function refreshRegenDialog() {
    var mode = regenMode();
    regenDialog.querySelectorAll('[data-regen-hint]').forEach(function (el) {
      el.hidden = el.dataset.regenHint !== mode;
    });
    var expandHint = regenDialog.querySelector('[data-regen-hint="expand"]');
    if (expandHint) {
      var target = Math.max(cfg.defaultChars, Math.ceil(cfg.chapterWords * cfg.expandGrowth));
      expandHint.textContent = fmt(T.regenExpandHint, { n: num(target) });
    }
    $('regen-confirm-btn').textContent = fmt(T.regenConfirm, { cost: costFor(mode) });
  }

  /* 首次生成一鍵直送；已經有內文的重新生成會整段覆蓋，先跳視窗確認。 */
  function requestGenerate() {
    if (generating || generationPreparing) return;
    if (cfg.chapterStatus !== 'done') { generate(''); return; }
    generationPreparing = true;
    flushEdits().then(function (saved) {
      if (!saved) { showError(T.saveFailed); return; }
      refreshCostUI();
      refreshRegenDialog();
      regenController.open($('generate-btn'));
    }).catch(function () { showError(T.errGenerate); }).finally(function () { generationPreparing = false; });
  }
  regenDialog.addEventListener('change', function (e) {
    if (e.target.name === 'regen-mode') refreshRegenDialog();
  });

  regenDialog.addEventListener('click', function (e) {
    if (e.target.hasAttribute && e.target.hasAttribute('data-regen-cancel')) closeRegenDialog();
  });
  regenPrompt.addEventListener('keydown', function (e) {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) $('regen-confirm-btn').click();
  });
  $('regen-confirm-btn').addEventListener('click', function () {
    // 追加要求超過上限時不送出，原文留在欄位裡由作者刪減。
    if (limits.regen && charCount(regenPrompt.value) > limits.regen) { regenPrompt.focus(); return; }
    closeRegenDialog();
    // 輸入的內容留在欄位裡，連續重試不必重打
    generate(regenPrompt.value, regenMode());
  });

  $('generate-btn').addEventListener('click', requestGenerate);
  var regenBtn = $('regen-btn');
  if (regenBtn) regenBtn.addEventListener('click', requestGenerate);

  /* ── 內文手動編輯 ── */
  var contentEditor = $('content-editor');
  var editContentBtn = $('edit-content-btn');
  var saveNote = $('content-save-note');
  var editingContent = false;
  // 編輯狀態依會員與章節記在這個分頁；切章、重新整理後回到同一個狀態。
  var editingKey = 'texere:studio-editing:' + cfg.userId + ':' + cfg.chapterId;
  var contentCount = $('content-editor-count');
  var contentGrower = assist ? assist.autoGrow(contentEditor, { window: window }) : null;
  var contentCounter = attachLimitCounter(contentEditor, limits.content, {
    element: $('content-editor-limit'), hideWhenOk: true, template: T.contentLimit,
  });
  var countFrame = null;
  function updateContentCount() {
    countFrame = null;
    if (contentCount) contentCount.textContent = fmt(T.contentWordCount || '{n}', { n: num(wordCount(contentEditor.value)) });
  }
  function scheduleContentCount() {
    if (typeof window.requestAnimationFrame !== 'function') { updateContentCount(); return; }
    if (countFrame === null) countFrame = window.requestAnimationFrame(updateContentCount);
  }
  function refreshDblclickHint() {
    var hint = $('content-dblclick-hint');
    if (hint) hint.hidden = editingContent || generating || !contentEditor.value.trim();
  }

  function setSaveNote(text, isError) {
    saveNote.textContent = text;
    saveNote.style.color = isError ? 'var(--color-danger)' : 'var(--color-accent-700)';
    saveNote.hidden = !text;
  }

  /* 手改內文會連帶改變字數與狀態（有字＝可讀，清空＝退回草稿），畫面各處一起同步。 */
  function applyContentState(data) {
    cfg.chapterStatus = data.status;
    cfg.chapterWords = data.word_count;
    var info = cfg.chapters.find(function (c) { return c.id === cfg.chapterId; });
    if (info) info.status = data.status;
    if (data.status === 'done') {
      $('chapter-meta').textContent = T.statusDone + ' · ' + num(data.word_count) + ' ' + T.wordsSuffix
        + (cfg.chapterModel ? ' · ' + cfg.chapterModel : '');
      updateSidebarItem(T.statusDone, num(data.word_count) + ' ' + T.wordsSuffix, 'tag tag-accent');
      setDoneActionsHidden(editingContent);
    } else {
      $('chapter-meta').textContent = fmt(T.draftEstimate, { n: num(cfg.defaultChars) });
      updateSidebarItem(T.statusDraft, T.notGenerated, 'tag tag-neutral');
      setDoneActionsHidden(true);
    }
    refreshCostUI();
  }

  function saveContent() {
    var content = contentEditor.value;
    // 超過上限的正文不送出：伺服器會截斷，前端保留全文並標示原因。
    if (!withinLimit('content', contentEditor, limits.content)) return Promise.resolve(false);
    return api('PATCH', cfg.urls.chapter, withSession({ content: content })).then(readJSON).then(function (result) {
      if (!result.ok) {
        if (content === contentEditor.value) setSaveNote(errorOf(result, T.contentSaveFailed), true);
        return false;
      }
      if (content === contentEditor.value) {
        applyContentState(result.data);
        applyPublicationState(result.data);
        setSaveNote(fmt(T.contentSaved, { n: num(result.data.word_count) }), false);
      }
      return true;
    }).catch(function () {
      if (content === contentEditor.value) setSaveNote(T.errNetwork, true);
      return false;
    });
  }

  /* options.remember=false：生成暫時收起編輯框時不改作者的編輯偏好；focus=false：載入還原時不搶捲動位置。 */
  function setContentEditing(on, options) {
    options = options || {};
    editingContent = on;
    contentEditor.hidden = !on;
    $('chapter-content').hidden = on;
    editContentBtn.textContent = on ? T.editContentDone : T.editContent;
    editContentBtn.setAttribute('aria-expanded', String(on));
    if (options.remember !== false) writeSession(editingKey, on ? '1' : null);
    if (contentCount) contentCount.hidden = !on;
    if (on) {
      $('empty-state').hidden = true;
      $('gen-error').hidden = true;
      setDoneActionsHidden(true);
      updateContentCount();
      if (contentGrower) contentGrower.refresh(true);
      if (contentCounter) contentCounter.update();
      if (options.focus === false) contentEditor.focus({ preventScroll: true });
      else contentEditor.focus();
    } else {
      renderContent(contentEditor.value);
      $('empty-state').hidden = !(cfg.chapterStatus === 'draft' && !contentEditor.value.trim());
      setDoneActionsHidden(cfg.chapterStatus !== 'done');
      setSaveNote('', false);
    }
    refreshDblclickHint();
  }

  editContentBtn.addEventListener('click', function () {
    if (generating) return;
    if (!editingContent) { setContentEditing(true); return; }
    cancelDebounce('content');   // 收工時直接存，不等 debounce
    if (!withinLimit('content', contentEditor, limits.content)) { contentEditor.focus(); return; }
    saveContent().then(function (ok) {
      if (ok) setContentEditing(false);     // 沒存成功就留在編輯狀態，別讓改動不見
    });
  });

  contentEditor.addEventListener('input', function () {
    scheduleContentCount();
    if (!withinLimit('content', contentEditor, limits.content)) { setSaveNote('', false); return; }
    setSaveNote(T.contentSaving, false);
    debounce('content', saveContent);
  });

  /* 雙擊段落直接進入編輯，游標放在該段開頭。段落規則與伺服器 Chapter.paragraphs 相同：非空白的一行就是一段。 */
  function paragraphOffset(text, index) {
    var pattern = /[^\n]+/g;
    var match, seen = -1;
    while ((match = pattern.exec(text))) {
      if (!match[0].trim()) continue;
      seen += 1;
      if (seen === index) return match.index + (match[0].length - match[0].replace(/^\s+/, '').length);
    }
    return text.length;
  }
  function placeCaretAtParagraph(index) {
    var offset = paragraphOffset(contentEditor.value, index);
    try { contentEditor.setSelectionRange(offset, offset); } catch (_) { /* 不支援時游標留在開頭 */ }
    if (typeof contentEditor.getBoundingClientRect !== 'function' || typeof window.scrollBy !== 'function') return;
    // 自動長高後的編輯框與全文同高，依字元位置估算捲動量，讓該段出現在視窗上方三分之一處。
    var rect = contentEditor.getBoundingClientRect();
    var ratio = contentEditor.value.length ? offset / contentEditor.value.length : 0;
    window.scrollBy(0, rect.top + rect.height * ratio - window.innerHeight / 3);
  }
  $('chapter-content').addEventListener('dblclick', function (event) {
    if (generating || editingContent) return;
    var para = event.target && event.target.closest ? event.target.closest('[data-para-index]') : null;
    setContentEditing(true, { focus: false });
    if (para) placeCaretAtParagraph(Number(para.dataset.paraIndex));
  });
  var emptyWrite = $('empty-write-btn');
  if (emptyWrite) emptyWrite.addEventListener('click', function () {
    if (generating) return;
    showView('content', true);
    setContentEditing(true);
  });

  /* 版本 POST 使用原始 HTTP client，不能讓自動儲存重試舊還原請求。 */
  (function () {
    var dialog = $('chapter-revisions-dialog');
    var button = $('chapter-revisions-btn');
    if (!dialog || !button || !window.Texere.revisions || !cfg.urls.revisions
        || !cfg.urls.revision || !cfg.urls.restoreRevision) return;
    var send = window.Texere.http.createClient({ csrf: cfg.csrf });
    function request(method, url, payload) {
      return send(method, url, payload).then(readJSON).then(function (result) {
        if (!result.ok) throw new Error(errorOf(result, dialog.dataset.failed));
        return result.data;
      });
    }
    window.Texere.revisions.mount(dialog, button, {
      flush: flushEdits,
      isBusy: function () { return generating || cfg.chapterStatus === 'generating'; },
      list: function () { return request('GET', cfg.urls.revisions); },
      get: function (id) { return request('GET', cfg.urls.revision.replace('{id}', id)); },
      restore: function (id, payload) {
        return request('POST', cfg.urls.restoreRevision.replace('{id}', id), payload);
      },
      onRestored: function () { window.location.reload(); },
    });
  })();

  /* 發布先完成自動儲存，預覽 token 交由伺服器核對；不自動重送 POST。 */
  (function () {
    var dialog = $('chapter-publication-dialog'), button = $('chapter-publication-btn');
    if (!dialog || !button || !cfg.urls.publication || !window.Texere.chapterPublication) return;
    var send = window.Texere.http.createClient({ csrf: cfg.csrf });
    function request(method, payload) {
      return send(method, cfg.urls.publication, payload).then(readJSON).then(function (result) {
        if (!result.ok) throw new Error(errorOf(result, dialog.dataset.failed));
        return result.data;
      });
    }
    window.Texere.chapterPublication.mount(dialog, button, {
      flush: flushEdits,
      isBusy: function () { return generating || cfg.chapterStatus === 'generating'; },
      get: function () { return request('GET'); },
      post: function (payload) { return request('POST', payload); },
      onPublished: function (data, message) {
        applyPublicationState({ published_at: true, has_unpublished_changes: false, scheduled_publish_at: null });
        showPublicationOutcome(message);
      },
      onScheduled: function (data, message) {
        applyPublicationState({ scheduled_publish_at: data ? data.scheduled_publish_at : null });
        if (data && data.scheduled_publish_at) showPublicationOutcome(message);
      },
    });
  })();

  function isTaskTopupLink(link) {
    if (!cfg.taskReturnToken || !link) return false;
    try {
      var url = new URL(link.href, window.location.href);
      var packs = new URL(cfg.taskPacksUrl, window.location.href);
      return url.origin === packs.origin && url.pathname === packs.pathname;
    } catch (_) { return false; }
  }

  var taskReturnController;
  if (cfg.taskReturnToken && window.Texere.taskReturn) {
    // sessionStorage 可能被瀏覽器停用；交由 prepare 回報失敗，不能直接離開。
    var taskStorage;
    try { taskStorage = window.sessionStorage; } catch (_) { taskStorage = null; }
    taskReturnController = window.Texere.taskReturn.create({
      token: cfg.taskReturnToken, userId: cfg.userId, bookId: cfg.bookId, chapterId: cfg.chapterId,
      storage: taskStorage, flush: flushEdits,
      persistDraft: function () { return !generating && !generationPreparing && !aiComposer.isBusy() && aiComposer.persistDraft(); },
    });
    document.addEventListener('click', function (event) {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button > 0) return;
      var link = event.target.closest('a[href]');
      if (!isTaskTopupLink(link) || link.target === '_blank') return;
      event.preventDefault();
      taskReturnController.prepare(function () {
        var grid = document.querySelector('.studio-grid');
        return { tab: grid ? grid.dataset.tab : 'write', operation: lastTaskOperation,
          composerKey: returnComposerKey || aiComposer.descriptorKey(),
          regen: { prompt: regenPrompt.value, mode: regenMode() } };
      }).then(function (saved) {
        if (saved) {
          var destination = new URL(link.href, window.location.href);
          destination.searchParams.set('return_task', cfg.taskReturnToken);
          window.location.href = destination.href;
        } else showError(cfg.taskReturnSaveFailed || T.saveFailed);
      });
    });
  }

  /* ── 複製整本：先完成自動儲存，再打開私人的副本 ── */
  (function () {
    var button = $('duplicate-book-btn');
    var dialog = $('book-duplicate-dialog');
    if (!button || !dialog) return;
    var panel = dialog.querySelector('[role="dialog"]');
    var confirm = dialog.querySelector('[data-duplicate-confirm]');
    var cancel = dialog.querySelector('[data-duplicate-cancel]');
    var error = dialog.querySelector('[data-duplicate-error]');
    var label = confirm.textContent;
    var busy = false;

    function close() {
      if (busy) return;
      dialog.hidden = true;
      button.focus();
    }
    function setBusy(value) {
      busy = value;
      button.disabled = confirm.disabled = cancel.disabled = value;
      confirm.textContent = value ? dialog.dataset.busyText : label;
      panel.setAttribute('aria-busy', String(value));
      if (value) panel.focus();
    }
    function isGenerating() { return generating || aiComposer.isBusy(); }
    function showFailure(message) {
      error.textContent = message;
      error.hidden = false;
      setBusy(false);
      confirm.focus();
    }

    button.addEventListener('click', function () {
      $('book-duplicate-body').textContent = fmt(dialog.dataset.bodyText, { title: $('book-title').value });
      error.hidden = true;
      dialog.hidden = false;
      cancel.focus();
    });
    dialog.addEventListener('click', function (event) {
      if (event.target === dialog || event.target === cancel) close();
    });
    document.addEventListener('keydown', function (event) {
      if (dialog.hidden || !dialog.contains(event.target)) return;
      if (event.key === 'Escape') { event.preventDefault(); close(); }
      if (event.key === 'Tab') {
        event.preventDefault();
        if (busy) panel.focus();
        else (document.activeElement === cancel ? confirm : cancel).focus();
      }
    });
    confirm.addEventListener('click', function () {
      if (busy) return;
      if (isGenerating() || !$('book-title').value.trim()) {
        error.textContent = isGenerating() ? dialog.dataset.generatingText : dialog.dataset.saveErrorText;
        error.hidden = false;
        return;
      }
      setBusy(true);
      error.hidden = true;
      flushEdits().then(function (saved) {
        if (!saved) { showFailure(dialog.dataset.saveErrorText); return null; }
        if (isGenerating()) { showFailure(dialog.dataset.generatingText); return null; }
        return api('POST', cfg.urls.duplicate_book).then(readJSON);
      }).then(function (result) {
        if (!result) return;
        if (!result.ok || !result.data.url) {
          showFailure(errorOf(result, dialog.dataset.errorText));
          return;
        }
        window.location.href = result.data.url;
      }).catch(function () {
        showFailure(dialog.dataset.errorText);
      });
    });
  })();

  /* ── 刪除整本：確認後直接回我的書櫃 ── */
  (function () {
    var btn = $('delete-book-btn');
    var dialog = $('book-delete-dialog');
    if (!btn || !dialog) return;
    var confirmBtn = $('book-delete-confirm');
    var typed = $('book-delete-input');
    var typedLabel = $('book-delete-input-label');
    var deleting = false;
    // 刪除整本無法復原：輸入目前書名後才開放確認，避免手滑。
    function matches() { return !typed || typed.value.trim() === String(cfg.bookTitle || '').trim(); }
    function sync() { confirmBtn.disabled = deleting || !matches(); }
    var controller = dialogController(dialog, {
      initialFocus: function () { return typed || dialog.querySelector('[data-book-delete-cancel]'); },
      canClose: function () { return !deleting; },
      onOpen: function () {
        if (typed) typed.value = '';
        if (typedLabel && T.bookDeleteTypeLabel) typedLabel.textContent = fmt(T.bookDeleteTypeLabel, { title: cfg.bookTitle });
        sync();
      },
    });
    function close(force) { controller.close(force); }
    btn.addEventListener('click', function () { controller.open(btn); });
    dialog.addEventListener('click', function (e) {
      if (e.target.hasAttribute && e.target.hasAttribute('data-book-delete-cancel')) close();
    });
    if (typed) typed.addEventListener('input', sync);
    confirmBtn.addEventListener('click', function () {
      if (deleting || !matches()) return;
      deleting = true;
      sync();
      api('DELETE', cfg.urls.book).then(readJSON).then(function (result) {
        if (result.ok) {
          window.location.href = result.data.next; return;
        }
        deleting = false;
        close(true);
        showError(errorOf(result, T.errNetwork));
        sync();
      }).catch(function () {
        deleting = false;
        close(true);
        showError(T.errNetwork);
        sync();
      });
    });
  })();

  /* ── 刪除本章 ── */
  var deleteBtn = $('delete-chapter-btn');
  var deleteDialog = $('delete-dialog');
  var deletingChapter = false;

  var deleteController = dialogController(deleteDialog, {
    initialFocus: function () { return deleteDialog.querySelector('[data-delete-cancel]'); },
    canClose: function () { return !deletingChapter; },
  });
  function closeDeleteDialog() { deleteController.close(); }
  function setDeletingChapter(on) {
    deletingChapter = on;
  }

  deleteBtn.addEventListener('click', function () {
    if (generating || deleteBtn.disabled) return;
    // 內文開框當下組字：拖動排序或改章名之後，寫死在頁面裡的章次會過期
    var body = deleteDialog.querySelector('[data-delete-dialog-body]');
    var no = document.querySelector('[data-current-ch-no]');
    if (body && no) {
      // 唯一的一章刪掉之後，工作台會補一章空白的第一章，事前先講清楚
      var last = document.querySelectorAll('[data-chapter-item]').length < 2;
      body.textContent = fmt(last ? T.deleteBodyLast : T.deleteBody, {
        chapter: no.textContent,
        title: $('chapter-title').textContent,
      });
    }
    deleteController.open(deleteBtn);
  });
  deleteDialog.addEventListener('click', function (e) {
    if (e.target.hasAttribute && e.target.hasAttribute('data-delete-cancel')) closeDeleteDialog();
  });
  $('delete-confirm-btn').addEventListener('click', function () {
    if (deletingChapter) return;
    var btn = this;
    btn.disabled = true;
    setDeletingChapter(true);
    flushEdits().then(function (saved) {
      if (!saved) { showError(T.saveFailed); setDeletingChapter(false); btn.disabled = false; return null; }
      return api('DELETE', cfg.urls.chapter).then(readJSON);
    }).then(function (result) {
      if (!result) return;
      if (result.ok) {
        window.location.href = result.data.next;   // 刪的一定是眼前這章，退回前一章
        return;
      }
      setDeletingChapter(false);
      closeDeleteDialog();
      showError(errorOf(result, T.errNetwork));
      btn.disabled = false;
    }).catch(function () {
      setDeletingChapter(false);
      closeDeleteDialog();
      showError(T.errNetwork);
      btn.disabled = false;
    });
  });

  /* ── 出版設定 ── */
  function bindPublishToggle(name, field) {
    bindChoice(name, function (value) {
      var payload = {};
      payload[field] = value === '1';
      return payload;
    }, { saved: function (data) {
      var note = $('pub-note');            // 全局設定已拿掉這行說明，沒有就跳過
      if (note) note.textContent = data.publish_note;
      applyBookState(data);
    } });
  }
  bindPublishToggle('pub', 'is_public');
  bindPublishToggle('fin', 'is_finished');

  /* 書名：在全局設定改，左欄與分頁標題跟著換。 */
  var titleInput = $('book-title');
  if (titleInput) {
    titleInput.addEventListener('input', function () {
      var value = titleInput.value;
      if (!value.trim()) {
        cancelDebounce('booktitle');
        setInvalid('booktitle', titleInput, T.bookTitleRequired);
        return;
      }
      clearInvalid('booktitle');
      debounce('booktitle', function () {
        api('PATCH', cfg.urls.book, { title: value }).then(function (resp) {
          return resp.ok ? resp.json() : null;
        }).then(function (data) {
          if (!data) return;
          applyBookState(data);
        });
      });
    });
  }

  /* 分類與簡介：書櫃卡片上看得到的兩個欄位，直接在工作台改。 */
  bindChoice('genre', function (value) { return { genre_id: value }; }, { saved: applyBookState });
  $('book-blurb').addEventListener('input', function () {
    var value = this.value;
    debounce('blurb', function () {
      api('PATCH', cfg.urls.book, { blurb: value });
    });
  });

  /* ── 角色與物件的設定面板：左邊挑一筆、右邊編修，欄位改完自動存 ──
     兩邊的操作一模一樣（自動儲存、拖動排序、刪除前先問、AI 補完），
     差別只在資料屬性的前綴（data-character-* ／ data-prop-*）、左欄要不要分組
     （角色分主角與其他角色，物件只有一組），以及新增一筆時要不要動範本。 */
  function bindEntityPanel(opts) {
    var kind = opts.kind;                                       // 'character' | 'prop'
    function sel(name) { return '[data-' + kind + '-' + name + ']'; }
    function dataKey(name) { return kind + name; }              // dataset 上的駝峰鍵

    var forms = document.querySelector(sel('forms'));
    if (!forms) return;
    var empty = document.querySelector(sel('empty'));
    var lists = {};
    document.querySelectorAll(sel('list')).forEach(function (el) {
      lists[el.dataset[dataKey('List')]] = el;
    });
    var itemTpl = $(kind + '-item-template');
    var formTpl = $(kind + '-form-template');
    var T2 = opts.texts;

    function itemOf(id) { return document.querySelector('[data-' + kind + '-item="' + id + '"]'); }
    function formOf(id) { return forms.querySelector('[data-' + kind + '-form="' + id + '"]'); }
    function urlOf(id) { return opts.url.replace('{id}', id); }

    function select(id) {
      forms.querySelectorAll(sel('form')).forEach(function (f) {
        f.hidden = f.dataset[dataKey('Form')] !== String(id);
        if (!f.hidden) regrowDetails(f);
      });
      document.querySelectorAll(sel('item')).forEach(function (b) {
        b.classList.toggle('is-current', b.dataset[dataKey('Item')] === String(id));
      });
      if (empty) empty.hidden = id !== null;
      closeWorkspaceNavigation();
    }

    function syncItem(id) {
      var form = formOf(id), item = itemOf(id);
      if (!form || !item) return;
      var name = form.querySelector('[data-field="name"]').value.trim();
      item.querySelector(sel('name')).textContent = name || T2.untitled;
      item.querySelector(sel('sub')).textContent = form.querySelector('[data-field="summary"]').value.trim();
    }

    function note(id, text) {
      var el = formOf(id) && formOf(id).querySelector(sel('note'));
      if (!el) return;
      el.textContent = text;
      el.hidden = !text;
    }

    entityRetryHandlers.push(function (url, data) {
      if (data.id === undefined || url !== urlOf(data.id) || !formOf(data.id)) return;
      syncItem(data.id);
      note(data.id, T2.saved);
    });

    /* 欄位一改就存；名稱與一句話同時是左欄那一列的標題與副標，存完一起同步 */
    function save(id, payload) {
      note(id, T2.saving);
      var request = (
        kind === 'character' && Object.prototype.hasOwnProperty.call(payload, 'ai_notes')
      ) ? queueCharacterAiNotesSave(id, payload.ai_notes) : api('PATCH', urlOf(id), payload).then(readJSON);
      return request.then(function (result) {
        if (!result) return;
        if (!result.ok) { note(id, errorOf(result, T.errNetwork)); return; }
        note(id, T2.saved);
        syncItem(id);
      }).catch(function () { note(id, T.errNetwork); });
    }

    /* 刪除前先問一次：設定寫得很長，手滑刪掉就沒了 */
    var dialog = $(kind + '-delete-dialog');
    var pending = null;
    var dialogControl = dialogController(dialog, {
      initialFocus: function () { return dialog.querySelector('[data-' + kind + '-delete-cancel]'); },
    });
    function closeDialog() { if (dialogControl) dialogControl.close(); pending = null; }
    function askDelete(id, name, trigger) {
      if (!dialog) { doDelete(id); return; }
      pending = id;
      dialog.querySelector(sel('delete-body')).textContent =
        fmt(T2.deleteBody, { name: name || T2.untitled });
      dialogControl.open(trigger);
    }
    function doDelete(id) {
      api('DELETE', urlOf(id)).then(function (resp) {
        if (!resp.ok) {
          return readJSON(resp).then(function (result) {
            var message = errorOf(result, T.errNetwork);
            note(id, message);
            showError(message);
          });
        }
        // 只在刪除成功後丟棄待送出的修改，失敗時仍保留作者的編輯。
        ['name', 'summary', 'profile', 'ai_notes', 'details', 'chapters'].forEach(function (field) {
          cancelDebounce(kind + id + field);
          clearInvalid(kind + id + field);
        });
        var item = itemOf(id), form = formOf(id);
        if (item) item.remove();
        if (form) form.remove();
        if (opts.afterListChange) opts.afterListChange(lists);
        var next = document.querySelector(sel('item'));
        select(next ? next.dataset[dataKey('Item')] : null);
        if (empty && !next) empty.textContent = T2.empty;
      }).catch(function () { note(id, T.errNetwork); });
    }
    if (dialog) {
      dialog.addEventListener('click', function (e) {
        if (!e.target.hasAttribute) return;
        if (e.target.hasAttribute('data-' + kind + '-delete-cancel')) closeDialog();
        if (e.target.hasAttribute('data-' + kind + '-delete-confirm')) {
          var id = pending;
          closeDialog();
          if (id !== null) doDelete(id);
        }
      });
    }

    function fieldLimit(field) {
      if (field === 'ai_notes') return limits.aiNotes;
      if (field === 'profile') return kind === 'character' ? limits.characterProfile : limits.propProfile;
      return 0;   // 名稱與一句話仍由原生 maxlength 限制
    }

    function bindForm(form) {
      var id = form.dataset[dataKey('Form')];
      window.Texere.studioAccessibility.bindLabels(form, kind + '-' + id);
      form.querySelectorAll('[data-field="name"], [data-field="summary"], [data-field="profile"], [data-field="ai_notes"]').forEach(function (el) {
        var limit = fieldLimit(el.dataset.field);
        if (limit) attachLimitCounter(el, limit);
        el.addEventListener('input', function () {
          var payload = {};
          payload[el.dataset.field] = el.value;
          syncItem(id);
          if (!withinLimit(kind + id + el.dataset.field, el, limit)) return;
          debounce(kind + id + el.dataset.field, function () { save(id, payload); });
        });
      });
      form.querySelector(sel('delete')).addEventListener('click', function () {
        askDelete(id, form.querySelector('[data-field="name"]').value.trim(), form.querySelector(sel('delete')));
      });
      bindDetailBlock({
        block: form.querySelector('[data-detail-block="' + kind + '"]'),
        key: kind + id + 'details',
        save: function (rows) { save(id, { prompt_details: rows }); },
      });
      bindAiButton({
        key: kind + ':' + id,
        scope: kind, resourceId: Number(id),
        context: function () {
          return fmt(kind === 'character' ? T.aiTargetCharacter : T.aiTargetProp, {
            name: form.querySelector('[data-field="name"]').value.trim() || T2.untitled,
          });
        },
        block: form.querySelector('[data-detail-block="' + kind + '"]'),
        supplement: form.querySelector('[data-field="profile"]'),
        url: opts.suggestUrl.replace('{id}', id),
        note: form.querySelector(sel('note')),
        // 全空的卡片由模型連名字與一句話一起給，左欄那一列也要跟著換
        extras: function (data) {
          if (data.name) form.querySelector('[data-field="name"]').value = data.name;
          if (data.summary) form.querySelector('[data-field="summary"]').value = data.summary;
          syncItem(id);
        },
      });
      var picks = form.querySelector('[data-chapter-picks]');
      if (picks) {
        picks.addEventListener('change', function (e) {
          if (!e.target.hasAttribute('data-chapter-pick')) return;
          var ids = Array.prototype.filter.call(
            picks.querySelectorAll('[data-chapter-pick]'),
            function (box) { return box.checked; }
          ).map(function (box) { return Number(box.value); });
          var count = picks.querySelector('[data-picks-count]');
          if (count) count.textContent = ids.length ? fmt(T.chapterScopeSelected, { n: ids.length }) : T.chapterScopeAll;
          if (kind === 'character') refreshCostUI();
          debounce(kind + id + 'chapters', function () { save(id, { chapter_ids: ids }); });
        });
      }
    }

    document.querySelectorAll(sel('item')).forEach(function (b) {
      b.addEventListener('click', function () { select(b.dataset[dataKey('Item')]); });
    });
    forms.querySelectorAll(sel('form')).forEach(bindForm);

    /* 拖動排序：放開即存，新順序就是寫進提示的順序（角色的主角固定最前，不參與） */
    var sortable = lists[opts.sortable];
    bindStudioOrder(sortable, sel('item'), function (items) {
      var ids = items.map(function (el) { return Number(el.dataset[dataKey('Item')]); });
      return api('PUT', opts.orderUrl, { ids: ids }).then(readJSON).then(function (result) {
        if (!result.ok) throw new Error(errorOf(result, T.errNetwork));
      });
    }, function (el) { return el.dataset[dataKey('Item')]; }, function (el) {
      return el.querySelector(sel('name')).textContent;
    });

    document.querySelectorAll(sel('add')).forEach(function (btn) {
      btn.addEventListener('click', function () {
        btn.disabled = true;
        api('POST', opts.collectionUrl, opts.newPayload(btn.dataset[dataKey('Add')]))
          .then(readJSON).then(function (result) {
            if (!result.ok) { showError(errorOf(result, T.errNetwork)); return; }
            var entity = result.data;
            var group = opts.groupOf(entity);
            var item = itemTpl.content.firstElementChild.cloneNode(true);
            item.dataset[dataKey('Item')] = entity.id;
            item.draggable = group === opts.sortable;
            item.querySelector(sel('name')).textContent = entity.name;
            item.addEventListener('click', function () { select(entity.id); });
            lists[group].appendChild(item);
            var form = formTpl.content.firstElementChild.cloneNode(true);
            form.dataset[dataKey('Form')] = entity.id;
            var presetRows = form.querySelector('[data-detail-block="' + kind + '"] [data-detail-rows]');
            if (presetRows) {
              opts.presetLabels.forEach(function (label) {
                presetRows.appendChild(newDetailRow(label));
              });
            }
            if (opts.onNewForm) opts.onNewForm(form, entity);
            form.querySelector('[data-field="name"]').value = entity.name;
            forms.appendChild(form);
            bindForm(form);
            if (opts.afterListChange) opts.afterListChange(lists);
            select(entity.id);
            form.querySelector('[data-field="name"]').focus();
            form.querySelector('[data-field="name"]').select();
          })
          .catch(function () { showError(T.errNetwork); })
          .finally(function () { btn.disabled = false; });
      });
    });

    var first = document.querySelector(sel('item'));
    if (first) select(first.dataset[dataKey('Item')]);
  }

  /* 主要角色設定：主角與其他角色分成兩份清單，只有其他角色能拖動換序 */
  bindEntityPanel({
    kind: 'character',
    url: cfg.urls.character,
    collectionUrl: cfg.urls.characters,
    orderUrl: cfg.urls.characterOrder,
    suggestUrl: cfg.urls.characterProfileSuggestions,
    sortable: 'main',
    presetLabels: cfg.characterPresetLabels,
    texts: {
      saving: T.characterSaving,
      saved: T.characterSaved,
      untitled: T.characterUntitled,
      empty: T.characterEmpty,
      deleteBody: T.characterDeleteBody,
    },
    newPayload: function (role) { return { role: role, name: T.characterUntitled }; },
    groupOf: function (c) { return c.role; },
    onNewForm: function (form, c) {
      form.dataset.characterRole = c.role;
      // 主角每一章都會帶，不給指定出場章節
      var picks = form.querySelector('[data-chapter-picks]');
      if (picks && c.role === 'lead') picks.remove();
      form.querySelector('[data-name-label]').textContent =
        c.role === 'lead' ? T.leadName : T.mainName;
    },
    afterListChange: function (lists) {
      // 一本書只能有一位主角，已經有了就把「新增主角」收起來
      var addLead = document.querySelector('[data-character-add="lead"]');
      if (addLead) addLead.hidden = lists.lead.children.length > 0;
      cfg.hasChapterCharacters = false;
      refreshCostUI();
    },
  });

  /* 物件設定：沒有定位之分，一份清單全部可拖 */
  bindEntityPanel({
    kind: 'prop',
    url: cfg.urls.prop,
    collectionUrl: cfg.urls.props,
    orderUrl: cfg.urls.propOrder,
    suggestUrl: cfg.urls.propProfileSuggestions,
    sortable: 'prop',
    presetLabels: cfg.propPresetLabels,
    texts: {
      saving: T.propSaving,
      saved: T.propSaved,
      untitled: T.propUntitled,
      empty: T.propEmpty,
      deleteBody: T.propDeleteBody,
    },
    newPayload: function () { return { name: T.propUntitled }; },
    groupOf: function () { return 'prop'; },
  });

  /* ── 內文撰寫的兩個視圖：本章提示詞／瀏覽內文；全文是獨立分頁 ── */
  var bookLoaded = false;

  /* 匯出稿件的面板與下載由 book-export.js 處理；工作台在下載前先完成所有欄位儲存，
     並只採信此分頁正在執行的串流（其他分頁的章節狀態由下載端點即時檢查）。 */
  if (window.Texere.bookExport) window.Texere.bookExport.prepare = function (form) {
    if (generating || generationPreparing) return form.dataset.generatingText;
    return flushEdits().then(function (saved) {
      if (!saved) return form.dataset.saveErrorText;
      if (generating || generationPreparing) return form.dataset.generatingText;
      return '';
    });
  };

  function renderBook(data) {
    var box = $('book-content');
    box.textContent = '';
    $('book-meta').textContent = fmt(T.bookMeta, { n: data.done_count, words: num(data.total_words) });
    if (!data.done_count) {
      box.textContent = T.bookEmpty;
      box.style.opacity = '0.55';
      return;
    }
    box.style.opacity = '';
    data.chapters.forEach(function (ch) {
      var head = document.createElement('h3');
      head.id = 'book-ch-' + ch.id;   // 左欄目錄跳章用的錨點
      head.style.cssText = 'font-weight:400;margin:var(--space-8) 0 var(--space-4);text-align:center;scroll-margin-top:16px';
      head.textContent = ch.display_no + '　' + ch.title;
      box.appendChild(head);
      if (!ch.paragraphs.length) {
        var note = document.createElement('p');
        note.style.cssText = 'text-align:center;font-size:13px;opacity:0.45';
        note.textContent = T.notGenerated;
        box.appendChild(note);
        return;
      }
      ch.paragraphs.forEach(function (text) {
        var para = document.createElement('p');
        para.className = 'reader-para';
        para.textContent = text;          // 用 textContent，內文不會被當成 HTML
        box.appendChild(para);
      });
    });
  }

  function loadBook() {
    if (bookLoaded) return;
    bookLoaded = true;
    $('book-meta').textContent = T.bookLoading;
    api('GET', cfg.urls.bookContent)
      .then(function (resp) { return resp.ok ? resp.json() : null; })
      .then(function (data) {
        if (!data) { bookLoaded = false; $('book-meta').textContent = T.errNetwork; return; }
        renderBook(data);
      })
      .catch(function () { bookLoaded = false; $('book-meta').textContent = T.errNetwork; });
  }

  /* ── 瀏覽全文的目錄：點了捲到那一章（內文由 renderBook 掛上錨點） ── */
  (function () {
    var toc = document.querySelector('[data-book-toc]');
    if (!toc) return;
    toc.addEventListener('click', function (e) {
      var item = e.target.closest('[data-book-toc-item]');
      if (!item) return;
      e.preventDefault();
      var head = $('book-ch-' + item.dataset.bookTocItem);
      closeWorkspaceNavigation();
      if (head) head.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  })();

  function showView(view, remember) {
    document.querySelectorAll('[data-view-panel]').forEach(function (el) {
      el.hidden = el.dataset.viewPanel !== view;
    });
    regrowDetails(document.querySelector('[data-view-panel="' + view + '"]'));
    var radio = document.querySelector('input[name="chapter-view"][value="' + view + '"]');
    if (radio) radio.checked = true;
    if (view === 'content' && contentGrower && editingContent) contentGrower.refresh(true);
    if (remember) {
      // 網址記住目前檢視，重新整理或分享時停在同一處；少數環境不給改網址也不影響切換。
      try {
        var url = new URL(window.location.href);
        url.searchParams.set('view', view);
        history.replaceState(null, '', url.pathname + url.search + url.hash);
      } catch (err) { /* 換不了網址不影響切換 */ }
    }
  }
  document.querySelectorAll('input[name="chapter-view"]').forEach(function (radio) {
    radio.addEventListener('change', function () { showView(radio.value, true); });
  });

  /* ── 子選單：全局設定／內文撰寫 ──
     兩塊都在 DOM 裡，切換只是顯示與隱藏——生成串流中切過去也不會斷線。 */
  (function () {
    var links = document.querySelectorAll('[data-tab-link]');
    if (!links.length) return;
    var panels = document.querySelectorAll('[data-tab-panel]');
    var grid = document.querySelector('.studio-grid');
    function revealTab(link) {
      var strip = link.parentElement;
      if (!strip) return;
      var left = link.offsetLeft - strip.offsetLeft;
      if (left < strip.scrollLeft) strip.scrollLeft = left;
      else if (left + link.offsetWidth > strip.scrollLeft + strip.clientWidth) {
        strip.scrollLeft = left + link.offsetWidth - strip.clientWidth;
      }
    }
    function show(tab) {
      panels.forEach(function (el) { el.hidden = el.dataset.tabPanel !== tab; });
      if (grid) grid.dataset.tab = tab;
      rememberWorkspace(tab);
      closeWorkspaceNavigation();
      var toggle = $('workspace-nav-toggle');
      if (toggle) toggle.hidden = tab === 'settings';
      panels.forEach(function (el) { if (!el.hidden) regrowDetails(el); });
      if (tab === 'book') loadBook();   // 切過去才抓整本
      links.forEach(function (a) {
        var on = a.dataset.tabLink === tab;
        a.classList.toggle('is-current', on);
        if (on) { a.setAttribute('aria-current', 'page'); revealTab(a); }
        else a.removeAttribute('aria-current');
      });
    }
    links.forEach(function (a) {
      a.addEventListener('click', function (e) {
        e.preventDefault();
        show(a.dataset.tabLink);
        // 網址跟著換，重新整理或分享出去都會停在同一個分頁（少數環境不給改，換不了也不影響切換）
        try { history.replaceState(null, '', a.getAttribute('href')); } catch (err) { /* 換不了網址不影響切換，忽略 */ }
      });
    });
    links.forEach(function (a) { if (a.classList.contains('is-current')) revealTab(a); });
    // 直接以 ?tab=book 進來時沒有經過 show()，這裡補抓一次
    if (grid) rememberWorkspace(grid.dataset.tab || 'write');
    if (grid && grid.dataset.tab === 'book') loadBook();
  })();

  if (cfg.returnedTask && taskReturnController) {
    var returned = taskReturnController.restore();
    if (returned) {
      var tabLink = document.querySelector('[data-tab-link="' + returned.tab + '"]');
      if (tabLink) tabLink.click();
      regenPrompt.value = returned.regen.prompt;
      var modeRadio = regenDialog.querySelector('input[name="regen-mode"][value="' + returned.regen.mode + '"]');
      if (modeRadio) modeRadio.checked = true;
      if (returned.operation === 'composer' && aiTargets[returned.composerKey]) {
        var target = aiTargets[returned.composerKey];
        aiComposer.open({ key: target.key, scope: target.scope, resourceId: target.resourceId,
          snapshotKey: ideaSnapshot(), context: target.context(), target: target });
      } else if (returned.operation === 'generation' && cfg.chapterStatus === 'done') {
        refreshRegenDialog(); regenController.open($('generate-btn'));
      }
    }
  }
  renderPublicationState();
  refreshDblclickHint();
  (function () {
    var raw = readSession(noticeKey);
    if (!raw) return;
    writeSession(noticeKey, null);
    try { showGenerationNotice(JSON.parse(raw)); } catch (_) { /* 損壞的暫存直接略過 */ }
  })();
  if (cfg.chapterStatus === 'generating' && cfg.urls.publication) {
    // 重新整理時仍在生成（例如停止後伺服器尚未結束）：鎖定編輯並等伺服器結束。
    setGeneratingUI(true, cfg.chapterModel || '');
    $('gen-status-text').textContent = T.genObserving || T.statusGenerating;
    watchOutcome({ observe: true, modelName: cfg.chapterModel || '' });
  }
  if (readSession(editingKey) === '1' && cfg.chapterStatus !== 'generating' && !generating) {
    showView('content');
    setContentEditing(true, { focus: false });
  }
  (function () {
    var current = document.querySelector('[data-chapter-item="' + cfg.chapterId + '"]');
    var list = document.querySelector('[data-chapter-list]');
    if (current && list && typeof current.scrollIntoView === 'function' && list.scrollHeight > list.clientHeight) {
      current.scrollIntoView({ block: 'nearest' });
    }
  })();
  refreshCostUI();
})();
