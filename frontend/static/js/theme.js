/* 全站外觀：先套用偏好再載入樣式；與 Django 後台共用 theme 儲存鍵。 */
(function () {
  'use strict';

  var STORAGE_KEY = 'theme';
  var system = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : { matches: false };
  var selects = [];
  var preference = 'auto';

  function validTheme(value) {
    return value === 'light' || value === 'dark' ? value : 'auto';
  }

  try { preference = validTheme(window.localStorage.getItem(STORAGE_KEY)); }
  catch (err) { /* 無法存取儲存空間時仍可在此頁切換。 */ }

  function apply(value) {
    preference = validTheme(value);
    var scheme = preference === 'auto' ? (system.matches ? 'dark' : 'light') : preference;
    document.documentElement.dataset.theme = preference;
    document.documentElement.dataset.colorScheme = scheme;
    var meta = document.querySelector('meta[name="theme-color"]');
    // 頁面以 data-light／data-dark 指定瀏覽器工具列色，與目前頁首一致。
    var tint = meta && meta.dataset ? meta.dataset[scheme] : '';
    if (meta) meta.setAttribute('content', tint || (scheme === 'dark' ? '#171d1a' : '#254d42'));
    selects.forEach(function (select) { select.value = preference; });
  }

  // 這支 script 放在 head、樣式之前，避免已選深色的頁面先閃出淺色。
  apply(preference);

  function choose(value) {
    apply(value);
    try { window.localStorage.setItem(STORAGE_KEY, preference); }
    catch (err) { /* 寫入失敗不阻擋目前頁面的外觀切換。 */ }
  }

  function bindControls() {
    selects = document.querySelectorAll('[data-theme-select]');
    selects.forEach(function (select) {
      select.addEventListener('change', function () {
        choose(select.value);
      });
    });
    document.querySelectorAll('.theme-toggle').forEach(function (button) {
      button.addEventListener('click', function () {
        // 沿用 Django 後台的循環順序，第一次點擊就切到與系統相反的明暗。
        var modes = system.matches ? ['auto', 'light', 'dark'] : ['auto', 'dark', 'light'];
        choose(modes[(modes.indexOf(preference) + 1) % modes.length]);
      });
    });
    apply(preference);
    document.querySelectorAll('[data-theme-control]').forEach(function (control) { control.hidden = false; });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bindControls, { once: true });
  else bindControls();

  function followSystem() {
    if (preference === 'auto') apply(preference);
  }
  if (system.addEventListener) system.addEventListener('change', followSystem);
  else if (system.addListener) system.addListener(followSystem);

  window.addEventListener('pageshow', function (event) {
    if (!event.persisted) return;
    // 上一頁／下一頁可能還原整個頁面，不重新執行 script；讀回離開期間的新選擇。
    var restored = preference;
    try { restored = validTheme(window.localStorage.getItem(STORAGE_KEY)); }
    catch (err) { /* 讀取失敗時保留此頁已選擇的外觀。 */ }
    apply(restored);
  });

  window.addEventListener('storage', function (event) {
    if (event.key !== STORAGE_KEY && event.key !== null) return;
    try {
      if (event.storageArea && event.storageArea !== window.localStorage) return;
    } catch (err) { return; }
    apply(event.key === null ? 'auto' : event.newValue);
  });
})();
