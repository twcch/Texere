/* 綴章 — 拖動排序：原生 HTML5 DnD 的垂直清單與書櫃格狀檢視。

   工作台（章節、角色、物件）與我的書櫃共用這一份。事件掛在容器上（事件委派），
   之後動態加進來的項目直接可拖；拖放結束瀏覽器不會補發 click，
   所以項目本身是連結時也不會誤觸導頁。

   makeSortable(container, itemSelector, onDrop, options)
     onDrop(before) 接收拖動開始前的節點順序，供儲存失敗時還原。
     options.disabled() 回傳 true 時暫停拖動（例如前一次排序還在儲存）。
     options.horizontal() 回傳 true 時以卡片左右半部判斷插入位置。
     options.handle  只有從這個選擇器裡按下去才能拖（沒給就是整個項目都能拖）。
                     項目內有按鈕或連結時務必指定，否則按鈕會變得很難按；
                     這種用法要把 draggable="true" 放在握把上而不是整個項目，
                     項目才留得住文字選取（殘影會自動換回整個項目）。 */
(function () {
  'use strict';

  window.makeSortable = function (container, itemSelector, onDrop, options) {
    if (!container) return;
    var handle = (options && options.handle) || null;
    var draggingEl = null;
    var moved = false;
    var before = [];

    container.addEventListener('dragstart', function (e) {
      var item = e.target.closest(itemSelector);
      if (!item) return;
      if (options && options.disabled && options.disabled()) {
        e.preventDefault();
        return;
      }
      // 指定了握把就只認握把：從按鈕或內文按下去的一律不當作拖動
      if (handle && !(e.target.closest(handle) && item.contains(e.target.closest(handle)))) {
        e.preventDefault();
        return;
      }
      draggingEl = item;
      moved = false;
      before = Array.prototype.slice.call(container.querySelectorAll(itemSelector));
      item.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      try { e.dataTransfer.setData('text/plain', ''); } catch (err) { /* 部分瀏覽器要求先 setData */ }
      // draggable 掛在握把上（項目本身才留得住文字選取），殘影要換成整個項目才看得懂
      if (handle && e.dataTransfer.setDragImage) {
        var box = item.getBoundingClientRect();
        e.dataTransfer.setDragImage(item, e.clientX - box.left, e.clientY - box.top);
      }
    });
    container.addEventListener('dragover', function (e) {
      if (!draggingEl) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      var over = e.target.closest(itemSelector);
      if (!over || over === draggingEl) return;
      var rect = over.getBoundingClientRect();
      var insertFirst = options && options.horizontal && options.horizontal()
        ? e.clientX < rect.left + rect.width / 2
        : e.clientY < rect.top + rect.height / 2;
      if ((insertFirst ? over.previousElementSibling : over.nextElementSibling) === draggingEl) return;
      container.insertBefore(draggingEl, insertFirst ? over : over.nextSibling);
      moved = true;
    });
    container.addEventListener('drop', function (e) { if (draggingEl) e.preventDefault(); });
    container.addEventListener('dragend', function () {
      if (!draggingEl) return;
      draggingEl.classList.remove('dragging');
      draggingEl = null;
      if (moved) onDrop(before);
    });
  };
})();
