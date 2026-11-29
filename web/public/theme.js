// Runs before the first paint so a person who chose the light theme never sees a dark flash.
// A separate file, not an inline script: the server's Content-Security-Policy allows only same-origin scripts.
try {
  if (localStorage.getItem("freehands-theme") === "light") document.documentElement.dataset.theme = "light"
} catch (e) {}
