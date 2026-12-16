(function () {
  'use strict';

  if (window.__texereAdvertising) return;
  window.__texereAdvertising = true;
  var script = document.currentScript;
  var publisher = script && script.getAttribute('data-ad-publisher');
  var nonce = script && script.nonce;

  function start() {
    var records = Array.from(document.querySelectorAll('[data-ad-slot]')).map(function (slot) {
      return { slot: slot, unit: slot.querySelector('[data-ad-unit]'), requested: false };
    }).filter(function (record) { return record.unit; });
    if (!records.length) return;

    var ready = false;
    var failed = false;
    var intersection;
    var resize;
    var mutations;
    var loaderTimer;

    function collapse(record) {
      if (record.slot.hidden) return;
      record.slot.hidden = true;
      if (intersection) intersection.unobserve(record.slot);
      if (resize) resize.unobserve(record.slot);
    }

    function syncStatus(record) {
      if (record.unit.getAttribute('data-ad-status') === 'unfilled') collapse(record);
    }

    function visible(record) {
      if (record.slot.hidden || !record.slot.getClientRects().length) return false;
      var unitStyle = window.getComputedStyle(record.unit);
      var slotStyle = window.getComputedStyle(record.slot);
      if (unitStyle.display === 'none' || unitStyle.visibility === 'hidden' || unitStyle.visibility === 'collapse' || slotStyle.display === 'none' || slotStyle.visibility === 'hidden') return false;
      var unitBounds = record.unit.getBoundingClientRect();
      var bounds = record.slot.getBoundingClientRect();
      return unitBounds.width > 0 && bounds.bottom > 0 && bounds.top < window.innerHeight && bounds.right > 0 && bounds.left < window.innerWidth;
    }

    function fits(record) {
      var match = (record.unit.getAttribute('style') || '').match(/(?:^|;)\s*width\s*:\s*(\d+(?:\.\d+)?)px\s*(?:;|$)/i);
      if (!match) return true;
      var parent = record.slot.parentElement;
      var available = parent ? parent.clientWidth : record.slot.getBoundingClientRect().width;
      var padding = window.getComputedStyle(record.slot);
      available -= (parseFloat(padding.paddingLeft) || 0) + (parseFloat(padding.paddingRight) || 0);
      if (parent) {
        var parentPadding = window.getComputedStyle(parent);
        available -= (parseFloat(parentPadding.paddingLeft) || 0) + (parseFloat(parentPadding.paddingRight) || 0);
      }
      return available >= Number(match[1]);
    }

    function request(record) {
      syncStatus(record);
      if (failed || record.slot.hidden) return;
      if (!fits(record)) { record.slot.classList.add('ad-slot--size-unavailable'); return; }
      record.slot.classList.remove('ad-slot--size-unavailable');
      if (record.requested || !ready || !visible(record)) return;
      record.requested = true;
      if (intersection) intersection.unobserve(record.slot);
      if (resize) resize.unobserve(record.slot);
      if (record.unit.dataset.adRequested === 'true' || record.unit.hasAttribute('data-adsbygoogle-status')) return;
      record.unit.dataset.adRequested = 'true';
      // Google fills the first eligible ins; pending and hidden units have no adsbygoogle class.
      record.unit.classList.add('adsbygoogle');
      try {
        (window.adsbygoogle = window.adsbygoogle || []).push({});
        syncStatus(record);
      } catch (_) {
        record.unit.classList.remove('adsbygoogle');
        collapse(record);
      }
    }

    function scan() { records.forEach(request); }

    function fail() {
      if (failed) return;
      failed = true;
      window.clearTimeout(loaderTimer);
      records.forEach(function (record) {
        if (record.unit.getAttribute('data-ad-status') !== 'filled') collapse(record);
      });
      if (intersection) intersection.disconnect();
      if (resize) resize.disconnect();
      if (mutations) mutations.disconnect();
    }

    if (!/^ca-pub-\d{16}$/.test(publisher || '')) { fail(); return; }
    if (window.IntersectionObserver) {
      intersection = new window.IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            var record = records.find(function (item) { return item.slot === entry.target; });
            if (record) request(record);
          }
        });
      }, { rootMargin: '0px', threshold: 0 });
      records.forEach(function (record) { intersection.observe(record.slot); });
    } else {
      window.addEventListener('scroll', scan, { passive: true });
    }
    if (window.ResizeObserver) {
      resize = new window.ResizeObserver(scan);
      records.forEach(function (record) {
        resize.observe(record.slot);
        if (record.slot.parentElement) resize.observe(record.slot.parentElement);
      });
    }
    if (window.MutationObserver) {
      mutations = new window.MutationObserver(function () { records.forEach(syncStatus); });
      records.forEach(function (record) {
        mutations.observe(record.unit, { attributes: true, attributeFilter: ['data-ad-status'] });
      });
    }
    window.addEventListener('resize', scan, { passive: true });
    window.addEventListener('pageshow', scan);
    scan();

    var loader = document.createElement('script');
    loader.id = 'adsense-loader';
    loader.async = true;
    loader.crossOrigin = 'anonymous';
    if (nonce) loader.nonce = nonce;
    loader.src = 'https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=' + publisher;
    loader.addEventListener('load', function () {
      if (failed) return;
      window.clearTimeout(loaderTimer);
      ready = true;
      scan();
    }, { once: true });
    loader.addEventListener('error', fail, { once: true });
    loaderTimer = window.setTimeout(fail, 15000);
    document.head.appendChild(loader);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();
