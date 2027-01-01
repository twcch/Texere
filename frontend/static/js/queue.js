/* 只在伺服器明確回報「已排隊」時重送。請求結果不明時不可自動重送。 */
(function () {
  'use strict';
  const box = document.getElementById('generation-queue');
  if (!box) return;
  const cancel = box.querySelector('button');
  const status = box.querySelector('strong');
  const config = box.dataset;

  function valid(ticket) {
    return ticket && typeof ticket.token === 'string' && ticket.token.length > 0 &&
      Number.isSafeInteger(ticket.position) && ticket.position > 0 && typeof ticket.ready === 'boolean';
  }
  function wait(ticket, headers, signal) {
    const token = ticket.token;
    const controller = new AbortController();
    function inform(action) {
      return fetch(config.endpoint, {
        method: 'POST',
        headers: {'X-CSRFToken': headers['X-CSRFToken'], 'Content-Type': 'application/json'},
        body: JSON.stringify({token, action}),
        keepalive: action === 'cancel',
        signal: action === 'poll' ? controller.signal : undefined,
      });
    }
    return new Promise(function (resolve) {
      let done = false;
      let timer;
      function finish(result) {
        if (done) return;
        done = true;
        clearTimeout(timer);
        controller.abort();
        cancel.removeEventListener('click', stop);
        window.removeEventListener('pagehide', stop);
        if (signal) signal.removeEventListener('abort', stop);
        box.hidden = true;
        if (result !== 'ready') inform('cancel').catch(function () {});
        resolve(result);
      }
      function stop() { finish('cancelled'); }
      function update(entry) {
        if (done) return;
        if (entry.ready) { finish('ready'); return; }
        status.textContent = config.position.replace('{n}', String(entry.position));
        timer = setTimeout(async function () {
          try {
            const res = await inform('poll');
            if (!res.ok) { finish('expired'); return; }
            const state = await res.json();
            if (!valid(state) || state.token !== token) { finish('expired'); return; }
            update(state);
          } catch (_) { finish('expired'); }
        }, 3000);
      }
      box.hidden = false;
      cancel.addEventListener('click', stop);
      window.addEventListener('pagehide', stop);
      if (signal) signal.addEventListener('abort', stop);
      if (signal && signal.aborted) stop();
      else update(ticket);
    });
  }
  async function send(transport, url, init) {
    init.headers['X-Texere-Queue'] = 'join';
    while (true) {
      const response = await transport(url, init);
      if (response.status !== 429) return response;
      const data = await response.clone().json().catch(() => ({}));
      if (!data || !data.error || data.error.code !== 'ai_busy' || !valid(data.error.queue)) return response;
      const ticket = data.error.queue;
      const result = await wait(ticket, init.headers, init.signal);
      if (result !== 'ready') {
        return new Response(JSON.stringify({error: {
          code: 'ai_queue_' + result, message: config[result], billing_state: 'not_charged'
        }}), {status: 409, headers: {'Content-Type': 'application/json'}});
      }
      init.headers['X-Texere-Queue'] = ticket.token;
    }
  }
  (window.Texere = window.Texere || {}).queue = { send };

  // 手動章節摘要使用原生表單，保留既有重新導向及 Django 訊息。
  document.querySelectorAll('[data-recap-queue]').forEach(async function (form) {
    const field = document.createElement('input');
    field.type = 'hidden';
    field.name = 'ai_queue';
    field.value = 'join';
    form.appendChild(field);
    const token = form.dataset.queueToken;
    if (!token) return;
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    const result = await wait({token, position: form.dataset.queuePosition},
      {'X-CSRFToken': form.elements.csrfmiddlewaretoken.value});
    button.disabled = false;
    if (result === 'ready') {
      field.value = token;
      form.requestSubmit();
    } else {
      const message = document.createElement('p');
      message.setAttribute('role', 'status');
      message.textContent = config[result];
      form.appendChild(message);
    }
  });
})();
