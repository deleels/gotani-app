/* Registers the service worker and shows "Versi baru tersedia · Muat ulang" when an update waits. */
/* The theme toggle is gone (light only); drop the old saved choice. */
try { localStorage.removeItem("gotani-theme"); } catch (e) {}

/* "Pasang GoTani" card in the sidebar foot: keep the browser's install prompt for it. */
window.addEventListener("beforeinstallprompt", function (e) {
  e.preventDefault();
  window.gtInstallPrompt = e;
  window.dispatchEvent(new CustomEvent("gotani-installable"));
});
window.addEventListener("appinstalled", function () {
  window.gtInstallPrompt = null;
  window.dispatchEvent(new CustomEvent("gotani-installed"));
});

(function () {
  if (!("serviceWorker" in navigator)) return;
  let reloading = false;

  function showBanner(worker) {
    const banner = document.getElementById("sw-update");
    if (!banner) return;
    banner.hidden = false;
    banner.querySelector("button").onclick = function () {
      worker.postMessage({ type: "SKIP_WAITING" });
    };
  }

  navigator.serviceWorker.addEventListener("controllerchange", function () {
    if (reloading) return;
    reloading = true;
    window.location.reload();
  });

  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(function (reg) {
      if (reg.waiting && navigator.serviceWorker.controller) showBanner(reg.waiting);
      reg.addEventListener("updatefound", function () {
        const worker = reg.installing;
        if (!worker) return;
        worker.addEventListener("statechange", function () {
          if (worker.state === "installed" && navigator.serviceWorker.controller) showBanner(worker);
        });
      });
      setInterval(function () { reg.update().catch(function () {}); }, 60 * 60 * 1000);
    }).catch(function () { /* PWA is optional; the app works without it */ });
  });
})();
