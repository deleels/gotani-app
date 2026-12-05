/* Mobile shell: swipe the sidebar, no long-press browser menu, in-app photo viewer,
 back links that return where you came from. Plain JS; the sidebar state lives in base.html's shell (Alpine),
 reached through the `gt-nav` window event. */
(function () {
  var touch = window.matchMedia && matchMedia('(hover: none) and (pointer: coarse)').matches;
  var T = function (s) { return (window.gtT || function (x) { return x; })(s); };

  /* ---------- Swipe: right from the left edge opens the sheet, left on the open sheet closes it ---------- */
  var EDGE = 24, MIN = 60, s = null;
  function sheetOpen() { return !!document.querySelector('.app-frame--mobile'); }
  function phone() { return window.innerWidth < 768; }
  document.addEventListener('touchstart', function (e) {
    if (!phone() || e.touches.length !== 1) { s = null; return; }
    var t = e.touches[0], open = sheetOpen();
    var inSheet = open && e.target.closest && e.target.closest('.app-sidebar, .app-scrim');
    if (!open && t.clientX > EDGE) { s = null; return; }
    if (open && !inSheet) { s = null; return; }
    if (e.target.closest && e.target.closest('input, textarea, select, .leaflet-container, .app-table-wrap')) { s = null; return; }
    s = { x: t.clientX, y: t.clientY, open: open, lock: null };
  }, { passive: true });
  document.addEventListener('touchmove', function (e) {
    if (!s || s.lock) return;
    var t = e.touches[0], dx = t.clientX - s.x, dy = t.clientY - s.y;
    if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
    s.lock = Math.abs(dx) > Math.abs(dy) * 1.3 ? 'x' : 'y';  // a vertical scroll is never a swipe
  }, { passive: true });
  document.addEventListener('touchend', function (e) {
    if (!s || s.lock !== 'x') { s = null; return; }
    var dx = e.changedTouches[0].clientX - s.x;
    if (!s.open && dx > MIN) window.dispatchEvent(new CustomEvent('gt-nav', { detail: true }));
    else if (s.open && dx < -MIN) window.dispatchEvent(new CustomEvent('gt-nav', { detail: false }));
    s = null;
  }, { passive: true });

  /* ---------- No long-press "open in new tab / copy link / download image" on touch ---------- */
  if (touch) {
    document.documentElement.classList.add('gt-touch');
    document.addEventListener('contextmenu', function (e) {
      var el = e.target;
      if (!el.closest) return;
      if (el.closest('input, textarea, [contenteditable], .app-photoview')) return;  // paste, save photo
      if (el.closest('a, button, img, label, .gt-nav__item, .gt-card, .gt-row')) e.preventDefault();
    });
  }

  /* ---------- Photo viewer: image links open full screen in the app; back closes it ---------- */
  var IMG = /\.(jpe?g|png|webp|gif|heic|heif|avif)(\?|#|$)/i, viewer = null, pushed = false;
  function build() {
    viewer = document.createElement('div');
    viewer.className = 'app-photoview';
    viewer.hidden = true;
    viewer.setAttribute('role', 'dialog');
    viewer.setAttribute('aria-modal', 'true');
    viewer.setAttribute('aria-label', T('Foto'));
    viewer.innerHTML = '<button type="button" class="app-photoview__close" aria-label="' + T('Tutup foto') + '">' +
      '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button>' +
      '<img class="app-photoview__img" alt="">';
    viewer.addEventListener('click', function (e) { if (e.target === viewer || e.target.closest('.app-photoview__close')) close(); });
    document.body.appendChild(viewer);
  }
  function open(src, alt) {
    if (!viewer) build();
    var img = viewer.querySelector('img');
    img.src = src; img.alt = alt || '';
    viewer.hidden = false;
    document.documentElement.classList.add('app-photoview-open');
    viewer.querySelector('.app-photoview__close').focus();
    try { history.pushState({ gtPhoto: true }, ''); pushed = true; } catch (err) { pushed = false; }
  }
  function hide() {
    if (!viewer || viewer.hidden) return false;
    viewer.hidden = true;
    viewer.querySelector('img').removeAttribute('src');
    document.documentElement.classList.remove('app-photoview-open');
    return true;
  }
  function close() { if (pushed) { pushed = false; history.back(); } else hide(); }
  window.addEventListener('popstate', function () { pushed = false; hide(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && viewer && !viewer.hidden) { e.stopPropagation(); close(); } }, true);
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || a.hasAttribute('download') || a.hasAttribute('data-no-viewer')) return;
    var href = a.getAttribute('href');
    if (!IMG.test(href)) return;
    try { if (new URL(href, location.href).origin !== location.origin) return; } catch (err) { return; }
    e.preventDefault();
    var img = a.querySelector('img');
    open(a.href, img ? img.alt : a.textContent.trim());
  });
  window.gtPhoto = { open: open, close: close };

  /* ---------- Back links (.app-back) return to the page you came from ---------- */
  var FORM = /\/(baru|new|edit|ubah|tambah)\/?$/;
  var KEY = 'gt-back:' + location.pathname, NAV = 'gt-back-nav';
  function store(get, k, v) { try { return get ? sessionStorage.getItem(k) : (v === null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v)); } catch (err) { return null; } }
  var cameBack = store(true, NAV) === '1';
  store(false, NAV, null);
  if (!cameBack && document.referrer) {
    try {
      var ref = new URL(document.referrer);
      if (ref.origin === location.origin && ref.pathname !== location.pathname && !FORM.test(ref.pathname) &&
          ref.pathname.indexOf('/accounts/') !== 0) store(false, KEY, ref.pathname + ref.search);
    } catch (err) { /* ignore */ }
  }
  document.addEventListener('DOMContentLoaded', function () {
    // Every page remembers its own title, so a back link can name the page it now returns to.
    store(false, 'gt-title:' + location.pathname + location.search, (document.title || '').split(' · ')[0]);
    var saved = store(true, KEY), title = saved && store(true, 'gt-title:' + saved);
    document.querySelectorAll('a.app-back').forEach(function (a) {
      if (saved) {
        a.setAttribute('href', saved);
        if (title) {
          var last = Array.prototype.filter.call(a.childNodes, function (n) { return n.nodeType === 3 && n.textContent.trim(); }).pop();
          if (last) last.textContent = ' ' + title;
        }
      }
      a.addEventListener('click', function () { store(false, NAV, '1'); });
    });
  });
  /* ---------- Filter, tab and variable links keep the scroll position ----------
     A link or GET form that only changes this page's query reloads the page; put it back where it was. */
  var SCROLL = 'gt-scroll:' + location.pathname;
  function scroller() { var m = document.querySelector('.gt-main'); return m && m.scrollHeight > m.clientHeight + 1 && getComputedStyle(m).overflowY !== 'visible' ? m : null; }
  function remember(el) {
    // Paging lands at the top of that table; everything else stays exactly where it was.
    if (el && el.closest && el.closest('.app-pager')) { store(false, SCROLL, 'pager'); return; }
    var m = scroller(); store(false, SCROLL, String(m ? m.scrollTop : window.scrollY));
  }
  function samePage(url) { try { var u = new URL(url, location.href); return u.origin === location.origin && u.pathname === location.pathname && u.search !== location.search; } catch (err) { return false; } }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || a.target === '_blank') return;
    if (a.getAttribute('href').charAt(0) !== '#' && samePage(a.href)) remember(a);
  });
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (f && (f.method || 'get').toLowerCase() === 'get' && samePage(f.action || location.href)) remember(f);
  }, true);
  document.addEventListener('change', function (e) {  // selects that submit their form on change
    var f = e.target && e.target.form;
    if (f && (f.method || 'get').toLowerCase() === 'get' && e.target.getAttribute('onchange')) remember(e.target);
  }, true);
  var y = store(true, SCROLL);
  store(false, SCROLL, null);
  if (y !== null) {
    if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
    var restore = function () {
      if (y === 'pager') {
        var card = document.querySelector('.app-pager'); card = card && (card.closest('.gt-card') || card);
        if (card && card.getBoundingClientRect().top < 0) card.scrollIntoView({ block: 'start' });
        return;
      }
      var m = scroller(), v = parseInt(y, 10) || 0; if (m) m.scrollTop = v; else window.scrollTo(0, v);
    };
    document.addEventListener('DOMContentLoaded', function () { restore(); requestAnimationFrame(restore); });
    window.addEventListener('load', restore);
  }
})();
