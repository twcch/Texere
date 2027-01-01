/* 沿用最近更新書列的前四本和授權連結，沒有 JS 時仍可閱讀第一本。 */
(() => {
  'use strict';
  const stage = document.querySelector('.home-feature');
  const books = Array.from(document.querySelectorAll('#home-updated .public-book')).slice(0, 4);
  if (!stage || books.length < 2) return;

  const stops = stage.querySelector('.feature-stops');
  const cover = stage.querySelector('.home-feature-cover');
  const title = stage.querySelector('#home-feature-title a');
  const byline = stage.querySelector('.feature-author');
  const blurb = stage.querySelector('.feature-blurb');
  const read = stage.querySelector('.btn-primary');
  let current = 0;

  function show(index) {
    if (index === current) return;
    const book = books[index];
    const link = book.querySelector('.book-card-title-link');
    cover.href = title.href = link.href;
    cover.setAttribute('aria-label', link.textContent);
    cover.replaceChildren(book.querySelector('.book-cover').cloneNode(true));
    title.textContent = link.textContent;
    byline.textContent = book.querySelector('.book-card-author').textContent +
      ' · ' + book.querySelector('.card-kicker').textContent;
    blurb.textContent = book.dataset.ticketBlurb || '';
    blurb.hidden = !blurb.textContent;
    read.href = book.querySelector('.book-card-read').href;
    stops.children[current].setAttribute('aria-pressed', 'false');
    stops.children[index].setAttribute('aria-pressed', 'true');
    stage.dataset.stop = String(index + 1);
    current = index;
  }

  books.forEach((book, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.title = book.querySelector('.book-card-title-link').textContent;
    button.setAttribute('aria-label', button.title);
    button.setAttribute('aria-pressed', String(index === current));
    button.setAttribute('aria-controls', 'home-feature-title');
    // 保留書列圖片的 srcset 與 sizes，讓瀏覽器重用既有解析度的檔案。
    const thumb = book.querySelector('.cover-art').cloneNode();
    thumb.removeAttribute('class');
    thumb.loading = 'lazy';
    button.append(thumb);
    button.addEventListener('click', () => show(index));
    button.addEventListener('keydown', event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const step = event.key === 'ArrowLeft' ? -1 : 1;
      const next = (index + step + books.length) % books.length;
      stops.children[next].focus({preventScroll: true});
      show(next);
    });
    stops.append(button);
  });
  stops.hidden = false;
})();
