/* SSE 傳輸 Adapter：處理 UTF-8、CR/LF、跨 chunk 與多行 data。
   頁面只處理事件物件與自身的完成／回復策略；未以空行結束的事件不提交。 */
(function (root, factory) {
  'use strict';
  var stream = factory();
  if (typeof module === 'object' && module.exports) module.exports = stream;
  else (root.Texere = root.Texere || {}).stream = stream;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function createParser(onData) {
    var line = '';
    var data = [];
    var afterCR = false;

    function consumeLine() {
      if (!line) {
        var payload = data;
        data = [];
        if (payload.length) onData(payload.join('\n'));
      } else if (line.charAt(0) !== ':') {
        var colon = line.indexOf(':');
        var field = colon === -1 ? line : line.slice(0, colon);
        var value = colon === -1 ? '' : line.slice(colon + 1);
        if (value.charAt(0) === ' ') value = value.slice(1);
        if (field === 'data') data.push(value);
      }
      line = '';
    }

    return {
      push: function (text) {
        for (var i = 0; i < text.length; i += 1) {
          var char = text.charAt(i);
          if (afterCR) {
            afterCR = false;
            if (char === '\n') continue;
          }
          if (char === '\r' || char === '\n') {
            consumeLine();
            afterCR = char === '\r';
          } else line += char;
        }
      },
    };
  }

  function isEventStream(response) {
    var type = (response.headers.get('Content-Type') || '').split(';')[0].trim().toLowerCase();
    return response.ok && type === 'text/event-stream' && !!response.body;
  }

  async function consumeJSON(response, onEvent) {
    if (!isEventStream(response)) throw new Error('Expected a successful SSE response.');
    var reader = response.body.getReader();
    var decoder = new TextDecoder();
    var parser = createParser(function (payload) {
      var event = JSON.parse(payload);
      if (!event || typeof event !== 'object' || Array.isArray(event)) {
        throw new Error('Expected an SSE event object.');
      }
      onEvent(event);
    });
    try {
      while (true) {
        var step = await reader.read();
        if (step.done) break;
        parser.push(decoder.decode(step.value, { stream: true }));
      }
      parser.push(decoder.decode());
    } catch (error) {
      // 解析或 UI callback 出錯也須釋放串流；保留原始錯誤（包含 AbortError）。
      try { await reader.cancel(); } catch (ignored) { /* 斷線後 cancel 也可能失敗 */ }
      throw error;
    } finally {
      reader.releaseLock();
    }
  }

  return { createParser: createParser, isEventStream: isEventStream, consumeJSON: consumeJSON };
});
