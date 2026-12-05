/* Keyboard shortcuts (listed in the "?" dialog in base.html).
   /  search on this page · N  the page's main button · G then H/L/K/B/C  go to a page · ?  the list.
   Never while typing in a field, and never with Ctrl/Alt/Meta (Ctrl+B is the sidebar, in base.html). */
(function () {
  var dlg = document.getElementById('gt-keys');
  if (!dlg) return;
  // G + key opens the sidebar page with this path; a page the role cannot see is not in the sidebar.
  var PATHS = { h: '/', l: '/farm/activities/', k: '/pos/', b: '/farm/expenses/', c: '/peta/' };
  var GO = {};
  dlg.querySelectorAll('[data-go]').forEach(function (row) {
    var key = row.getAttribute('data-go');
    var inNav = document.querySelector('.app-sidebar a[href="' + PATHS[key] + '"]');
    if (!inNav) { row.hidden = true; return; }
    row.querySelector('dd').textContent = inNav.textContent.trim();
    GO[key] = PATHS[key];
  });

  function open() { if (!dlg.open) dlg.showModal(); }
  window.gtShortcuts = open;
  dlg.addEventListener('click', function (e) { if (e.target === dlg) dlg.close(); });  // backdrop

  function typing(el) {
    if (!el) return false;
    if (el.isContentEditable) return true;
    var t = el.tagName;
    return t === 'INPUT' || t === 'TEXTAREA' || t === 'SELECT';
  }
  function visible(el) { return el && el.offsetParent !== null; }
  function first(sel) {
    var all = document.querySelectorAll(sel);
    for (var i = 0; i < all.length; i++) if (visible(all[i])) return all[i];
    return null;
  }

  var pendingG = 0;
  document.addEventListener('keydown', function (e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || typing(e.target)) return;
    if (document.querySelector('dialog[open]:not(#gt-keys)')) return;  // another dialog owns the keys
    var k = e.key;
    if (pendingG && Date.now() - pendingG < 1200) {
      pendingG = 0;
      var href = GO[k.toLowerCase()];
      if (href) { e.preventDefault(); location.href = href; }
      return;
    }
    pendingG = 0;
    if (k === '?') { e.preventDefault(); dlg.open ? dlg.close() : open(); return; }
    if (dlg.open) return;
    if (k === '/') {
      var s = first('.app-main input[type=search], .app-main input[name=q]');
      if (s) { e.preventDefault(); s.focus(); s.select && s.select(); }
      return;
    }
    if (k === 'n' || k === 'N') {
      var b = first('.app-main .gt-pagehead__actions .gt-btn--primary');
      if (b) { e.preventDefault(); b.focus(); b.click(); }
      return;
    }
    if (k === 'g' || k === 'G') { pendingG = Date.now(); }
  });
})();

/* Unsaved changes: leaving a page with a typed-in POST form asks first.
   Only visible forms count (a closed sheet does not), and a submit never asks. */
(function () {
  var leaving = false;
  var dirty = [];
  function guarded(f) { return f && (f.method || '').toLowerCase() === 'post' && !f.hasAttribute('data-no-guard') && f.closest('.app-main'); }
  function mark(e) {
    var el = e.target, f = el && el.form;
    if (!e.isTrusted || !guarded(f) || el.type === 'search' || el.type === 'hidden') return;
    if (dirty.indexOf(f) < 0) dirty.push(f);
  }
  document.addEventListener('input', mark, true);
  document.addEventListener('change', mark, true);
  // Last in line (window, bubbling): a submit that confirm.js or a handler cancelled is not a leave.
  window.addEventListener('submit', function (e) { if (!e.defaultPrevented) leaving = true; });
  var nativeSubmit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () { leaving = true; return nativeSubmit.apply(this, arguments); };
  document.addEventListener('reset', function (e) { dirty = dirty.filter(function (f) { return f !== e.target; }); }, true);
  window.addEventListener('pageshow', function () { leaving = false; dirty = []; });
  window.addEventListener('beforeunload', function (e) {
    if (leaving) return;
    var open = dirty.filter(function (f) { return f.isConnected && f.offsetParent !== null; });
    if (!open.length) return;
    e.preventDefault();
    e.returnValue = '';
    // Staying on the page: the top progress bar started by the click stops again.
    setTimeout(function () { window.gtProgress && window.gtProgress.stop(); }, 500);
  });
})();
