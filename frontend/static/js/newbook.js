/* 新作品：保留原生 POST，僅在同一帳號、同一草稿成功建立後清除分頁暫存。 */
(function () {
  'use strict';

  var PREFIX = 'texere:newbook:v1:';

  function readDraft(key) {
    var raw = window.sessionStorage.getItem(key);
    if (!raw) return null;
    try {
      var draft = JSON.parse(raw);
      return draft && draft.version === 1 && typeof draft.token === 'string' && draft.token.length <= 100
        && typeof draft.title === 'string' && typeof draft.blurb === 'string' && typeof draft.genre === 'string'
        ? draft : null;
    } catch (err) { return null; }
  }

  var created = document.querySelector('[data-newbook-created]');
  if (created) {
    var createdKey = PREFIX + created.dataset.newbookCreated;
    try {
      var completed = readDraft(createdKey);
      if (completed && completed.token === created.dataset.draftToken) {
        window.sessionStorage.setItem(createdKey + ':completed', completed.token);
        window.sessionStorage.removeItem(createdKey);
      }
    } catch (err) { /* 暫存失效不影響已建立的作品或工作台。 */ }
  }

  var form = document.querySelector('[data-newbook-form]');
  if (!form) return;
  var key = PREFIX + form.dataset.accountId;
  var title = form.querySelector('[name="title"]');
  var blurb = form.querySelector('[name="blurb"]');
  var genres = Array.from(form.querySelectorAll('[name="genre"]'));
  var token = form.querySelector('[name="newbook_draft_token"]');
  var notice = form.querySelector('[data-newbook-draft-notice]');
  var status = form.querySelector('[data-newbook-draft-status]');
  var submit = form.querySelector('[type="submit"]');
  var submitText = submit.textContent;
  var previewTitle = document.querySelector('[data-newbook-preview-title]');
  var previewGenre = document.querySelector('[data-newbook-preview-genre]');
  var previewBlurb = document.querySelector('[data-newbook-preview-blurb]');
  var count = form.querySelector('[data-newbook-blurb-count]');
  var pendingDraft = null;
  var submitting = false;
  var saved = false;
  var leaveGuardAttached = false;

  function newToken() {
    return window.crypto && window.crypto.randomUUID
      ? window.crypto.randomUUID() : Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
  }

  if (!token.value) token.value = newToken();

  function selectedGenre() {
    return genres.find(function (genre) { return genre.checked; });
  }

  function showStatus(text) {
    if (status.textContent !== text) status.textContent = text;
    status.hidden = !text;
  }

  function hasContent() {
    return Boolean(title.value || blurb.value);
  }

  function guardUnsavedNavigation(event) {
    if (submitting || saved || !hasContent()) return;
    event.preventDefault();
    event.returnValue = '';
  }

  function updateLeaveGuard() {
    var needed = !submitting && !saved && hasContent();
    if (needed && !leaveGuardAttached) window.addEventListener('beforeunload', guardUnsavedNavigation);
    if (!needed && leaveGuardAttached) window.removeEventListener('beforeunload', guardUnsavedNavigation);
    leaveGuardAttached = needed;
  }

  function updatePreview() {
    if (previewTitle) previewTitle.textContent = title.value.trim() || previewTitle.dataset.emptyText;
    var genre = selectedGenre();
    if (previewGenre) {
      previewGenre.textContent = genre ? genre.parentElement.textContent.trim() : '';
      previewGenre.hidden = !genre;
    }
    if (previewBlurb) {
      previewBlurb.textContent = blurb.value;
      previewBlurb.hidden = !blurb.value.trim();
    }
    // 與原生 maxlength 使用同一長度，計數到上限時表單也正好停止輸入。
    count.textContent = count.dataset.countTemplate.replace('{n}', blurb.value.length)
      + ' / ' + blurb.maxLength;
  }

  function save() {
    var genre = selectedGenre();
    try {
      if (hasContent()) {
        window.sessionStorage.setItem(key, JSON.stringify({
          version: 1, token: token.value, title: title.value, blurb: blurb.value, genre: genre ? genre.value : '',
        }));
        saved = true;
        showStatus(form.dataset.savedText);
      } else {
        window.sessionStorage.removeItem(key);
        saved = false;
        showStatus('');
      }
    } catch (err) {
      saved = false;
      showStatus(form.dataset.unavailableText);
    }
    updateLeaveGuard();
  }

  try { pendingDraft = readDraft(key); }
  catch (err) { showStatus(form.dataset.unavailableText); }
  if (form.dataset.serverReturned === 'true' || hasContent()) {
    // 驗證失敗回傳的值和瀏覽器已填入的文字優先於舊草稿。
    pendingDraft = null;
    save();
  } else if (pendingDraft && (pendingDraft.title || pendingDraft.blurb)) {
    notice.hidden = false;
  }
  updatePreview();

  form.querySelector('[data-newbook-restore]').addEventListener('click', function () {
    if (!pendingDraft) return;
    title.value = pendingDraft.title.slice(0, title.maxLength);
    blurb.value = pendingDraft.blurb.slice(0, blurb.maxLength);
    var available = genres.find(function (genre) { return genre.value === pendingDraft.genre; });
    if (available) genres.forEach(function (genre) { genre.checked = genre === available; });
    token.value = pendingDraft.token || newToken();
    pendingDraft = null;
    notice.hidden = true;
    updatePreview();
    save();
    if (saved) showStatus(form.dataset.restoredText);
    title.focus();
  });

  form.querySelector('[data-newbook-discard]').addEventListener('click', function () {
    try {
      window.sessionStorage.removeItem(key);
      pendingDraft = null;
      notice.hidden = true;
      showStatus('');
      title.focus();
    } catch (err) { showStatus(form.dataset.unavailableText); }
  });

  function edited(event) {
    if (pendingDraft && genres.indexOf(event.target) !== -1) {
      // 尚未決定是否接續時，試選分類不能刪掉仍在等待恢復的原文。
      updatePreview();
      return;
    }
    title.setCustomValidity('');
    pendingDraft = null;
    notice.hidden = true;
    updatePreview();
    save();
  }
  form.addEventListener('input', edited);
  form.addEventListener('change', edited);
  form.addEventListener('submit', function (event) {
    if (submitting) { event.preventDefault(); return; }
    if (!title.value.trim()) {
      event.preventDefault();
      title.setCustomValidity(form.dataset.titleRequiredText);
      title.reportValidity();
      return;
    }
    save();
    submitting = true;
    updateLeaveGuard();
    submit.disabled = true;
    submit.textContent = form.dataset.creatingText;
    // 清除草稿由伺服器成功導向的工作台負責，驗證和網路失敗均保留。
  });

  window.addEventListener('pageshow', function (event) {
    if (!event.persisted) return;
    submitting = false;
    submit.disabled = false;
    submit.textContent = submitText;
    try {
      if (window.sessionStorage.getItem(key + ':completed') === token.value) {
        form.reset();
        // reset() 會還原伺服器驗證失敗時的初始值，成功後必須明確清空原文。
        title.value = '';
        blurb.value = '';
        title.setCustomValidity('');
        pendingDraft = null;
        notice.hidden = true;
        token.value = newToken();
        window.sessionStorage.removeItem(key + ':completed');
        saved = false;
        showStatus('');
      }
    } catch (err) { showStatus(form.dataset.unavailableText); }
    updateLeaveGuard();
    updatePreview();
  });
})();
