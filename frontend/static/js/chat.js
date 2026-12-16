/* 綴章 — 右下角的 AI 對話視窗。

   記憶的邊界在後端：一則對話只帶自己的往來給模型，開新對話就是全新的記憶。
   這支檔案負責把那件事在畫面上講清楚，並處理 SSE 串流、模型與作品選擇、扣點顯示。

   作品選單選了哪本，只是把 book_id 一起送出去；設定內容由伺服器在送出當下重組，
   前端從頭到尾不碰作品的設定。 */
(function () {
  'use strict';

  var panel = document.querySelector('[data-chat-panel]');
  var launcher = document.querySelector('[data-chat-launcher]');
  if (!panel || !launcher) return;

  var textsNode = document.getElementById('chat-texts');
  var T = textsNode ? JSON.parse(textsNode.textContent) : {};

  var log = panel.querySelector('[data-chat-log]');
  var greeting = panel.querySelector('[data-chat-greeting]');
  var form = panel.querySelector('[data-chat-form]');
  var input = panel.querySelector('[data-chat-input]');
  var sendBtn = panel.querySelector('[data-chat-send]');
  var modelSelect = panel.querySelector('[data-chat-model]');
  var bookSelect = panel.querySelector('[data-chat-book]');
  var bookNote = panel.querySelector('[data-chat-book-note]');
  var rateLabel = panel.querySelector('[data-chat-rate]');
  var subtitle = panel.querySelector('[data-chat-subtitle]');
  var titleLabel = panel.querySelector('[data-chat-title]');
  var note = panel.querySelector('[data-chat-note]');
  var drawer = panel.querySelector('[data-chat-drawer]');
  var drawerList = panel.querySelector('[data-chat-drawer-list]');
  var csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
  var statusLabel = panel.querySelector('[data-chat-status]');
  var retryBtn = panel.querySelector('[data-chat-retry]');
  var jumpBtn = panel.querySelector('[data-chat-jump]');
  var keyboardHint = panel.querySelector('[data-chat-keyboard-hint]');
  var historyBtn = panel.querySelector('[data-chat-history]');
  var newBtn = panel.querySelector('[data-chat-new]');
  var closeBtn = panel.querySelector('[data-chat-close]');
  var returnFocus = null;

  var state = {
    loaded: false,
    conversationId: null,
    models: [],
    books: [],
    conversations: [],
    estimateChars: 0,
    streaming: false,
    controller: null,
    loading: false,
    preparing: false,
    following: true,
    bootstrapPromise: null,
  };

  function fmt(template, vars) {
    return String(template || '').replace(/\{(\w+)\}/g, function (whole, key) {
      return vars[key] !== undefined ? vars[key] : whole;
    });
  }
  function num(n) { return Number(n || 0).toLocaleString(); }

  var api = window.Texere.http.createClient({
    csrf: function () { return csrfInput ? csrfInput.value : ''; },
  });
  var readJSON = window.Texere.http.readJSON;
  var errorOf = window.Texere.http.errorOf;

  /* 餘額顯示全站共用同一組節點（導覽列的點數籌碼） */
  function setBalance(balance) {
    if (balance === undefined || balance === null) return;
    document.querySelectorAll('[data-credit-balance]').forEach(function (el) {
      el.textContent = num(balance);
    });
  }

  function showNote(message, retry) {
    if (retryBtn) retryBtn.hidden = !retry;
    if (!message) { note.hidden = true; note.textContent = ''; return; }
    note.textContent = message;
    note.hidden = false;
  }

  function anotherDialogIsOpen() {
    return !!document.querySelector('.dialog-backdrop:not([hidden])');
  }

  function isMobile() {
    return window.matchMedia && window.matchMedia('(max-width: 560px)').matches;
  }

  function focusInput() {
    if (!panel.hidden && !anotherDialogIsOpen()) input.focus({ preventScroll: true });
  }

  function updateControls() {
    var busy = state.loading || state.preparing || state.streaming;
    sendBtn.disabled = state.loading || state.preparing;
    modelSelect.disabled = busy;
    bookSelect.disabled = busy || !state.books.length;
    historyBtn.disabled = busy;
    newBtn.disabled = busy;
    input.disabled = state.loading || state.preparing;
    if (statusLabel) {
      statusLabel.textContent = state.loading ? T.loading : state.preparing ? T.preparing : '';
      statusLabel.hidden = !state.loading && !state.preparing;
    }
  }

  /* ── 訊息串 ───────────────────────────────────────────────────── */

  function scrollToEnd(force) {
    if (force || state.following) {
      log.scrollTop = log.scrollHeight;
      if (jumpBtn) jumpBtn.hidden = true;
    } else if (jumpBtn) jumpBtn.hidden = false;
  }

  function addTurn(role, text, meta) {
    if (greeting) greeting.hidden = true;
    var turn = document.createElement('div');
    turn.className = 'chat-turn';
    turn.dataset.role = role;
    var bubble = document.createElement('div');
    bubble.className = 'chat-bubble';
    bubble.textContent = text;          // 一律當純文字，模型輸出不進 HTML
    turn.appendChild(bubble);
    var line = document.createElement('div');
    line.className = 'chat-meta';
    line.textContent = meta || '';
    turn.appendChild(line);
    log.appendChild(turn);
    scrollToEnd();
    return { turn: turn, bubble: bubble, meta: line };
  }

  function renderMessages(messages) {
    state.following = true;
    log.querySelectorAll('.chat-turn').forEach(function (el) { el.remove(); });
    if (greeting) greeting.hidden = !!(messages && messages.length);
    (messages || []).forEach(function (message) {
      addTurn(message.role, message.content, metaFor(message));
    });
    scrollToEnd();
  }

  function metaFor(message) {
    if (message.role !== 'assistant') return '';
    var parts = [];
    if (message.model) parts.push(message.model);
    if (message.cost) parts.push(fmt(T.cost, { n: num(message.cost) }));
    return parts.join(' · ');
  }

  /* ── 模型 ─────────────────────────────────────────────────────── */

  function currentModel() {
    var id = Number(modelSelect.value);
    return state.models.find(function (m) { return m.id === id; }) || null;
  }

  function refreshRate() {
    var model = currentModel();
    if (!model) { rateLabel.textContent = ''; subtitle.textContent = ''; return; }
    rateLabel.textContent = fmt(T.rate, { n: num(model.rate) });
    // 與後端 estimate_cost 一致：無條件進位，至少 1
    var estimate = Math.max(1, Math.ceil(state.estimateChars * model.rate / 1000));
    subtitle.textContent = fmt(T.estimate, { n: num(estimate) });
  }

  function fillModels(selectedId) {
    modelSelect.textContent = '';
    state.models.forEach(function (model) {
      var option = document.createElement('option');
      option.value = model.id;
      option.textContent = model.description ? model.name + ' — ' + model.description : model.name;
      modelSelect.appendChild(option);
    });
    if (selectedId && state.models.some(function (m) { return m.id === selectedId; })) {
      modelSelect.value = String(selectedId);
    }
    refreshRate();
  }

  /* ── 帶進來討論的作品 ─────────────────────────────────────────── */

  function currentBookId() { return Number(bookSelect.value) || 0; }

  /* 站在自己作品的頁面上打開視窗時的預設選擇（沒有舊對話可接續時才用得到）。 */
  function pageBookId() { return Number(panel.dataset.chatBookHint) || 0; }

  function refreshBookNote() {
    var id = currentBookId();
    var book = state.books.find(function (b) { return b.id === id; });
    bookNote.textContent = book ? fmt(T.bookAttached, { title: book.title }) : T.bookDetached;
    bookNote.dataset.attached = book ? 'true' : 'false';
  }

  /* 伺服器說那本書不在了（在別的分頁刪掉、或換了帳號）：把它從選單拿掉並退回
     「不帶作品」，否則使用者會對著一個點不到的選項一直重送。 */
  function forgetBook(id) {
    state.books = state.books.filter(function (b) { return b.id !== id; });
    fillBooks(0);
  }

  /* 選單一律重建：書櫃裡多了或少了作品，打開視窗就會反映出來。
     selectedId 指的書已經不在（剛在別的分頁刪掉）時退回「不帶作品」。 */
  function fillBooks(selectedId) {
    bookSelect.textContent = '';
    var blank = document.createElement('option');
    blank.value = '0';
    blank.textContent = state.books.length ? T.bookNone : T.bookEmpty;
    bookSelect.appendChild(blank);
    state.books.forEach(function (book) {
      var option = document.createElement('option');
      option.value = book.id;
      option.textContent = book.title;
      bookSelect.appendChild(option);
    });
    bookSelect.disabled = !state.books.length;
    if (selectedId && state.books.some(function (b) { return b.id === selectedId; })) {
      bookSelect.value = String(selectedId);
    }
    refreshBookNote();
  }

  /* ── 歷史對話 ─────────────────────────────────────────────────── */

  function renderDrawer() {
    drawerList.textContent = '';
    if (!state.conversations.length) {
      var empty = document.createElement('li');
      empty.className = 'chat-drawer-empty';
      empty.textContent = T.noHistory;
      drawerList.appendChild(empty);
      return;
    }
    state.conversations.forEach(function (conversation) {
      var item = document.createElement('li');
      item.className = 'chat-drawer-item';
      if (conversation.id === state.conversationId) item.dataset.current = 'true';

      var pick = document.createElement('button');
      pick.type = 'button';
      pick.className = 'chat-drawer-pick';
      var name = document.createElement('span');
      name.textContent = conversation.title;
      pick.appendChild(name);
      // 同時聊好幾本書時，光看標題分不出哪則在聊哪本
      var book = document.createElement('span');
      book.className = 'chat-drawer-book';
      book.textContent = conversation.book_title ? '《' + conversation.book_title + '》' : '';
      pick.appendChild(book);
      pick.addEventListener('click', function () {
        if (state.loading || state.preparing || state.streaming) return;
        openConversation(conversation.id).then(function (ok) { if (ok) focusInput(); });
      });
      item.appendChild(pick);

      var drop = document.createElement('button');
      drop.type = 'button';
      drop.className = 'chat-drawer-drop';
      drop.title = T.deleteChat;
      drop.setAttribute('aria-label', T.deleteChat + '：' + conversation.title);
      drop.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none"'
        + ' stroke="currentColor" stroke-width="2" stroke-linecap="round"'
        + ' stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"></path>'
        + '<path d="M8 6V4h8v2"></path><path d="M19 6l-1 14H6L5 6"></path></svg>';
      drop.addEventListener('click', function () { removeConversation(conversation.id); });
      item.appendChild(drop);

      drawerList.appendChild(item);
    });
  }

  function setDrawer(open) {
    drawer.hidden = !open;
    [log, form, note, statusLabel, retryBtn, jumpBtn].forEach(function (element) {
      if (element) element.inert = open;
    });
    historyBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      renderDrawer();
      panel.querySelector('[data-chat-drawer-back]').focus();
    }
  }

  function upsertConversation(conversation) {
    state.conversations = state.conversations.filter(function (c) { return c.id !== conversation.id; });
    state.conversations.unshift(conversation);
  }

  function setCurrent(conversation) {
    state.conversationId = conversation.id;
    titleLabel.textContent = typeof conversation.title === 'string' ? conversation.title : T.title;
    upsertConversation(conversation);
    fillModels(conversation.model_id);
    // 這則對話帶的書不在清單裡（在別的分頁剛建立的）就補進去。少了它，選單會顯示成
    // 「不帶作品」，下一次送出就把作者正在討論的那本書默默拿掉了。
    if (conversation.book_id
        && !state.books.some(function (b) { return b.id === conversation.book_id; })) {
      state.books.unshift({ id: conversation.book_id, title: conversation.book_title });
    }
    fillBooks(conversation.book_id);
  }

  /* ── 讀取與切換 ───────────────────────────────────────────────── */

  function bootstrap() {
    if (state.loaded) return Promise.resolve(true);
    if (state.bootstrapPromise) return state.bootstrapPromise;
    state.loading = true;
    showNote('');
    updateControls();
    state.bootstrapPromise = api('GET', '/api/chat/').then(readJSON).then(function (result) {
      if (!result.ok) { showNote(errorOf(result, T.errNetwork), true); return false; }
      state.loaded = true;
      state.models = result.data.models || [];
      state.books = result.data.books || [];
      state.conversations = result.data.conversations || [];
      state.estimateChars = result.data.estimate_chars || 0;
      setBalance(result.data.balance);
      if (result.data.max_chars) input.setAttribute('maxlength', result.data.max_chars);
      fillModels(null);
      fillBooks(pageBookId());
      // 接續最近一次的對話；一則都沒有就等使用者開口時再開（不先產生空殼）
      var latest = state.conversations[0];
      if (latest) return openConversation(latest.id);
      titleLabel.textContent = T.title;
      renderMessages([]);
      return true;
    }).catch(function () { showNote(T.errNetwork, true); return false; }).then(function (ok) {
      state.loading = false;
      state.bootstrapPromise = null;
      if (!ok) state.loaded = false;
      updateControls();
      return ok;
    });
    return state.bootstrapPromise;
  }

  function openConversation(id) {
    state.loading = true;
    updateControls();
    return api('GET', '/api/chat/conversations/' + id + '/').then(readJSON).then(function (result) {
      if (!result.ok) {
        // 已經被刪掉（或不屬於這個帳號）：從清單移除，別留一個點不開的項目
        if (result.status === 404) {
          state.conversations = state.conversations.filter(function (c) { return c.id !== id; });
          if (state.conversationId === id) startFresh();
          renderDrawer();
        }
        setDrawer(false);
        showNote(errorOf(result, T.errNetwork), true);
        return false;
      }
      showNote('');
      setBalance(result.data.balance);
      setCurrent(result.data.conversation);
      renderMessages(result.data.messages);
      setDrawer(false);
      return true;
    }).catch(function () {
      setDrawer(false);
      showNote(T.errNetwork, true);
      return false;
    }).then(function (ok) {
      state.loading = false;
      updateControls();
      if (!ok && retryBtn && !panel.hidden && !anotherDialogIsOpen()) retryBtn.focus();
      return ok;
    });
  }

  /* 畫面回到「還沒有對話」的狀態。真正的新對話等第一句話送出時才建立， */
  /* 連按新對話不會在後端長出一串空殼。 */
  function startFresh() {
    state.conversationId = null;
    titleLabel.textContent = T.title;
    renderMessages([]);
    showNote('');
    setDrawer(false);
    // 作品選單刻意不重設：在工作台按「開新對話」通常是想換個話題聊同一本書
    focusInput();
  }

  function createConversation() {
    var model = currentModel();
    return api('POST', '/api/chat/conversations/', {
      model_id: model ? model.id : null,
      book_id: currentBookId(),
    }).then(readJSON).then(function (result) {
      if (!result.ok) {
        if (result.data && result.data.error && result.data.error.code === 'book_not_found') {
          forgetBook(currentBookId());
        }
        showNote(errorOf(result, T.errNetwork));
        return null;
      }
      setCurrent(result.data.conversation);
      return result.data.conversation.id;
    }).catch(function () { showNote(T.errNetwork); return null; });
  }

  function removeConversation(id) {
    if (state.loading || state.preparing || state.streaming) return;
    if (!window.confirm(T.deleteConfirm)) return;
    api('DELETE', '/api/chat/conversations/' + id + '/').then(readJSON).then(function (result) {
      if (!result.ok) { showNote(errorOf(result, T.errNetwork)); return; }
      state.conversations = state.conversations.filter(function (c) { return c.id !== id; });
      if (state.conversationId === id) startFresh();
      renderDrawer();
      if (!drawer.hidden) panel.querySelector('[data-chat-drawer-back]').focus();
    }).catch(function () { showNote(T.errNetwork); });
  }

  /* ── 送出與串流 ───────────────────────────────────────────────── */

  function setStreaming(on) {
    state.streaming = on;
    sendBtn.dataset.streaming = on ? 'true' : 'false';
    sendBtn.title = on ? T.stop : T.send;
    sendBtn.setAttribute('aria-label', on ? T.stop : T.send);
    log.setAttribute('aria-busy', on ? 'true' : 'false');
    if (keyboardHint) keyboardHint.textContent = on ? keyboardHint.dataset.streaming : keyboardHint.dataset.ready;
    // 回覆完成前保留同一則對話、模型與作品，避免畫面與本次預扣的設定分歧。
    updateControls();
  }

  function autoGrow() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 128) + 'px';
  }

  function send(text) {
    var model = currentModel();
    var pending = addTurn('assistant', T.thinking, '');
    pending.turn.dataset.pending = 'true';
    var received = '';
    var finished = false;
    var controller = new AbortController();
    state.controller = controller;
    setStreaming(true);

    function writeDelta(delta) {
      if (!received) { pending.turn.dataset.pending = 'false'; pending.bubble.textContent = ''; }
      received += delta;
      pending.bubble.textContent = received;
      scrollToEnd();
    }

    function fail(message, restore) {
      finished = true;
      if (!received) pending.turn.remove();
      showNote(message);
      if (restore && !input.value.trim()) { input.value = restore; autoGrow(); }
      if (!log.querySelector('.chat-turn') && greeting) greeting.hidden = false;
    }

    return api('POST', '/api/chat/conversations/' + state.conversationId + '/messages/', {
      text: text,
      model_id: model ? model.id : null,
      book_id: currentBookId(),
    }, { signal: controller.signal }).then(function (resp) {
      var type = (resp.headers.get('Content-Type') || '').toLowerCase();
      if (type.indexOf('application/json') !== -1) {
        return resp.json().catch(function () { return {}; }).then(function (data) {
          var err = data.error || {};
          if (err.code === 'insufficient_credits') {
            setBalance(err.balance);
            fail('', text);
            if (window.showInsufficientDialog) window.showInsufficientDialog(err.balance);
          } else {
            if (err.code === 'book_not_found') forgetBook(currentBookId());
            fail(errorOf({ data: data }, T.errNetwork), text);
          }
        });
      }
      if (!window.Texere.stream.isEventStream(resp)) {
        // 登入逾期重導、CSRF 403、維護模式 503 等都會走到這裡，必須明確收尾而非卡住
        fail(T.errNetwork, text);
        return;
      }

      function handle(event) {
        if (event.delta) {
          writeDelta(event.delta);
        } else if (Object.prototype.hasOwnProperty.call(event, 'error')) {
          finished = true;
          if (event.message) {
            // 中途斷掉但留下了片段：伺服器已經存成一則回覆，照它給的內容與扣點定案
            pending.turn.dataset.pending = 'false';
            pending.bubble.textContent = event.message.content;
            pending.meta.textContent = metaFor(event.message);
          } else {
            pending.turn.remove();
            if (!log.querySelector('.chat-turn') && greeting) greeting.hidden = false;
          }
          setBalance(event.balance);
          showNote(event.error);
          if (event.restore && !input.value.trim()) { input.value = event.restore; autoGrow(); }
        } else if (event.done) {
          finished = true;
          pending.turn.dataset.pending = 'false';
          pending.bubble.textContent = event.message.content;
          pending.meta.textContent = metaFor(event.message);
          setBalance(event.balance);
          if (typeof event.title === 'string') {
            titleLabel.textContent = event.title;
            var known = state.conversations.find(function (c) { return c.id === state.conversationId; });
            if (known) known.title = event.title;
          }
          scrollToEnd();
        }
      }

      return window.Texere.stream.consumeJSON(resp, handle).then(function () {
        if (!finished) fail(T.errNetwork, received ? '' : text);
      });
    }).catch(function (err) {
      if (err && err.name === 'AbortError') {
        // 使用者按了停止：伺服器照已送出的字數結算，重讀這則對話取回真正存下來的內容與餘額
        finished = true;
        if (state.conversationId) return openConversation(state.conversationId);
        return;
      }
      fail(T.errNetwork, received ? '' : text);
    }).then(function () {
      state.controller = null;
      setStreaming(false);
      if (!document.activeElement || document.activeElement === input || document.activeElement === sendBtn) focusInput();
    });
  }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    if (state.loading || state.preparing) return;
    if (state.streaming) {
      if (state.controller) state.controller.abort();
      return;
    }
    var text = input.value.trim();
    if (!text) return;
    state.preparing = true;
    state.following = true;
    updateControls();
    showNote('');
    input.value = '';
    autoGrow();
    addTurn('user', text, '');

    // 還沒有對話就先開一則；記憶從這一刻起算
    var ready = state.conversationId
      ? Promise.resolve(state.conversationId)
      : createConversation();
    ready.then(function (id) {
      state.preparing = false;
      updateControls();
      if (id) return send(text);
      // 開對話就失敗了：把話還給輸入框，別讓使用者打的字消失在一顆孤兒泡泡裡
      var bubbles = log.querySelectorAll('.chat-turn');
      if (bubbles.length) bubbles[bubbles.length - 1].remove();
      if (!input.value.trim()) { input.value = text; autoGrow(); }
      if (!log.querySelector('.chat-turn') && greeting) greeting.hidden = false;
    });
  });

  input.addEventListener('input', autoGrow);
  input.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229 && !state.streaming) {
      event.preventDefault();
      form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event('submit', { cancelable: true }));
    }
  });
  modelSelect.addEventListener('change', refreshRate);
  bookSelect.addEventListener('change', refreshBookNote);

  /* ── 開關 ─────────────────────────────────────────────────────── */

  function syncViewport() {
    if (!window.visualViewport) return;
    panel.style.setProperty('--chat-viewport-height', window.visualViewport.height + 'px');
    panel.style.setProperty('--chat-viewport-top', window.visualViewport.offsetTop + 'px');
  }

  function setOpen(open, restoreFocus) {
    if (open && panel.hidden) returnFocus = document.activeElement;
    panel.hidden = !open;
    launcher.setAttribute('aria-expanded', open ? 'true' : 'false');
    document.body.classList.toggle('chat-open', open);
    if (!open) {
      setDrawer(false);
      if (restoreFocus !== false && !anotherDialogIsOpen()) {
        var target = returnFocus && returnFocus.isConnected ? returnFocus : launcher;
        target.focus({ preventScroll: true });
      }
      return;
    }
    syncViewport();
    if (!anotherDialogIsOpen()) closeBtn.focus({ preventScroll: true });
    bootstrap().then(function (ok) {
      if (!ok || panel.hidden || anotherDialogIsOpen()) return;
      if (isMobile()) closeBtn.focus({ preventScroll: true });
      else focusInput();
    });
  }

  launcher.addEventListener('click', function () { setOpen(panel.hidden); });
  closeBtn.addEventListener('click', function () { setOpen(false); });
  newBtn.addEventListener('click', function () {
    if (!state.streaming && !state.preparing && !state.loading) startFresh();
  });
  historyBtn.addEventListener('click', function () {
    if (state.streaming || state.preparing || state.loading) return;
    setDrawer(drawer.hidden);
  });
  panel.querySelector('[data-chat-drawer-back]').addEventListener('click', function () {
    setDrawer(false);
    historyBtn.focus();
  });
  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing || panel.hidden || anotherDialogIsOpen()) return;
    if (panel.contains && !panel.contains(event.target) && event.target !== launcher) return;
    event.preventDefault();
    if (!drawer.hidden) { setDrawer(false); historyBtn.focus(); return; }
    setOpen(false);
  });
  document.addEventListener('focusin', function (event) {
    // 手機視窗佔滿畫面但保持非模態；Tab 離開時收起，避免焦點留在被遮住的頁面。
    if (isMobile() && !panel.hidden && event.target !== launcher
        && panel.contains && !panel.contains(event.target) && !anotherDialogIsOpen()) setOpen(false, false);
  });
  log.addEventListener('scroll', function () {
    state.following = log.scrollHeight - log.scrollTop - log.clientHeight < 64;
    if (state.following && jumpBtn) jumpBtn.hidden = true;
  }, { passive: true });
  if (jumpBtn) jumpBtn.addEventListener('click', function () {
    state.following = true;
    scrollToEnd(true);
    log.focus({ preventScroll: true });
  });
  if (retryBtn) retryBtn.addEventListener('click', function () {
    state.loaded = false;
    bootstrap();
  });
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', syncViewport);
    window.visualViewport.addEventListener('scroll', syncViewport);
  }

  // 伺服器端先給 hidden：沒有 JS 就不該出現一顆按不動的按鈕
  launcher.hidden = false;
  setStreaming(false);
})();
