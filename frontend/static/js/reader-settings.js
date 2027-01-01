/* 閱讀外觀與章末跳章：只保存樣式偏好，章節網址使用伺服器提供的完成章節清單。 */
(function () {
  'use strict';

  var root = document.querySelector('[data-reader-settings]');
  if (!root) return;
  var controls = root.querySelector('[data-reader-settings-controls]');
  if (!controls) return;

  var FONT_KEY = 'texere.readerFontSize';
  var SETTINGS_KEY = 'texere.readerSettings';
  var sizes = [16, 18, 20, 22];
  var choices = {
    font: {
      serif: 'var(--font-reading, var(--font-heading))', sans: 'var(--font-body)',
      rounded: 'var(--font-playful)', kai: '"BiauKai", "DFKai-SB", "Kaiti TC", "KaiTi", var(--font-reading)',
    },
    tone: { default: 'default', honey: 'honey', sage: 'sage', night: 'night' },
    line: { compact: '1.8', comfortable: '2.1', spacious: '2.4' },
    width: { standard: '42rem', focused: '34rem', wide: '100%' },
  };
  var defaults = { font: 'serif', tone: 'default', line: 'comfortable', width: 'standard' };
  var size = 18;
  var preferences = normalizePreferences(null);
  var sizeButtons = controls.querySelectorAll('[data-reader-font-step]');
  var output = controls.querySelector('[data-reader-font-value]');
  var toggle = controls.querySelector('[data-reader-settings-toggle]');
  var panel = root.querySelector('[data-reader-settings-panel]');
  var selects = root.querySelectorAll('[data-reader-preference]');
  var reset = root.querySelector('[data-reader-settings-reset]');

  function normalizeSize(value) {
    var parsed = Number(value);
    return sizes.indexOf(parsed) !== -1 ? parsed : 18;
  }

  function normalizePreferences(value) {
    var normalized = {};
    Object.keys(defaults).forEach(function (key) {
      var candidate = value && value[key];
      normalized[key] = typeof candidate === 'string' && Object.prototype.hasOwnProperty.call(choices[key], candidate)
        ? candidate : defaults[key];
    });
    return normalized;
  }

  function parsePreferences(value) {
    try { return normalizePreferences(JSON.parse(value)); }
    catch (err) { return normalizePreferences(null); }
  }

  function apply() {
    root.style.setProperty('--reader-font-size', size + 'px');
    root.style.setProperty('--reader-typeface', choices.font[preferences.font]);
    root.style.setProperty('--reader-line-height', choices.line[preferences.line]);
    root.style.setProperty('--reader-measure', choices.width[preferences.width]);
    root.dataset.readerTone = preferences.tone;
    if (output) output.textContent = size + ' px';
    sizeButtons.forEach(function (button) {
      button.disabled = Number(button.dataset.readerFontStep) < 0 ? size === sizes[0] : size === sizes[sizes.length - 1];
    });
    selects.forEach(function (select) {
      var key = select.dataset.readerPreference;
      if (Object.prototype.hasOwnProperty.call(defaults, key)) select.value = preferences[key];
    });
  }

  function restore() {
    try {
      size = normalizeSize(window.localStorage.getItem(FONT_KEY));
      preferences = parsePreferences(window.localStorage.getItem(SETTINGS_KEY));
    } catch (err) { /* 無法存取儲存空間時保留此頁的選擇。 */ }
    apply();
  }

  function remember() {
    try {
      window.localStorage.setItem(FONT_KEY, String(size));
      window.localStorage.setItem(SETTINGS_KEY, JSON.stringify(preferences));
    } catch (err) { /* 私密視窗或容量不足也不阻擋閱讀。 */ }
  }

  function showPanel(open) {
    if (!panel || !toggle) return;
    panel.hidden = !open;
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  sizeButtons.forEach(function (button) {
    button.addEventListener('click', function () {
      var step = Number(button.dataset.readerFontStep);
      if (step !== -1 && step !== 1) return;
      var index = Math.max(0, Math.min(sizes.length - 1, sizes.indexOf(size) + step));
      size = sizes[index];
      apply();
      remember();
    });
  });
  selects.forEach(function (select) {
    select.addEventListener('change', function () {
      var key = select.dataset.readerPreference;
      if (!Object.prototype.hasOwnProperty.call(defaults, key)) return;
      preferences[key] = Object.prototype.hasOwnProperty.call(choices[key], select.value) ? select.value : defaults[key];
      apply();
      remember();
    });
  });
  if (toggle && panel) {
    toggle.addEventListener('click', function () { showPanel(panel.hidden); });
    panel.addEventListener('keydown', function (event) {
      if (event.key !== 'Escape') return;
      showPanel(false);
      toggle.focus();
    });
  }
  if (reset) reset.addEventListener('click', function () {
    size = 18;
    preferences = normalizePreferences(null);
    apply();
    remember();
  });

  restore();
  controls.hidden = false;

  window.addEventListener('storage', function (event) {
    if (event.key !== FONT_KEY && event.key !== SETTINGS_KEY && event.key !== null) return;
    try {
      if (event.storageArea && event.storageArea !== window.localStorage) return;
    } catch (err) { return; }
    if (event.key === FONT_KEY || event.key === null) size = normalizeSize(event.newValue);
    if (event.key === SETTINGS_KEY || event.key === null) preferences = parsePreferences(event.newValue);
    apply();
  });
  window.addEventListener('pageshow', function (event) {
    if (event.persisted) restore();
  });

  // 鍵盤 ← → 切換上一章／下一章：只走伺服器輸出的連結，輸入框、選單、按鈕、對話框內、
  // 輸入法選字中或按著修飾鍵時不觸發；第一章／最後一章沒有對應連結就什麼都不做。
  var navigation = {
    ArrowLeft: root.querySelector('[data-reader-nav="prev"]'),
    ArrowRight: root.querySelector('[data-reader-nav="next"]'),
  };
  var keyboardHint = root.querySelector('[data-reader-keyboard-hint]');
  function navigationTarget(link) {
    var href = link && typeof link.getAttribute === 'function' ? link.getAttribute('href') : null;
    return typeof href === 'string' && /^\/[^/\\]/.test(href) ? href : null;
  }
  if (navigation.ArrowLeft || navigation.ArrowRight) {
    window.addEventListener('keydown', function (event) {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (!Object.prototype.hasOwnProperty.call(navigation, event.key)) return;
      var node = event.target;
      if (node && typeof node.closest === 'function'
          && node.closest('input, textarea, select, button, [contenteditable], [role="dialog"]')) return;
      var href = navigationTarget(navigation[event.key]);
      if (!href) return;
      event.preventDefault();
      window.location.assign(href);
    });
    if (keyboardHint) keyboardHint.hidden = false;
  }

  var jump = root.querySelector('[data-reader-chapter-jump]');
  if (!jump) return;
  var chapterSelect = jump.querySelector('[data-reader-jump-select]');
  var go = jump.querySelector('[data-reader-jump-go]');
  if (!chapterSelect || !go) return;
  var currentTarget = chapterSelect.value;
  var chapterTargets = Array.from(chapterSelect.options, function (option) { return option.value; });
  function validTarget() {
    var value = chapterSelect.value;
    return value !== currentTarget && /^\/[^/]/.test(value) && chapterTargets.indexOf(value) !== -1;
  }
  chapterSelect.addEventListener('change', function () { go.disabled = !validTarget(); });
  go.addEventListener('click', function () {
    if (validTarget()) window.location.assign(chapterSelect.value);
  });
  go.disabled = !validTarget();
  jump.hidden = false;
})();
