/* AI 補完提示：依會員、作品與項目保留此分頁草稿，成功套用後才清除。 */
(function (root, factory) {
  'use strict';
  var composer = factory();
  if (typeof module === 'object' && module.exports) module.exports = composer;
  else (root.Texere = root.Texere || {}).promptComposer = composer;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var defaults = {
    count: '{count} / {limit} 字',
    draftSaved: '草稿已保留在此分頁',
    draftRestored: '已接續此分頁的草稿',
    draftMemory: '目前只能暫存在此頁，重新整理前請先複製備份',
    draftEmpty: '可留白直接補完；輸入後會自動保留此分頁草稿',
    tooLong: '提示超過 {limit} 字。內容已保留，請整理後再送出。',
    busy: '正在補完，請稍候。提示草稿會保留到成功套用。',
    focusExpand: '專注編輯',
    focusRestore: '還原編輯視窗',
    submitting: '補完中…',
    idle: '開始補完',
    networkError: '補完未完成，提示已保留。請稍後再試。',
  };

  function create(options) {
    var dialog = options.dialog;
    var doc = dialog.ownerDocument;
    var win = doc.defaultView;
    var panel = dialog.querySelector('.prompt-composer');
    var input = dialog.querySelector('#ai-fill-input');
    var confirm = dialog.querySelector('#ai-fill-confirm');
    var confirmLabel = dialog.querySelector('#ai-fill-confirm-label') || confirm;
    var note = dialog.querySelector('#ai-fill-note');
    var context = dialog.querySelector('#ai-fill-context');
    var count = dialog.querySelector('#ai-fill-count');
    var draftStatus = dialog.querySelector('#ai-fill-draft-status');
    var expand = dialog.querySelector('#ai-fill-expand');
    var expandLabel = expand && (expand.querySelector('[data-ai-fill-expand-label]') || expand);
    var closeButtons = Array.from(dialog.querySelectorAll('[data-ai-fill-cancel]'));
    var texts = Object.assign({}, defaults, options.texts || {});
    var limit = Number.isInteger(options.maxChars) && options.maxChars > 0 ? options.maxChars : 12000;
    var prefix = 'texere.aiFillDraft.v1.' + encodeURIComponent(String(options.userId))
      + '.' + encodeURIComponent(String(options.bookId)) + '.';
    var drafts = new Map();
    var current = null;
    var opened = false;
    var busy = false;
    var composing = false;
    var expanded = false;
    var errorText = '';
    var draftState = 'empty';
    var returnFocus = null;
    var bodyStyle = null;
    var initialPlaceholder = input.placeholder;
    var viewport = win.visualViewport;

    function interpolate(value, values) {
      return String(value).replace(/\{(\w+)\}/g, function (match, name) {
        return Object.prototype.hasOwnProperty.call(values, name) ? values[name] : match;
      });
    }
    function formatted(value) { return value.toLocaleString('zh-TW'); }
    function keyOf(descriptor) { return prefix + encodeURIComponent(String(descriptor.key)); }
    function storage() { return win.sessionStorage; }
    function normalize(record) {
      if (!record || typeof record !== 'object' || typeof record.text !== 'string' || !record.text) return null;
      function position(value) {
        return Number.isInteger(value) ? Math.min(Math.max(value, 0), record.text.length) : record.text.length;
      }
      return {
        text: record.text,
        start: position(record.start),
        end: position(record.end),
        scroll: Number.isFinite(record.scroll) ? Math.max(0, record.scroll) : 0,
      };
    }
    function slotFor(descriptor) {
      var key = keyOf(descriptor);
      if (drafts.has(key)) return drafts.get(key);
      var slot = { key: key, record: null, persisted: false, volatile: false };
      try {
        var saved = storage().getItem(key);
        if (saved !== null) {
          slot.record = normalize(JSON.parse(saved));
          slot.persisted = !!slot.record;
        }
      } catch (_) { /* 儲存可能被瀏覽器拒絕；仍可在目前頁面接續編輯。 */ }
      drafts.set(key, slot);
      return slot;
    }
    function capture() {
      if (!input.value) return null;
      return { text: input.value, start: input.selectionStart, end: input.selectionEnd, scroll: input.scrollTop };
    }
    function saveDraft() {
      if (!current) return;
      var slot = slotFor(current);
      slot.record = capture();
      try {
        if (slot.record) storage().setItem(slot.key, JSON.stringify(slot.record));
        else storage().removeItem(slot.key);
        slot.persisted = !!slot.record;
        slot.volatile = false;
      } catch (_) { slot.volatile = !!slot.record || slot.persisted; }
      draftState = slot.volatile ? 'memory' : (slot.record ? 'saved' : 'empty');
    }
    function clearSubmittedDraft(text) {
      var slot = slotFor(current);
      if (input.value !== text) { saveDraft(); return; }
      slot.record = null;
      try { storage().removeItem(slot.key); slot.persisted = false; slot.volatile = false; }
      catch (_) { slot.volatile = slot.persisted; }
    }
    function render() {
      var length = Array.from(input.value).length;
      var overLimit = length > limit;
      var values = { count: formatted(length), limit: formatted(limit) };
      count.textContent = interpolate(texts.count, values);
      count.classList.toggle('is-over-limit', overLimit);
      input.setAttribute('aria-invalid', String(overLimit));
      input.readOnly = busy;
      confirm.disabled = busy || overLimit;
      confirmLabel.textContent = busy ? texts.submitting : texts.idle;
      closeButtons.forEach(function (button) { button.disabled = busy; });
      if (expand) {
        expand.disabled = busy;
        expand.setAttribute('aria-pressed', String(expanded));
        expand.setAttribute('aria-label', expanded ? texts.focusRestore : texts.focusExpand);
        expandLabel.textContent = expanded ? texts.focusRestore : texts.focusExpand;
      }
      panel.setAttribute('aria-busy', String(busy));
      var message = busy ? texts.busy : (overLimit ? interpolate(texts.tooLong, values) : errorText);
      note.textContent = message;
      note.hidden = !message;
      note.setAttribute('role', busy ? 'status' : 'alert');
      draftStatus.dataset.state = draftState;
      draftStatus.textContent = ({ saved: texts.draftSaved, restored: texts.draftRestored,
        memory: texts.draftMemory, empty: texts.draftEmpty })[draftState];
    }
    function focusInput(record) {
      input.focus({ preventScroll: true });
      if (record && typeof input.setSelectionRange === 'function') {
        input.setSelectionRange(record.start, record.end);
        input.scrollTop = record.scroll;
      }
    }
    function lockBody() {
      if (bodyStyle) return;
      bodyStyle = { overflow: doc.body.style.overflow, paddingRight: doc.body.style.paddingRight };
      var scrollbar = Math.max(0, win.innerWidth - doc.documentElement.clientWidth);
      if (scrollbar && typeof win.getComputedStyle === 'function') {
        var padding = parseFloat(win.getComputedStyle(doc.body).paddingRight) || 0;
        doc.body.style.paddingRight = (padding + scrollbar) + 'px';
      }
      doc.body.style.overflow = 'hidden';
    }
    function unlockBody() {
      if (!bodyStyle) return;
      doc.body.style.overflow = bodyStyle.overflow;
      doc.body.style.paddingRight = bodyStyle.paddingRight;
      bodyStyle = null;
    }
    function updateViewport() {
      if (!opened || !viewport || !Number.isFinite(viewport.height) || viewport.height <= 0) return;
      dialog.style.setProperty('--prompt-viewport-height', viewport.height + 'px');
      dialog.style.setProperty('--prompt-viewport-top', Math.max(0, viewport.offsetTop || 0) + 'px');
    }
    function setExpanded(value) {
      expanded = value;
      panel.classList.toggle('is-expanded', expanded);
      render();
    }
    function closeInternal(preserve) {
      if (!opened || busy) return false;
      if (preserve) saveDraft();
      opened = false;
      composing = false;
      dialog.hidden = true;
      unlockBody();
      dialog.style.removeProperty('--prompt-viewport-height');
      dialog.style.removeProperty('--prompt-viewport-top');
      if (typeof options.onClose === 'function') options.onClose(current);
      if (returnFocus && returnFocus.isConnected !== false && typeof returnFocus.focus === 'function') {
        returnFocus.focus({ preventScroll: true });
      }
      returnFocus = null;
      return true;
    }
    function close() { return closeInternal(true); }
    function open(descriptor) {
      if (busy || !descriptor || descriptor.key === undefined || descriptor.key === null) return false;
      if (opened) saveDraft();
      else returnFocus = doc.activeElement;
      current = descriptor;
      errorText = '';
      composing = false;
      var slot = slotFor(descriptor);
      input.value = slot.record ? slot.record.text : '';
      input.placeholder = typeof descriptor.empty === 'string' ? descriptor.empty : initialPlaceholder;
      input.scrollTop = 0;
      context.textContent = descriptor.context || '';
      draftState = slot.volatile ? 'memory' : (slot.record ? 'restored' : 'empty');
      setExpanded(false);
      dialog.hidden = false;
      opened = true;
      lockBody();
      updateViewport();
      focusInput(slot.record);
      if (typeof options.onOpen === 'function') options.onOpen(current);
      return true;
    }
    function setBusy(value) {
      if (busy === value) return;
      busy = value;
      if (typeof options.onBusy === 'function') options.onBusy(busy);
    }
    function insertText(text) {
      if (!opened) return { ok: false, reason: 'closed' };
      if (busy) return { ok: false, reason: 'busy' };
      if (composing) return { ok: false, reason: 'composing' };
      var value = input.value ? input.value + '\n\n' + text : String(text);
      if (Array.from(value).length > limit) return { ok: false, reason: 'tooLong' };
      input.value = value;
      errorText = '';
      input.focus({ preventScroll: true });
      input.setSelectionRange(value.length, value.length);
      input.scrollTop = input.scrollHeight;
      saveDraft();
      render();
      return { ok: true };
    }
    function submit() {
      if (!opened || busy || composing || Array.from(input.value).length > limit) return Promise.resolve(false);
      saveDraft();
      var submitted = input.value;
      var descriptor = current;
      var failureResult = null;
      setBusy(true);
      errorText = '';
      render();
      return Promise.resolve().then(function () {
        return options.onSubmit(submitted, descriptor);
      }).then(function (result) {
        if (!result || !result.ok) {
          failureResult = result;
          errorText = result && Object.prototype.hasOwnProperty.call(result, 'error')
            ? String(result.error == null ? '' : result.error) : texts.networkError;
          return false;
        }
        clearSubmittedDraft(submitted);
        setBusy(false);
        closeInternal(false);
        return true;
      }).catch(function () {
        errorText = texts.networkError;
        return false;
      }).finally(function () {
        setBusy(false);
        render();
        if (failureResult && typeof options.onFailure === 'function') options.onFailure(failureResult);
        if (opened) focusInput(slotFor(current).record);
      });
    }
    function visibleFocusable() {
      return Array.from(dialog.querySelectorAll('button, [href], input, select, textarea, summary, [tabindex]'))
        .filter(function (element) {
          if (element.disabled || element.hidden || element.getAttribute('tabindex') === '-1') return false;
          if (element.closest && element.closest('[hidden]')) return false;
          return !element.getClientRects || element.getClientRects().length > 0;
        });
    }
    function hasVolatileDraft() {
      return Array.from(drafts.values()).some(function (slot) { return slot.volatile; });
    }

    input.addEventListener('input', function () {
      if (!opened || busy) return;
      errorText = '';
      saveDraft();
      render();
    });
    input.addEventListener('compositionstart', function () { composing = true; });
    input.addEventListener('compositionend', function () { composing = false; });
    ['select', 'scroll', 'blur'].forEach(function (type) {
      input.addEventListener(type, function () { if (opened && !busy) saveDraft(); });
    });
    confirm.addEventListener('click', function () { submit(); });
    closeButtons.forEach(function (button) { button.addEventListener('click', close); });
    if (expand) expand.addEventListener('click', function () {
      if (!opened || busy) return;
      var selection = capture();
      setExpanded(!expanded);
      focusInput(selection);
    });
    dialog.addEventListener('keydown', function (event) {
      if (!opened || event.isComposing || composing || event.keyCode === 229) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close();
      } else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
        event.preventDefault();
        submit();
      } else if (event.key === 'Tab') {
        var elements = visibleFocusable();
        var first = elements[0], last = elements[elements.length - 1];
        if (!first) { event.preventDefault(); focusInput(); }
        else if (event.shiftKey && (doc.activeElement === first || !dialog.contains(doc.activeElement))) {
          event.preventDefault(); last.focus({ preventScroll: true });
        } else if (!event.shiftKey && (doc.activeElement === last || !dialog.contains(doc.activeElement))) {
          event.preventDefault(); first.focus({ preventScroll: true });
        }
      }
    });
    doc.addEventListener('focusin', function (event) {
      if (opened && !dialog.contains(event.target)) focusInput();
    });
    win.addEventListener('pagehide', function () { if (opened) saveDraft(); });
    if (viewport) {
      viewport.addEventListener('resize', updateViewport);
      viewport.addEventListener('scroll', updateViewport);
    }
    win.addEventListener('beforeunload', function (event) {
      if (opened) saveDraft();
      if (!busy && !hasVolatileDraft()) return;
      event.preventDefault();
      event.returnValue = '';
    });

    return { open: open, close: close, isBusy: function () { return busy; }, hasVolatileDraft: hasVolatileDraft,
      getText: function () { return input.value; }, insertText: insertText,
      isOpen: function () { return opened; },
      descriptorKey: function () { return current ? String(current.key) : ''; },
      persistDraft: function () { if (opened) saveDraft(); return !hasVolatileDraft(); } };
  }
  return { create: create };
});
