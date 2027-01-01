/* 共用編輯輔助：字數計數、自動長高、離頁提醒、送出鎖、對話框焦點與錯誤聚焦。
   不讀寫任何儲存空間；原生表單仍由瀏覽器與 Django 送出與驗證，這裡只補回饋。
   計數單位對齊伺服器：長度上限以 code point 計（Python len），字數不計 str.isspace() 空白。 */
(function (root, factory) {
  'use strict';
  var assist = factory();
  if (typeof module === 'object' && module.exports) module.exports = assist;
  else {
    (root.Texere = root.Texere || {}).formAssist = assist;
    if (root.document) assist.autoEnhance(root.document, root);
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // 與 Python str.isspace() 完全相同的 29 個字元；JS 的 \s 多了 ﻿、少了 \x1c-\x1f 與 \x85。
  var SPACE_CLASS = '[\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]';
  var SPACES = new RegExp(SPACE_CLASS + '+', 'g');
  var SPACE = new RegExp(SPACE_CLASS);
  var counterSeq = 0;
  var counterWindows = new WeakSet();

  function normalizeNewlines(text) {
    return String(text === undefined || text === null ? '' : text).replace(/\r\n?/g, '\n');
  }

  // 只從兩端掃描，避免文中一大段空白讓尾端比對反覆回溯。
  function trimSpaces(value) {
    var start = 0, end = value.length;
    while (start < end && SPACE.test(value[start])) start += 1;
    while (end > start && SPACE.test(value[end - 1])) end -= 1;
    return value.slice(start, end);
  }

  /* paragraphs 模式對應 PlainTextField(collapse_blank_lines=True)（core/form_fields.py）：去頭尾空白、三個以上換行壓成一個空行。 */
  function normalize(text, mode) {
    var value = normalizeNewlines(text);
    if (mode === 'paragraphs') value = trimSpaces(value).replace(/\n{3,}/g, '\n\n');
    return value;
  }

  function codePoints(text) {
    var count = 0;
    for (var i = 0; i < text.length; i += 1) {
      var code = text.charCodeAt(i);
      if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
        var next = text.charCodeAt(i + 1);
        if (next >= 0xdc00 && next <= 0xdfff) i += 1;
      }
      count += 1;
    }
    return count;
  }

  function countChars(text, mode) {
    return codePoints(normalize(text, mode));
  }

  function countWords(text) {
    return codePoints(String(text === undefined || text === null ? '' : text).replace(SPACES, ''));
  }

  function formatNumber(value) {
    return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  function fill(template, values) {
    return String(template || '').replace(/\{(\w+)\}/g, function (whole, key) {
      if (!Object.prototype.hasOwnProperty.call(values, key)) return whole;
      var value = values[key];
      return typeof value === 'number' ? formatNumber(value) : String(value);
    });
  }

  function mergeDescribedBy(field, id) {
    var ids = (field.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
    if (ids.indexOf(id) === -1) ids.push(id);
    field.setAttribute('aria-describedby', ids.join(' '));
  }

  function viewOf(doc, options) {
    return (options && options.window) || (doc && doc.defaultView) || null;
  }

  // 上一頁還原表單時只重算仍在頁面上的欄位，避免 window 留住已刪除的動態欄位。
  function restoreCountersOnPageShow(doc, win) {
    if (!win || typeof win.addEventListener !== 'function' || counterWindows.has(win)) return;
    counterWindows.add(win);
    win.addEventListener('pageshow', function () {
      doc.querySelectorAll('input, textarea').forEach(function (field) {
        if (field.formAssistCounter) field.formAssistCounter.update();
      });
    });
  }

  /* 欄位下方的「已用／上限」。超過上限只標示、保留原文，送出與否由呼叫端或伺服器決定。 */
  function attachCounter(field, options) {
    options = options || {};
    if (!field) return null;
    if (field.formAssistCounter) return field.formAssistCounter;
    var limit = Number(options.limit);
    if (!Number.isFinite(limit) || limit < 1) return null;
    var doc = options.document || field.ownerDocument;
    var element = options.element;
    if (!element) {
      element = doc.createElement('p');
      element.className = 'form-counter';
      counterSeq += 1;
      element.id = (options.idPrefix || 'form-counter-') + counterSeq;
      field.insertAdjacentElement('afterend', element);
    }
    if (element.id) mergeDescribedBy(field, element.id);
    var serverInvalid = field.getAttribute('aria-invalid');
    var near = Math.floor(limit * (options.near || 0.9));
    var state = null;
    var count = 0;

    function message(next, previous) {
      if (next === 'over') return options.overText;
      if (next === 'near' && previous === 'ok') return options.nearText;
      if (previous === 'over') return options.withinText;
      return '';
    }

    function update() {
      count = options.measure ? options.measure(field.value) : countChars(field.value, options.mode);
      var next = count > limit ? 'over' : count >= near ? 'near' : 'ok';
      var values = { n: count, max: limit, left: Math.max(0, limit - count) };
      element.textContent = fill(options.template || '{n} / {max}', values);
      element.classList.toggle('is-near-limit', next === 'near');
      element.classList.toggle('is-over-limit', next === 'over');
      element.dataset.state = next;
      if (options.hideWhenOk) element.hidden = next === 'ok';
      if (next === 'over') field.setAttribute('aria-invalid', 'true');
      else if (serverInvalid === null) field.removeAttribute('aria-invalid');
      else field.setAttribute('aria-invalid', serverInvalid);
      if (state !== null && next !== state && options.announce) {
        var text = message(next, state);
        if (text) options.announce(fill(text, values));
      }
      var changed = next !== state;
      state = next;
      if (changed && typeof options.onStateChange === 'function') options.onStateChange(next, count);
      return next;
    }

    field.addEventListener('input', update);
    field.addEventListener('change', update);
    restoreCountersOnPageShow(doc, viewOf(doc, options));
    update();
    var controller = {
      element: element,
      update: update,
      state: function () { return state; },
      count: function () { return count; },
      isOver: function () { return state === 'over'; },
    };
    field.formAssistCounter = controller;
    return controller;
  }

  /* 支援 field-sizing 的瀏覽器交給 CSS；其餘以 rAF 量高度，並維持頁面捲動位置不跳動。 */
  function autoGrow(textarea, options) {
    options = options || {};
    if (!textarea) return { refresh: function () {} };
    var doc = textarea.ownerDocument;
    var win = viewOf(doc, options);
    var css = win && win.CSS;
    if (!options.forceScript && css && typeof css.supports === 'function' && css.supports('field-sizing', 'content')) {
      textarea.style.setProperty('field-sizing', 'content');
      return { refresh: function () {}, native: true };
    }
    var raf = win && typeof win.requestAnimationFrame === 'function' ? win.requestAnimationFrame.bind(win) : null;
    var frame = null;
    function measure() {
      frame = null;
      if (textarea.hidden) return;
      var x = win ? win.scrollX : 0;
      var y = win ? win.scrollY : 0;
      textarea.style.height = 'auto';
      textarea.style.height = textarea.scrollHeight + 'px';
      if (win && typeof win.scrollTo === 'function' && (win.scrollX !== x || win.scrollY !== y)) win.scrollTo(x, y);
    }
    function refresh(immediate) {
      if (immediate === true || !raf) { measure(); return; }
      if (frame === null) frame = raf(measure);
    }
    textarea.addEventListener('input', function () { refresh(); });
    refresh(true);
    return { refresh: refresh, native: false };
  }

  function valueOf(field) {
    if (field.type === 'checkbox' || field.type === 'radio') return field.checked ? '1' : '';
    return String(field.value === undefined || field.value === null ? '' : field.value);
  }

  function editableFields(form) {
    return Array.prototype.filter.call(
      form.querySelectorAll('textarea, input, select'),
      function (field) {
        var type = (field.type || 'text').toLowerCase();
        return ['hidden', 'submit', 'button', 'reset', 'image', 'file', 'password'].indexOf(type) === -1;
      }
    );
  }

  /* 有變動才掛 beforeunload（不阻擋 bfcache）；該表單真正送出時以 formdata 事件解除。 */
  function guardUnsaved(form, options) {
    options = options || {};
    if (!form) return null;
    var doc = options.document || form.ownerDocument;
    var win = viewOf(doc, options);
    if (!win || typeof win.addEventListener !== 'function') return null;
    var formData = typeof win.FormDataEvent === 'function';
    var mode = options.mode === 'nonempty' ? 'nonempty' : 'dirty';
    var fields = options.fields || editableFields(form);
    var initial = fields.map(valueOf);
    var submitting = false;
    var attached = false;

    function changed() {
      return fields.some(function (field, index) {
        var value = valueOf(field);
        return mode === 'nonempty' ? /\S/.test(value) : value !== initial[index];
      });
    }
    function onBeforeUnload(event) {
      if (submitting || !changed()) return undefined;
      event.preventDefault();
      event.returnValue = '';
      return '';
    }
    function sync() {
      var needed = !submitting && changed();
      if (needed && !attached) win.addEventListener('beforeunload', onBeforeUnload);
      if (!needed && attached) win.removeEventListener('beforeunload', onBeforeUnload);
      attached = needed;
    }
    form.addEventListener('input', sync);
    form.addEventListener('change', sync);
    if (formData) {
      form.addEventListener('formdata', function () { submitting = true; sync(); });
    } else {
      // 退路：document 在 form 之後才收到冒泡的 submit，可確認沒有被其他處理取消。
      doc.addEventListener('submit', function (event) {
        if (event.target !== form || event.defaultPrevented) return;
        submitting = true;
        sync();
      });
    }
    win.addEventListener('pageshow', function () { submitting = false; sync(); });
    sync();
    return {
      isArmed: function () { return attached; },
      refresh: sync,
      accept: function () { initial = fields.map(valueOf); submitting = false; sync(); },
    };
  }

  /* 只擋第二次送出，不停用按鈕：停用的 submitter 會讓 name=value 從 POST 消失。 */
  function lockSubmit(form, options) {
    options = options || {};
    if (!form) return null;
    var doc = options.document || form.ownerDocument;
    var win = viewOf(doc, options);
    var schedule = options.setTimeout || (win && win.setTimeout ? win.setTimeout.bind(win) : setTimeout);
    var unschedule = options.clearTimeout || (win && win.clearTimeout ? win.clearTimeout.bind(win) : clearTimeout);
    var timer = null;
    function release() {
      if (timer !== null) unschedule(timer);
      timer = null;
      delete form.dataset.submitting;
      form.removeAttribute('aria-busy');
    }
    doc.addEventListener('submit', function (event) {
      if (event.target !== form) return;
      if (form.dataset.submitting === 'true') {
        event.preventDefault();
        return;
      }
      if (event.defaultPrevented) return;
      form.dataset.submitting = 'true';
      form.setAttribute('aria-busy', 'true');
      timer = schedule(release, options.timeout || 15000);
    });
    if (win && typeof win.addEventListener === 'function') win.addEventListener('pageshow', release);
    return { release: release, isLocked: function () { return form.dataset.submitting === 'true'; } };
  }

  function focusableIn(container) {
    return Array.prototype.filter.call(
      container.querySelectorAll('button, [href], input, select, textarea, summary, [tabindex]'),
      function (element) {
        if (element.disabled || element.hidden || element.type === 'hidden') return false;
        if (element.getAttribute('tabindex') === '-1') return false;
        if (element.closest && element.closest('[hidden]')) return false;
        return !element.getClientRects || element.getClientRects().length > 0;
      }
    );
  }

  function focusElement(element) {
    if (element && typeof element.focus === 'function') element.focus({ preventScroll: false });
  }

  /* 對話框：開啟時聚焦指定的安全按鈕、Tab 圈限、Escape 關閉，關閉後回到觸發的按鈕。 */
  function trapDialog(dialog, options) {
    options = options || {};
    if (!dialog) return null;
    var doc = options.document || dialog.ownerDocument;
    var opened = false;
    var returnTo = null;

    function initialTarget() {
      var target = typeof options.initialFocus === 'function' ? options.initialFocus() : options.initialFocus;
      return target || focusableIn(dialog)[0] || dialog;
    }
    function open(trigger) {
      if (opened) return;
      returnTo = trigger || doc.activeElement;
      dialog.hidden = false;
      opened = true;
      if (typeof options.onOpen === 'function') options.onOpen();
      focusElement(initialTarget());
    }
    function close(force) {
      if (!opened) return true;
      if (force !== true && typeof options.canClose === 'function' && !options.canClose()) return false;
      dialog.hidden = true;
      opened = false;
      if (typeof options.onClose === 'function') options.onClose();
      var back = returnTo;
      returnTo = null;
      if (back && back.isConnected !== false && typeof back.focus === 'function') back.focus({ preventScroll: true });
      return true;
    }
    dialog.addEventListener('keydown', function (event) {
      if (!opened || event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close();
        return;
      }
      if (event.key !== 'Tab') return;
      event.stopPropagation();
      var items = focusableIn(dialog);
      if (!items.length) { event.preventDefault(); return; }
      var first = items[0];
      var last = items[items.length - 1];
      var active = doc.activeElement;
      if (event.shiftKey && (active === first || !dialog.contains(active))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (active === last || !dialog.contains(active))) {
        event.preventDefault();
        first.focus();
      }
    });
    if (options.backdropClose !== false) {
      dialog.addEventListener('click', function (event) { if (event.target === dialog) close(); });
    }
    doc.addEventListener('focusin', function (event) {
      if (!opened || dialog.contains(event.target)) return;
      // 另一個對話框（例如額度不足提示）疊在上方時不搶焦點。
      var other = event.target && event.target.closest && event.target.closest('[role="dialog"], .dialog-backdrop');
      if (other) return;
      focusElement(initialTarget());
    });
    return { open: open, close: close, isOpen: function () { return opened; } };
  }

  /* 伺服器回傳錯誤時把焦點與視線帶到錯誤摘要；使用者已在操作其他元素時不搶焦點。 */
  function focusErrorSummary(root, options) {
    options = options || {};
    if (!root || typeof root.querySelector !== 'function') return null;
    var summary = root.querySelector(options.selector || '[data-form-errors]');
    if (!summary) return null;
    var doc = options.document || summary.ownerDocument || root;
    var active = doc.activeElement;
    if (!options.force && active && active !== doc.body && active !== doc.documentElement) return null;
    var details = summary.closest ? summary.closest('details') : null;
    while (details) {
      details.open = true;
      var parent = details.parentElement;
      details = parent && parent.closest ? parent.closest('details') : null;
    }
    if (!summary.hasAttribute('tabindex')) summary.setAttribute('tabindex', '-1');
    summary.focus({ preventScroll: true });
    if (typeof summary.scrollIntoView === 'function') summary.scrollIntoView({ block: 'center' });
    return summary;
  }

  function readTexts(doc) {
    var node = doc && typeof doc.getElementById === 'function' ? doc.getElementById('form-assist-texts') : null;
    var data = node ? node.dataset : {};
    return {
      count: data.count || '{n} / {max}',
      near: data.near || '',
      over: data.over || '',
      within: data.within || '',
    };
  }

  /* 共用 polite 播報區；先清空再寫入，同一句話重複出現時螢幕報讀器仍會唸。 */
  function createAnnouncer(doc, win) {
    var region = doc && typeof doc.querySelector === 'function' ? doc.querySelector('[data-form-assist-live]') : null;
    var schedule = win && win.setTimeout ? win.setTimeout.bind(win) : setTimeout;
    return function announce(text) {
      if (!region || !text) return;
      region.textContent = '';
      schedule(function () { region.textContent = text; }, 60);
    };
  }

  function counterOptions(field, texts, announce, doc, win) {
    return {
      limit: Number(field.dataset.charLimit),
      mode: field.dataset.charNormalize,
      template: texts.count,
      nearText: texts.near,
      overText: texts.over,
      withinText: texts.within,
      announce: announce,
      document: doc,
      window: win,
    };
  }

  /* 只處理明確標記的表單：form[data-form-assist] 內的 [data-char-limit]、data-unsaved-guard、data-submit-lock。 */
  function enhance(doc, win) {
    if (!doc || typeof doc.querySelectorAll !== 'function') return;
    var texts = readTexts(doc);
    var announce = createAnnouncer(doc, win);
    var forms = Array.prototype.slice.call(doc.querySelectorAll('form[data-form-assist]'));
    forms.forEach(function (form) {
      if (form.dataset.formAssistReady) return;
      form.dataset.formAssistReady = 'true';
      form.querySelectorAll('[data-char-limit]').forEach(function (field) {
        attachCounter(field, counterOptions(field, texts, announce, doc, win));
      });
      if (form.hasAttribute('data-unsaved-guard')) {
        // 送出失敗後重新顯示的原稿與頁面初始值相同；表單帶錯誤時改為「有內容就提醒」。
        var hasErrors = typeof form.querySelector === 'function' && form.querySelector('[data-form-errors]');
        var mode = form.dataset.unsavedGuard || (hasErrors ? 'nonempty' : 'dirty');
        guardUnsaved(form, { mode: mode, document: doc, window: win });
      }
      if (form.hasAttribute('data-submit-lock')) lockSubmit(form, { document: doc, window: win });
    });
    if (forms.length) focusErrorSummary(doc, { document: doc });
  }

  function autoEnhance(doc, win) {
    if (!doc) return;
    if (doc.readyState === 'loading') {
      doc.addEventListener('DOMContentLoaded', function () { enhance(doc, win); }, { once: true });
    } else enhance(doc, win);
  }

  return {
    normalizeNewlines: normalizeNewlines,
    normalize: normalize,
    countChars: countChars,
    countWords: countWords,
    formatNumber: formatNumber,
    fill: fill,
    attachCounter: attachCounter,
    autoGrow: autoGrow,
    guardUnsaved: guardUnsaved,
    lockSubmit: lockSubmit,
    focusableIn: focusableIn,
    trapDialog: trapDialog,
    focusErrorSummary: focusErrorSummary,
    readTexts: readTexts,
    createAnnouncer: createAnnouncer,
    counterOptions: counterOptions,
    enhance: enhance,
    autoEnhance: autoEnhance,
  };
});
