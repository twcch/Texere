/* 只在目前可見書列中抽選，保留書卡原本的閱讀權限、篩選與返回網址。 */
(function () {
  'use strict';
  var ticket = document.getElementById('reading-ticket');
  var open = document.querySelector('[data-ticket-open]');
  if (!ticket || !open || typeof ticket.showModal !== 'function') return;
  var source = document.getElementById(ticket.dataset.ticketSource);
  if (!source) return;
  var cards = Array.from(source.querySelectorAll('.public-book'));
  if (!cards.length) return;
  var redraw = ticket.querySelector('[data-ticket-redraw]');
  var work = ticket.querySelector('[data-ticket-work]');
  var selection = ticket.querySelector('.ticket-selection');
  var remaining = [];
  var previous;

  function pick() {
    // 同一輪不重複，換輪後第一本也不會與上一本相同。
    if (!remaining.length) {
      remaining = cards.slice();
      for (var i = remaining.length - 1; i > 0; --i) {
        var j = Math.floor(Math.random() * (i + 1));
        var card = remaining[i];
        remaining[i] = remaining[j];
        remaining[j] = card;
      }
      if (remaining.length > 1 && remaining[remaining.length - 1] === previous) {
        remaining.unshift(remaining.pop());
      }
    }
    previous = remaining.pop();
    return previous;
  }

  function draw() {
    var book = pick();
    // 一次替換完整的票面；換書會重新蓋章，焦點仍留在原按鈕。
    var content = work.content.cloneNode(true);
    var cover = book.querySelector('.book-cover').cloneNode(true);
    var title = book.querySelector('.book-card-title-link');
    var link = content.querySelector('[data-ticket-title]');
    var description = content.querySelector('.ticket-description');
    var blurb = book.querySelector('.card-body');
    var image = cover.querySelector('img');
    image.sizes = '132px';
    image.loading = 'eager';
    content.querySelector('.ticket-cover').prepend(cover);
    link.href = title.href;
    link.textContent = title.textContent;
    content.querySelector('[data-ticket-author]').textContent = book.querySelector('.book-card-author').textContent;
    content.querySelector('[data-ticket-genre]').textContent = book.querySelector('.card-kicker').textContent;
    content.querySelector('[data-ticket-state]').textContent = book.querySelector('.book-card-state').textContent;
    var stats = book.querySelectorAll('.book-card-stat-row > span');
    var list = content.querySelector('.ticket-stats');
    stats.forEach(function (item) { list.append(item.cloneNode(true)); });
    description.textContent = blurb ? blurb.textContent : book.dataset.ticketBlurb || '';
    description.hidden = !description.textContent;
    ticket.querySelector('[data-ticket-read]').href = book.querySelector('.book-card-read').href;
    selection.replaceChildren(content);
    selection.scrollTop = 0;
  }

  redraw.hidden = cards.length === 1;
  redraw.addEventListener('click', draw);
  open.addEventListener('click', function () {
    draw();
    ticket.showModal();
  });
  ticket.addEventListener('click', function (event) {
    if (event.target !== ticket) return;
    var box = ticket.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) {
      ticket.close();
    }
  });
  open.hidden = false;
})();
