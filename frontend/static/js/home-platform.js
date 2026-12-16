/* 書列與橫幅可用原生捲動；按鈕只在有 JS 時漸進增強。 */
(function () {
  document.querySelectorAll('[data-home-rail]').forEach(function (section) {
    var track = section.querySelector('[data-rail-track]');
    var controls = section.querySelector('[data-rail-controls]');
    if (!track || !controls) return;
    var previous = controls.querySelector('[data-rail-prev]');
    var next = controls.querySelector('[data-rail-next]');
    if (!previous || !next) return;
    function sync() {
      var end = Math.max(0, track.scrollWidth - track.clientWidth);
      controls.hidden = end < 2;
      previous.disabled = track.scrollLeft <= 2;
      next.disabled = track.scrollLeft >= end - 2;
    }
    function move(direction) {
      var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      track.scrollBy({left: direction * track.clientWidth, behavior: reduce ? 'auto' : 'smooth'});
    }
    previous.addEventListener('click', function () { move(-1); });
    next.addEventListener('click', function () { move(1); });
    track.addEventListener('scroll', sync, {passive: true});
    window.addEventListener('resize', sync);
    sync();
  });
})();
