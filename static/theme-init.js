/* Runs in <head> before first paint: light unless dark was picked in the app; ignores the browser's own dark mode.
   A file rather than an inline <script>, so the Content-Security-Policy (deploy/Caddyfile) needs no 'unsafe-inline'. */
try {
  var q = new URLSearchParams(location.search).get("theme");  /* /?theme=lagoon switches and remembers */
  if (q && /^(light|dark|lagoon|lagoon-night)$/.test(q)) localStorage.setItem("fs-theme", q);
  var t = localStorage.getItem("fs-theme") || "light";
  document.documentElement.dataset.theme = /^(light|dark|lagoon|lagoon-night)$/.test(t) ? t : "light";
} catch (e) { document.documentElement.dataset.theme = "light"; }
