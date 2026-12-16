/* 表單驗證後將焦點放到錯誤摘要；驗證與提交仍由原生表單及 Django 處理。 */
(function () {
  'use strict';
  var summary = document.querySelector('[data-form-errors]');
  if (summary) summary.focus();
})();
