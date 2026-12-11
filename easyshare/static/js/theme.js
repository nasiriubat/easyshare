// Applied before first paint so the page never flashes the wrong theme.
(function () {
  var root = document.documentElement;
  root.classList.add("js");
  if (root.getAttribute("data-theme-pref") !== "system") return;
  var query = window.matchMedia("(prefers-color-scheme: dark)");
  function apply() { root.setAttribute("data-bs-theme", query.matches ? "dark" : "light"); }
  apply();
  query.addEventListener("change", apply);
})();
