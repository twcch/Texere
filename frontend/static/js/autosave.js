/* 自動儲存 Coordinator：集中 debounce、在途請求與失敗重試。
   request 保持 HTTP client 的介面；flush 在複製前等舊請求結束、提交最新值、
   重試失敗欄位。畫面與角色 AI 註記的合併規則仍由工作台負責。 */
(function (root, factory) {
  'use strict';
  var autosave = factory();
  if (typeof module === 'object' && module.exports) module.exports = autosave;
  else (root.Texere = root.Texere || {}).autosave = autosave;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  /* 同一網址的寫入依序送出，避免較慢的舊請求覆蓋新值；不同網址維持並行。 */
  function inOrder(send) {
    var chains = new Map();
    function write(method, url, data) {
      var writing = (chains.get(url) || Promise.resolve()).catch(function () {}).then(function () {
        return send(method, url, data);
      });
      chains.set(url, writing);
      function clear() { if (chains.get(url) === writing) chains.delete(url); }
      writing.then(clear, clear);
      return writing;
    }
    // 解決衝突前先讓已入列的舊稿都收到衝突回應，避免它們獲得作者剛接受的新版本。
    write.settled = function (url) {
      var chain = chains.get(url);
      if (!chain) return Promise.resolve();
      return chain.catch(function () {}).then(function () { return write.settled(url); });
    };
    return write;
  }

  function createCoordinator(client, options) {
    options = options || {};
    var schedule = options.setTimeout || setTimeout;
    var unschedule = options.clearTimeout || clearTimeout;
    var pending = new Set();
    var failed = new Map();
    var latest = new Map();
    var callbacks = new Map();
    var timers = new Map();
    var flushing = null;

    function notify() {
      if (options.onStateChange) options.onStateChange({
        queued: callbacks.size, pending: pending.size, failed: failed.size,
      });
    }

    function request(method, url, data, init) {
      // init（例如停止生成用的 AbortSignal）只在呼叫端提供時轉交，維持既有的 client 參數。
      var promise = arguments.length > 3 ? client(method, url, data, init) : client(method, url, data);
      if (method === 'GET' || (options.exclude && options.exclude(method, url))) return promise;
      pending.add(promise);
      var key = (method === 'PATCH' || method === 'PUT') && !(options.retryable && !options.retryable(method, url, data))
        ? method + url + JSON.stringify(Object.keys(data || {}).sort()) : null;
      var save = { method: method, url: url, data: data };
      if (key) latest.set(key, save);
      notify();
      function settle(ok) {
        pending.delete(promise);
        if (key && latest.get(key) === save) {
          latest.delete(key);
          if (ok) failed.delete(key);
          else failed.set(key, save);
        }
        notify();
      }
      promise.then(function (response) {
        settle(response.ok);
        if (method === 'DELETE' && response.ok) {
          // 刪除前已送出的寫入可能稍後才失敗，也不能再排入重試。
          [failed, latest].forEach(function (saves) {
            saves.forEach(function (save, saveKey) {
              if (save.url === url) saves.delete(saveKey);
            });
          });
          notify();
        }
      }, function () { settle(false); });
      return promise;
    }

    function cancel(key) {
      unschedule(timers.get(key));
      timers.delete(key);
      callbacks.delete(key);
      notify();
    }

    // 作者採用了伺服器提供的值，舊稿不能再由 flush 排入重試。
    function forget(url, field) {
      [failed, latest].forEach(function (saves) {
        saves.forEach(function (save, key) {
          if (save.url === url && Object.prototype.hasOwnProperty.call(save.data, field)) saves.delete(key);
        });
      });
      notify();
    }

    function debounce(key, callback) {
      cancel(key);
      callbacks.set(key, callback);
      timers.set(key, schedule(function () {
        cancel(key);
        callback();
      }, options.delay === undefined ? 700 : options.delay));
      notify();
    }

    function waitForWrites() {
      var requests = Array.from(pending).concat(options.pending ? options.pending() : []);
      if (!requests.length) return Promise.resolve();
      return Promise.all(requests.map(function (promise) {
        return promise.catch(function () {});
      })).then(waitForWrites);
    }

    function drainEdits() {
      timers.forEach(function (timer) { unschedule(timer); });
      return waitForWrites().then(function () {
        if (!callbacks.size) return;
        Array.from(callbacks.entries()).forEach(function (entry) {
          cancel(entry[0]);
          entry[1]();
        });
        // 等待網路時仍可繼續編輯；導航前也必須提交這段期間新排入的值。
        return drainEdits();
      });
    }

    function flush() {
      // 儲存、複製與導航可同時要求 flush，共用一次排程與重試。
      if (flushing) return flushing;
      flushing = drainEdits().then(function () {
        return Promise.all(Array.from(failed.values()).map(function (save) {
          return request(save.method, save.url, save.data).then(function (response) {
            if (response.ok && options.onRetrySuccess) {
              return options.onRetrySuccess(save.method, save.url, save.data, response);
            }
          }).catch(function () {});
        }));
      }).then(drainEdits).then(function () {
        flushing = null;
        return failed.size === 0;
      }, function (error) {
        flushing = null;
        throw error;
      });
      return flushing;
    }

    return { request: request, debounce: debounce, cancel: cancel, forget: forget, flush: flush };
  }

  return { createCoordinator: createCoordinator, inOrder: inOrder };
});
