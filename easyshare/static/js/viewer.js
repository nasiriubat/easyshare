// Keeps the content lease alive while the viewer is open, so long sessions do not
// reload. The frame never talks to this page; nothing is sent into it.
(function () {
  "use strict";
  var frame = document.querySelector("iframe[data-renew-url]");
  if (!frame) return;
  var expired = document.querySelector(".viewer-expired");
  var timer = setInterval(renew, 120000);

  function stop() {
    clearInterval(timer);
    frame.remove();
    if (expired) { expired.hidden = false; expired.focus(); }
  }

  function renew() {
    fetch(frame.getAttribute("data-renew-url"), {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": frame.getAttribute("data-csrf") }
    }).then(function (response) { if (!response.ok) stop(); }).catch(function () { /* offline: retry next tick */ });
  }

  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) renew();
  });

  // Watermark: repeated text laid over the frame by this page. The content runs in a
  // sandbox and cannot reach or remove it. It deters casual sharing; it is not copy protection.
  var mark = document.querySelector("[data-watermark]");
  if (mark) {
    var text = mark.getAttribute("data-watermark");
    for (var i = 0; i < 60; i++) {
      var tile = document.createElement("span");
      tile.textContent = text;
      mark.appendChild(tile);
    }
  }

  // Focus hides the toolbar; fullscreen is requested on the stage, which contains the
  // frame and the watermark, so the watermark stays visible.
  var stage = document.querySelector("[data-viewer-stage]");
  var focusButton = document.querySelector("[data-viewer-focus]");
  var exitButton = document.querySelector("[data-viewer-exit]");
  var fullButton = document.querySelector("[data-viewer-fullscreen]");
  function setFocus(on) {
    document.body.classList.toggle("viewer-focus", on);
    if (exitButton) exitButton.hidden = !on;
    if (focusButton) focusButton.setAttribute("aria-pressed", on ? "true" : "false");
    if (on && exitButton) exitButton.focus();
  }
  if (focusButton) focusButton.addEventListener("click", function () { setFocus(true); });
  if (exitButton) exitButton.addEventListener("click", function () {
    if (document.fullscreenElement) document.exitFullscreen();
    setFocus(false);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && document.body.classList.contains("viewer-focus") && !document.fullscreenElement) setFocus(false);
  });
  if (fullButton && stage && stage.requestFullscreen) {
    fullButton.hidden = false;
    fullButton.addEventListener("click", function () {
      stage.requestFullscreen().then(function () { setFocus(true); }).catch(function () { setFocus(true); });
    });
    document.addEventListener("fullscreenchange", function () { if (!document.fullscreenElement) setFocus(false); });
  }
})();
