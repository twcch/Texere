/* 全站共用互動：點數不足提示、回到頂部與導覽選單。 */
  (function () {
    var dialog = document.getElementById('insufficient-dialog');
    if (!dialog) return;
    var source = null;
    function close() {
      dialog.hidden = true;
      if (source && source.isConnected !== false) source.focus();
      source = null;
    }
    function actions() {
      return Array.prototype.slice.call(dialog.querySelectorAll('button:not([disabled]), a[href]'));
    }
    dialog.addEventListener('click', function (e) {
      if (e.target === dialog || e.target.hasAttribute('data-dialog-close')) close();
    });
    dialog.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
      if (e.key !== 'Tab') return;
      e.stopPropagation(); // 其他對話框可能仍在背景，不能接管此層焦點。
      var controls = actions(), first = controls[0], last = controls[controls.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    });
    window.showInsufficientDialog = function (balance) {
      var body = document.getElementById('insufficient-dialog-body');
      body.textContent = body.dataset.template.replace(/\{balance\}/g, function () {
        return Number(balance).toLocaleString();
      });
      if (dialog.hidden) source = document.activeElement;
      dialog.hidden = false;
      var first = actions()[0];
      if (first) first.focus();
    };
  })();

  /* 回到頂部：捲離首屏才出現；rAF 節流，捲動時不做多餘的版面計算 */
  (function () {
    var btn = document.querySelector('[data-back-to-top]');
    if (!btn) return;
    var SHOW_AFTER = 400;
    var ticking = false;

    // 伺服器端先給 hidden，沒有 JS 就不會出現一顆按不動的按鈕；
    // JS 接手後改用 class 控制，才跑得出淡入淡出
    btn.hidden = false;

    function sync() {
      ticking = false;
      var visible = window.pageYOffset > SHOW_AFTER;
      btn.classList.toggle('is-visible', visible);
      btn.tabIndex = visible ? 0 : -1;
      btn.setAttribute('aria-hidden', String(!visible));
    }
    window.addEventListener('scroll', function () {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(sync);
    }, { passive: true });

    btn.addEventListener('click', function () {
      var reduce = window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      window.scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' });
    });
    sync();   // 重整後停在半途時也要正確顯示
  })();

  /* 展開搜尋後聚焦，離開或 Escape 即收合。 */
  (function () {
    var search = document.querySelector('[data-nav-search-disclosure]');
    if (!search) return;
    var trigger = search.querySelector('summary');
    var input = search.querySelector('input[type="search"]');
    function close(restoreFocus) {
      search.open = false;
      if (restoreFocus) trigger.focus();
    }
    search.addEventListener('toggle', function () {
      if (search.open) input.focus();
    });
    search.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && search.open) {
        event.preventDefault(); event.stopPropagation(); close(true);
      }
    });
    search.addEventListener('focusout', function () {
      setTimeout(function () {
        if (!search.contains(document.activeElement)) close(false);
      }, 0);
    });
    document.addEventListener('click', function (event) {
      if (!search.contains(event.target)) close(false);
    });
  })();

  (function () {
    var menu = document.querySelector('[data-nav-menu]');
    if (!menu) return;
    var trigger = menu.querySelector('[data-nav-menu-trigger]');
    var panel = menu.querySelector('[data-nav-menu-panel]');
    function setOpen(open) {
      menu.open = open;
      panel.hidden = !open;
      menu.dataset.open = open ? 'true' : 'false';
      trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
    trigger.addEventListener('click', function (e) {
      e.preventDefault(); // JS 接管 details，未啟用 JS 時仍可用原生 summary 展開。
      setOpen(panel.hidden);
    });
    document.addEventListener('click', function (e) {
      if (!menu.contains(e.target)) setOpen(false);
    });
    menu.addEventListener('focusout', function () {
      setTimeout(function () {
        if (!menu.contains(document.activeElement)) setOpen(false);
      }, 0);
    });
    menu.addEventListener('keydown', function (e) {
      // 先關閉內層帳號選單，避免 Escape 同時收合手機導覽，焦點落在隱藏區域。
      if (e.key === 'Escape' && !panel.hidden) {
        e.preventDefault(); e.stopPropagation(); setOpen(false); trigger.focus();
      }
      if (e.target === trigger && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
        e.preventDefault(); setOpen(true);
        var items = Array.prototype.filter.call(panel.querySelectorAll('a[href], button:not([disabled])'), function (item) {
          return item.getClientRects().length > 0;
        });
        var item = e.key === 'ArrowUp' ? items[items.length - 1] : items[0];
        if (item) item.focus();
      }
    });
    setOpen(false);
  })();

  /* 手機上把同一顆寫作助手按鈕放進頁首，保留對話、按鈕狀態和焦點。
     工作台另有儲存狀態列，按鈕留在該列。 */
  (function () {
    var launcher = document.querySelector('[data-chat-launcher]');
    if (!launcher || !window.matchMedia || document.querySelector('.workspace-savebar')) return;
    var search = document.querySelector('[data-nav-search-disclosure]');
    var panel = document.querySelector('[data-chat-panel]');
    if (!search || !panel) return;
    var narrow = window.matchMedia('(max-width: 760px)');
    function placeLauncher() {
      var focused = document.activeElement === launcher;
      if (narrow.matches) search.after(launcher);
      else panel.before(launcher);
      if (focused) launcher.focus({preventScroll: true});
    }
    if (narrow.matches) placeLauncher();
    if (narrow.addEventListener) narrow.addEventListener('change', placeLauncher);
    else if (narrow.addListener) narrow.addListener(placeLauncher);
  })();

  /* 手機導覽漸進增強：沒有 JS 時仍可直接使用所有連結。 */
  (function () {
    var trigger = document.querySelector('[data-nav-toggle]');
    if (!trigger) return;
    var nav = trigger.closest('nav');
    var links = nav.querySelector('[data-nav-links]');
    function setOpen(open) {
      nav.dataset.expanded = String(open);
      trigger.setAttribute('aria-expanded', String(open));
    }
    nav.dataset.enhanced = 'true';
    trigger.hidden = false;
    setOpen(false);
    trigger.addEventListener('click', function () {
      var open = nav.dataset.expanded !== 'true';
      setOpen(open);
      // 連結在按鈕之前。鍵盤開啟選單後，從第一個目的地開始導覽。
      if (open) links.querySelector('a[href]').focus({preventScroll: true});
    });
    nav.addEventListener('click', function (event) {
      if (event.target.closest('[data-nav-search-disclosure], [data-nav-menu], [data-theme-control], [data-chat-launcher]')) setOpen(false);
    });
    nav.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && nav.dataset.expanded === 'true') {
        setOpen(false); trigger.focus();
      }
    });
    document.addEventListener('click', function (event) {
      if (!nav.contains(event.target)) setOpen(false);
    });
    nav.addEventListener('focusout', function () {
      setTimeout(function () {
        if (!nav.contains(document.activeElement)) setOpen(false);
      }, 0);
    });
    // 選擇目的地後收合手機導覽。
    links.addEventListener('click', function (event) {
      if (event.target.closest('a')) setOpen(false);
    });
  })();
