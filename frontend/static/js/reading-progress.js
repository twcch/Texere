/* 匿名保留同瀏覽器續讀；會員同步章節 ID 與位置。正文、網址不存入 storage。 */
(function () {
  'use strict';

  var root = document.querySelector('[data-reading-progress]');
  if (!root) return;
  var panel = root.querySelector('[data-reading-resume]');
  var prose = root.querySelector('#reader-prose');
  if (!panel || !prose) return;
  var resume = panel.querySelector('[data-reading-resume-link]');
  var clear = panel.querySelector('[data-reading-resume-clear]');
  var target = panel.querySelector('[data-reading-resume-target]');
  var status = panel.querySelector('[data-reading-resume-status]');
  var syncStatus = panel.querySelector('[data-reading-sync-status]');
  var user = root.dataset.readingUser, book = root.dataset.readingBook;
  var current = root.dataset.readingCurrent;
  function validId(value) {
    return typeof value === 'string' && /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value));
  }
  if (!(user === 'anonymous' || validId(user)) || !validId(book) || !validId(current)) return;
  var links = new Map();
  root.querySelectorAll('[data-reading-chapter]').forEach(function (link) {
    if (validId(link.dataset.readingChapter)) links.set(link.dataset.readingChapter, link);
  });
  if (!links.has(current)) return;
  var key = 'texere.readingProgress.v1.' + user + '.' + book;
  var intentKey = key + '.resume';
  var saved = null, pending = null, timer = null, armed = false, leaving = false;
  var available = true;
  var syncURL = root.dataset.readingSyncUrl;
  var csrf = root.querySelector('[name="csrfmiddlewaretoken"]');
  var http = window.Texere && window.Texere.http;
  var syncEnabled = user !== 'anonymous' && !!syncURL && !!csrf && !!http;
  var client = syncEnabled ? http.createClient({ csrf: function () { return csrf.value; } }) : null;
  var revision = 0, syncPending = null, syncInFlight = false, remoteHref = null, syncRevoked = false;
  var metadataKey = key + '.sync';
  var resumeRequested = root.dataset.readingResumeRequested === 'true';

  function syncMessage(state) {
    if (!syncStatus) return;
    syncStatus.dataset.state = state;
    syncStatus.textContent = panel.dataset['sync' + state.charAt(0).toUpperCase() + state.slice(1) + 'Text'] || '';
  }
  function syncMetadata() {
    if (!available) return null;
    try {
      var value = localStorage.getItem(metadataKey);
      if (!value || value.length > 100) return null;
      var data = JSON.parse(value);
      return data && !Array.isArray(data) && typeof data.dirty === 'boolean'
        && typeof data.cleared === 'boolean' ? data : null;
    } catch (err) { return null; }
  }
  function markDirty(dirty, cleared) {
    if (!syncEnabled || !available) return;
    try { localStorage.setItem(metadataKey, JSON.stringify({ dirty: dirty, cleared: !!cleared })); } catch (err) { /* 同步仍可運作。 */ }
  }
  function validURL(value) {
    return typeof value === 'string' && /^\/(?!\/)/.test(value) && !/[\\\s]/.test(value);
  }
  function revokeSync() {
    // 權限已變更時停止保存與提供舊章節連結；目前頁面的閱讀仍可繼續。
    cancelPending();
    armed = false;
    syncPending = null;
    syncRevoked = true;
    saved = null;
    remoteHref = null;
    render();
  }
  function drainSync() {
    if (!syncEnabled || syncInFlight || !syncPending) return;
    var job = syncPending;
    syncPending = null;
    syncInFlight = true;
    syncMessage('saving');
    client(job.method, syncURL, job.data, { credentials: 'same-origin', keepalive: true })
      .then(http.readJSON).then(function (result) {
        if (!result.ok) {
          if (job.revision === revision && [401, 403, 404].includes(result.status)) revokeSync();
          throw new Error('sync failed');
        }
        if (job.revision !== revision) return;
        if (job.method === 'PUT') {
          markDirty(false);
          var remote = result.data.progress;
          if (remote && saved && remote.chapterId === saved.chapterId && validURL(remote.url)) remoteHref = remote.url;
          render();
        } else if (available) {
          try { localStorage.removeItem(metadataKey); } catch (err) { /* 不影響會員端已清除的結果。 */ }
          render();
        }
        syncMessage(job.method === 'DELETE' ? 'cleared' : 'saved');
      }).catch(function () {
        if (job.revision === revision) syncMessage('failed');
      }).finally(function () { syncInFlight = false; drainSync(); });
  }
  function queueSync(method, data) {
    if (!syncEnabled) return;
    syncPending = { method: method, data: data, revision: revision };
    drainSync();
  }
  function loadServer() {
    if (!syncEnabled) return;
    var start = revision;
    syncMessage('loading');
    client('GET', syncURL, undefined, { credentials: 'same-origin' }).then(http.readJSON).then(function (result) {
      if (start !== revision) return;
      if (!result.ok) {
        if ([401, 403, 404].includes(result.status)) revokeSync();
        throw new Error('sync unavailable');
      }
      if (armed || pending || leaving) { syncMessage(saved ? 'local' : 'saved'); return; }
      syncRevoked = false;
      var data = result.data, ids = data.chapterIds;
      if (!Array.isArray(ids) || !ids.every(validId)) throw new Error('invalid sync response');
      var readable = new Set(ids);
      links.forEach(function (link, id) { if (!readable.has(id)) links.delete(id); });
      var remote = data.progress && parse(JSON.stringify({ chapterId: data.progress.chapterId, ratio: data.progress.ratio }));
      var local = saved && links.has(saved.chapterId) ? saved : null;
      var metadata = syncMetadata();
      if (metadata && metadata.dirty && metadata.cleared && remote) {
        saved = null;
        remoteHref = null;
        syncMessage('local');
      } else if (local && metadata && metadata.dirty) {
        saved = local;
        syncMessage('local');
      } else if (remote) {
        saved = remote;
        remoteHref = validURL(data.progress.url) ? data.progress.url : null;
        if (available) {
          try { localStorage.setItem(key, JSON.stringify(saved)); markDirty(false); } catch (err) { unavailable(); }
        }
        syncMessage('saved');
      } else {
        // 既有尚未啟用同步的本機紀錄保留；已同步的紀錄以會員端的清除為準。
        saved = local && !metadata ? local : null;
        remoteHref = null;
        if (!saved && available) {
          try { localStorage.removeItem(key); localStorage.removeItem(metadataKey); } catch (err) { unavailable(); }
        }
        syncMessage(saved ? 'local' : 'saved');
      }
      render();
      if (resumeRequested && saved && saved.chapterId === current) window.requestAnimationFrame(restore);
    }).catch(function () { if (start === revision) syncMessage('failed'); });
  }

  function message(text) {
    status.textContent = text;
    status.hidden = !text;
  }
  function unavailable() {
    available = false;
    message(panel.dataset.unavailableText);
  }
  function parse(value) {
    if (!value || value.length > 160) return null;
    try {
      var data = JSON.parse(value);
      if (!data || Array.isArray(data) || Object.keys(data).length !== 2
          || !validId(data.chapterId) || !links.has(data.chapterId)
          || typeof data.ratio !== 'number' || !Number.isFinite(data.ratio)
          || data.ratio < 0 || data.ratio > 1) return null;
      return { chapterId: data.chapterId, ratio: data.ratio };
    } catch (err) { return null; }
  }
  function render() {
    var link = saved && links.get(saved.chapterId);
    resume.hidden = !link;
    var metadata = syncEnabled && syncMetadata();
    clear.hidden = !saved && !(metadata && metadata.cleared);
    if (link) {
      var href = remoteHref || link.getAttribute('href');
      var returnURL = root.dataset.readingReturnUrl;
      if (validURL(remoteHref) && returnURL) {
        // 遠端章次可能已重排；只在顯示連結時帶回目前頁面的安全來源，網址仍不保存。
        var fragmentAt = href.indexOf('#');
        var fragment = fragmentAt === -1 ? '' : href.slice(fragmentAt);
        var path = fragmentAt === -1 ? href : href.slice(0, fragmentAt);
        href = path + (path.indexOf('?') === -1 ? '?' : '&') + 'return_to=' + encodeURIComponent(returnURL) + fragment;
      }
      resume.setAttribute('href', href);
      var title = link.querySelector('.toc-title');
      target.textContent = title ? title.textContent : '';
    } else {
      resume.removeAttribute('href');
      target.textContent = '';
    }
  }
  function load() {
    remoteHref = null;
    try {
      saved = syncRevoked ? null : parse(localStorage.getItem(key));
    } catch (err) { unavailable(); }
    render();
  }
  function cancelPending() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    pending = null;
  }
  function flush() {
    if (!pending || leaving || syncRevoked) return;
    var position = pending;
    pending = null;
    saved = position;
    remoteHref = null;
    revision += 1;
    if (available) {
      try { localStorage.setItem(key, JSON.stringify(position)); markDirty(true); message(''); }
      catch (err) { unavailable(); }
    }
    render();
    queueSync('PUT', position);
  }
  function restore() {
    if (!saved || saved.chapterId !== current) return;
    // 續讀是明確操作；程式捲動本身不算新的閱讀，不覆蓋原進度。
    cancelPending();
    armed = false;
    var rect = prose.getBoundingClientRect();
    window.scrollTo({ top: Math.max(0, window.scrollY + rect.top + saved.ratio * rect.height - window.innerHeight / 4), behavior: 'instant' });
    prose.setAttribute('tabindex', '-1');
    prose.focus({ preventScroll: true });
  }

  panel.hidden = false;
  load();
  loadServer();
  if (user !== 'anonymous' && syncURL && !syncEnabled) syncMessage('failed');
  // 只接受此分頁剛按下續讀所留下的一次性意圖；一般分享網址不自動跳頁或捲動。
  try {
    var intent = sessionStorage.getItem(intentKey);
    sessionStorage.removeItem(intentKey);
    if (intent === current && root.dataset.readingExplicit === 'true' && saved && saved.chapterId === current) {
      window.requestAnimationFrame(restore);
    }
  } catch (err) { /* sessionStorage 停用時仍能連到指定章節。 */ }

  resume.addEventListener('click', function (event) {
    if (!saved || event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (saved.chapterId === current) {
      event.preventDefault();
      restore();
      return;
    }
    leaving = true;
    cancelPending();
    try { sessionStorage.setItem(intentKey, saved.chapterId); } catch (err) { /* 維持正常章節連結。 */ }
  });
  clear.addEventListener('click', function () {
    cancelPending();
    armed = false;
    revision += 1;
    remoteHref = null;
    saved = null;
    try {
      localStorage.removeItem(key);
      localStorage.removeItem(metadataKey);
      markDirty(true, true);
      render();
      message(panel.dataset.clearedText);
    } catch (err) { unavailable(); }
    render();
    queueSync('DELETE');
    try { sessionStorage.removeItem(intentKey); } catch (err) { /* 不影響閱讀。 */ }
  });

  function arm(event) {
    if (event.isTrusted === false) return;
    if (event.type === 'keydown') {
      if (!['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) return;
      if (event.target && event.target.closest && event.target.closest('input, textarea, select, button, a, [contenteditable]')) return;
    }
    armed = true;
  }
  window.addEventListener('wheel', arm, { passive: true });
  window.addEventListener('touchmove', arm, { passive: true });
  window.addEventListener('keydown', arm);
  function armPointer(event) {
    if (event.button > 0 || event.isPrimary === false) return;
    var node = event.target;
    if (!node || (node.closest && node.closest('input, textarea, select, button, a, [contenteditable], [role="button"]'))) return;
    // 原生捲軸的 target 是頁面根元素；正文拖曳選字造成的捲動也算閱讀。
    // 只先標記手勢，仍須真的捲動到正文才保存，按工具列不會觸發。
    if (node !== document.documentElement && node !== document.body && !prose.contains(node)) return;
    arm(event);
  }
  window.addEventListener('pointerdown', armPointer, { capture: true, passive: true });
  window.addEventListener('mousedown', armPointer, { capture: true, passive: true });
  window.addEventListener('scroll', function () {
    if (!armed || (!available && !syncEnabled) || leaving || syncRevoked) return;
    var rect = prose.getBoundingClientRect();
    if (rect.height <= 0 || rect.top > window.innerHeight * 0.75) return;
    var ratio = Math.max(0, Math.min(1, (window.innerHeight / 4 - rect.top) / rect.height));
    pending = { chapterId: current, ratio: Math.round(ratio * 10000) / 10000 };
    if (timer !== null) clearTimeout(timer);
    timer = setTimeout(flush, 250);
  }, { passive: true });
  window.addEventListener('pagehide', flush);
  window.addEventListener('pageshow', function (event) {
    if (!event.persisted) return;
    leaving = false;
    cancelPending();
    armed = false;
    load();
    loadServer();
  });
  document.addEventListener('visibilitychange', function () { if (document.hidden) flush(); });
  window.addEventListener('storage', function (event) {
    if (event.key !== key && event.key !== null) return;
    cancelPending();
    armed = false;
    load();
  });
})();
