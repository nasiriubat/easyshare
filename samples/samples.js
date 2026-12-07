// Samples only: the screen button in the top bar switches light and dark, and remembers it.
(function () {
  "use strict";
  var root = document.documentElement;
  var saved = null;
  try { saved = localStorage.getItem("sample-theme"); } catch (e) { /* private mode */ }
  if (saved) root.setAttribute("data-bs-theme", saved);
  var button = document.querySelector("[data-sample-theme]");
  if (!button) return;
  button.addEventListener("click", function () {
    var next = root.getAttribute("data-bs-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-bs-theme", next);
    try { localStorage.setItem("sample-theme", next); } catch (e) { /* private mode */ }
  });
})();
