(function () {
  'use strict';
  var badge = document.querySelector('[data-inbox-count]');
  if (!badge) return;
  fetch(badge.dataset.url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    .then(function (response) { return response.ok ? response.json() : null; })
    .then(function (data) {
      if (!data || !Number.isInteger(data.unread) || data.unread < 0) return;
      badge.textContent = data.unread > 99 ? '99+' : String(data.unread);
      badge.hidden = data.unread === 0;
    }).catch(function () {});
})();
