/* 工作台共用：可見標籤，以及鍵盤／單點可操作的排序。 */
(function () {
  'use strict';
  var unique = 0;
  function bindLabels(form, prefix) {
    form.querySelectorAll('.field').forEach(function (group) {
      var label = group.querySelector('label');
      var input = group.querySelector('[data-field]');
      if (!label || !input) return;
      input.id = prefix + '-' + input.dataset.field;
      label.htmlFor = input.id;
    });
  }

  function bindOrder(list, selector, save, options) {
    if (!list) return;
    var busy = false;
    var bar = document.createElement('div');
    bar.className = 'workspace-order-controls';
    var label = document.createElement('label');
    var select = document.createElement('select');
    select.id = 'workspace-order-' + (++unique);
    select.className = 'input';
    label.htmlFor = select.id;
    label.textContent = options.label;
    var up = document.createElement('button'), down = document.createElement('button');
    up.type = down.type = 'button';
    up.className = down.className = 'btn btn-secondary';
    up.textContent = options.up; down.textContent = options.down;
    var status = document.createElement('p');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    bar.appendChild(label); bar.appendChild(select); bar.appendChild(up); bar.appendChild(down); bar.appendChild(status);
    list.parentNode.insertBefore(bar, list);
    function items() { return Array.prototype.slice.call(list.querySelectorAll(selector)); }
    function refresh() {
      var current = select.value;
      select.textContent = '';
      items().forEach(function (item) {
        var option = document.createElement('option');
        option.value = options.id(item);
        option.textContent = options.name(item);
        select.appendChild(option);
      });
      if (items().some(function (item) { return String(options.id(item)) === current; })) select.value = current;
      var index = select.selectedIndex;
      select.disabled = busy || !items().length;
      // 保留焦點在原按鈕；邊界使用 aria-disabled，讓鍵盤仍能讀取完成訊息。
      up.setAttribute('aria-disabled', String(busy || index <= 0));
      down.setAttribute('aria-disabled', String(busy || index < 0 || index >= items().length - 1));
      bar.hidden = !items().length;
    }
    function submit(before) {
      if (busy) return;
      busy = true; status.textContent = options.saving; refresh();
      return Promise.resolve().then(function () { return save(items(), before); }).then(function () {
        status.textContent = options.saved;
      }).catch(function (error) {
        before.forEach(function (item) { if (item.parentNode === list) list.appendChild(item); });
        status.textContent = options.failed;
        options.error(error);
      }).finally(function () { busy = false; refresh(); });
    }
    function move(delta) {
      if (busy) return;
      var before = items(), index = select.selectedIndex, next = index + delta;
      if (index < 0 || next < 0 || next >= before.length) return;
      list.insertBefore(before[index], delta < 0 ? before[next] : before[next].nextSibling);
      submit(before);
    }
    up.addEventListener('click', function () { move(-1); });
    down.addEventListener('click', function () { move(1); });
    select.addEventListener('change', refresh);
    window.makeSortable(list, selector, submit, { disabled: function () { return busy; } });
    new MutationObserver(function () { if (!busy) refresh(); }).observe(list, { childList: true, subtree: true, characterData: true });
    refresh();
    return { refresh: refresh };
  }
  window.Texere = window.Texere || {};
  window.Texere.studioAccessibility = { bindLabels: bindLabels, bindOrder: bindOrder };
})();
