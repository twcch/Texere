/* 提示詞細項元件：負責動態欄位、字數／列數限制與輸入事件。
   儲存由 debounce 與 bind({save}) 注入，元件不依賴 API 路由或工作台狀態。 */
(function () {
  'use strict';

  function createEditor(options) {
    var document = options.document || window.document;
    var LIMITS = options.limits;
    var T = options.texts;
    var debounce = options.debounce;
    // 長度與伺服器同單位；超過上限的區塊整批不送出，原文留在欄位裡。
    var countChars = options.countChars || function (value) { return Array.from(String(value || '')).length; };
    var undoTexts = options.undoTexts || null;

    function attachCounters(scope) {
      if (!options.attachCounter || !scope) return;
      scope.querySelectorAll('[data-detail-value]').forEach(function (field) { options.attachCounter(field); });
    }

    function autoGrow(textarea) {
      textarea.style.height = 'auto';
      textarea.style.height = textarea.scrollHeight + 'px';
    }

    function refreshAddState(block) {
      var rows = block.querySelector('[data-detail-rows]');
      var addBtn = block.querySelector('[data-detail-add]');
      if (rows && addBtn) addBtn.disabled = rows.children.length >= LIMITS.rows;
    }

    /* 切換分頁或 AI 替換細項後，依目前欄位重新量高度與更新列數限制。 */
    function regrowDetails(root) {
      var scope = root || document;
      scope.querySelectorAll('[data-detail-value]').forEach(autoGrow);
      if (scope.matches && scope.matches('[data-detail-block]')) refreshAddState(scope);
      scope.querySelectorAll('[data-detail-block]').forEach(refreshAddState);
      attachCounters(scope);
    }

    function detailRows(block) {
      return Array.prototype.map.call(
        block.querySelectorAll('[data-detail-row]'),
        function (row) {
          return {
            label: row.querySelector('[data-detail-label-input]').value,
            value: row.querySelector('[data-detail-value]').value,
          };
        }
      );
    }

    /* label 只是預先填好的起手式，跟自己加的列一樣可改可刪 */
    function newDetailRow(label) {
      var row = document.createElement('div');
      row.className = 'detail-row';
      row.setAttribute('data-detail-row', '');

      var input = document.createElement('input');
      input.className = 'input detail-label-input';
      input.setAttribute('data-detail-label-input', '');
      input.maxLength = LIMITS.label;
      input.placeholder = T.detailLabelPh;
      input.setAttribute('aria-label', T.detailNameLabel);
      if (label) input.value = label;
      row.appendChild(input);

      var value = document.createElement('textarea');
      value.className = 'input detail-value';
      value.setAttribute('data-detail-value', '');
      value.rows = 1;
      value.placeholder = T.detailValuePh;
      value.setAttribute('aria-label', T.detailValueLabel);
      row.appendChild(value);

      var remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'detail-row-x';
      remove.setAttribute('data-detail-remove', '');
      remove.title = T.removeDetail;
      remove.setAttribute('aria-label', T.removeDetail);
      remove.textContent = '×';
      row.appendChild(remove);

      return row;
    }

    /* opts: {block, key, save(rows)} — save 由呼叫端決定送到哪個資源 */
    function bindDetailBlock(opts) {
      var block = opts.block;
      if (!block || block.dataset.detailBound) return;
      block.dataset.detailBound = '1';
      var rows = block.querySelector('[data-detail-rows]');
      var addBtn = block.querySelector('[data-detail-add]');

      function overLimit() {
        if (!LIMITS.value) return null;
        return Array.prototype.find.call(block.querySelectorAll('[data-detail-value]'), function (field) {
          return countChars(field.value) > LIMITS.value;
        }) || null;
      }
      function flush() {
        if (opts.changed) opts.changed();
        var over = overLimit();
        if (over) {
          if (options.onInvalid) options.onInvalid(opts.key, over);
          return;
        }
        if (options.onValid) options.onValid(opts.key);
        var payload = detailRows(block);
        debounce(opts.key, function () { opts.save(payload); });
      }
      block.querySelectorAll('[data-detail-value]').forEach(autoGrow);
      refreshAddState(block);
      attachCounters(block);

      /* 「×」移除後 10 秒內可以復原：放回原本的位置並重新排入儲存。 */
      var undoBar = null, undoTimer = null;
      function clearUndo() {
        if (undoTimer) clearTimeout(undoTimer);
        undoTimer = null;
        if (undoBar) undoBar.hidden = true;
      }
      function offerUndo(row, index) {
        if (!undoTexts || !rows || typeof rows.insertBefore !== 'function') return;
        if (!undoBar) {
          undoBar = document.createElement('div');
          undoBar.className = 'detail-undo';
          undoBar.setAttribute('role', 'status');
          var text = document.createElement('span');
          text.textContent = undoTexts.removed;
          var button = document.createElement('button');
          button.type = 'button';
          button.className = 'btn btn-ghost detail-undo-button';
          button.textContent = undoTexts.undo;
          undoBar.appendChild(text);
          undoBar.appendChild(button);
          rows.insertAdjacentElement('afterend', undoBar);
          button.addEventListener('click', function () {
            var pendingRow = undoBar.row;
            if (!pendingRow || rows.children.length >= LIMITS.rows) { clearUndo(); return; }
            rows.insertBefore(pendingRow, rows.children[undoBar.index] || null);
            undoBar.row = null;
            clearUndo();
            refreshAddState(block);
            flush();
            pendingRow.querySelector('[data-detail-label-input]').focus();
          });
        }
        undoBar.row = row;
        undoBar.index = index;
        undoBar.hidden = false;
        if (undoTimer) clearTimeout(undoTimer);
        undoTimer = setTimeout(function () { undoBar.row = null; clearUndo(); }, 10000);
      }

      block.addEventListener('input', function (e) {
        if (e.target.hasAttribute('data-detail-value')) autoGrow(e.target);
        if (e.target.hasAttribute('data-detail-value') || e.target.hasAttribute('data-detail-label-input')) {
          flush();
        }
      });
      block.addEventListener('click', function (e) {
        var removeBtn = e.target.closest('[data-detail-remove]');
        if (removeBtn) {
          var deleted = removeBtn.closest('[data-detail-row]');
          var removedAt = Array.prototype.indexOf.call(rows.children, deleted);
          var next = deleted.nextElementSibling || deleted.previousElementSibling;
          deleted.remove();
          refreshAddState(block);
          flush();
          offerUndo(deleted, removedAt);
          if (next) next.querySelector('[data-detail-label-input]').focus();
          else if (addBtn) addBtn.focus();
          return;
        }
        if (e.target.closest('[data-detail-add]')) {
          if (rows.children.length >= LIMITS.rows) return;
          var row = newDetailRow();
          rows.appendChild(row);
          refreshAddState(block);
          attachCounters(row);
          row.querySelector('[data-detail-label-input]').focus();
        }
      });
      return function (save) {
        clearUndo();
        regrowDetails(block);
        if (save) flush();
      };
    }

    return {
      rows: detailRows,
      createRow: newDetailRow,
      bind: bindDetailBlock,
      regrow: regrowDetails,
    };
  }

  (window.Texere = window.Texere || {}).details = { createEditor: createEditor };
})();
