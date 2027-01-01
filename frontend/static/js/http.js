/* 共用 HTTP 邊界：頁面只提供 CSRF 來源，保留原始 Response 供 JSON 或 SSE 使用。
   fetch 可注入，讓錯誤與請求契約能在沒有 DOM 的環境中驗證。 */
(function (root, factory) {
  'use strict';
  var http = factory();
  if (typeof module === 'object' && module.exports) module.exports = http;
  else (root.Texere = root.Texere || {}).http = http;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function createClient(options) {
    options = options || {};
    var transport = options.fetch || function (url, init) { return fetch(url, init); };
    return function request(method, url, data, init) {
      init = Object.assign({}, init);
      init.method = method;
      init.headers = Object.assign({}, init.headers, {
        'X-CSRFToken': typeof options.csrf === 'function' ? options.csrf() : (options.csrf || ''),
      });
      if (data !== undefined) {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(data);
      }
      var queue = typeof window !== 'undefined' && window.Texere && window.Texere.queue;
      if (method === 'POST' && queue) return queue.send(transport, url, init);
      return transport(url, init);
    };
  }

  function readJSON(response) {
    return response.json().catch(function () { return {}; }).then(function (data) {
      return { ok: response.ok, status: response.status, data: data || {} };
    });
  }

  function errorOf(result, fallback) {
    var message = result.data && result.data.error && result.data.error.message;
    return typeof message === 'string' ? message : fallback;
  }

  return { createClient: createClient, readJSON: readJSON, errorOf: errorOf };
});
