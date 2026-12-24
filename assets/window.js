/* Tells the server when this page opens and closes (see window_watch.py), so a server
   started from the desktop icon stops after its last window is closed. */
(function () {
  "use strict";
  const id = Date.now().toString(36) + Math.random().toString(36).slice(2);
  const report = (event) => navigator.sendBeacon("/api/window/" + id + "/" + event);
  report("open");
  window.addEventListener("pagehide", () => report("close"));
  // restored by Back/Forward without a reload
  window.addEventListener("pageshow", (e) => { if (e.persisted) report("open"); });
})();
