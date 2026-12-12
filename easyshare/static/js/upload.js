// Upload page: keeps a queue of chosen files, sends them one at a time and shows what
// happened to each. Without this script the form still works as a normal upload.
(function () {
  "use strict";
  var form = document.querySelector("[data-upload-form]");
  var queue = document.querySelector("[data-upload-queue]");
  if (!form || !queue || !window.FormData || !window.XMLHttpRequest) return;

  var zone = form.querySelector("[data-upload-zone]");
  var input = zone.querySelector("input[type=file]");
  var submit = form.querySelector("[data-upload-submit]");
  var list = queue.querySelector("[data-upload-list]");
  var template = queue.querySelector("[data-upload-row]");
  var count = queue.querySelector("[data-upload-count]");
  var status = queue.querySelector("[data-upload-status]");
  var allFiles = queue.querySelector("[data-upload-all]");
  var maxBytes = Number(queue.getAttribute("data-max-bytes")) || 0;
  var items = [];
  var busy = false;

  function text(key) { return queue.getAttribute("data-t-" + key) || ""; }

  function size(bytes) {
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1048576) return (bytes / 1024).toFixed(bytes < 10240 ? 1 : 0) + " KB";
    return (bytes / 1048576).toFixed(1) + " MB";
  }

  function setState(item, state, note) {
    item.state = state;
    var badge = item.row.querySelector("[data-row-state]");
    badge.textContent = text(state);
    // Quiet text for the normal steps; a badge only when something failed.
    badge.className = state === "failed" ? "badge badge-status badge-status-suspended" : "text-secondary small";
    if (note !== undefined) item.row.querySelector("[data-row-note]").textContent = note;
    item.row.classList.toggle("ok", state === "done");
    item.row.classList.toggle("failed", state === "failed");
    // A bar that fills while bytes go out, then moves on its own while the server checks the file.
    var bar = item.row.querySelector("[data-row-progress]");
    bar.hidden = state !== "uploading" && state !== "processing";
    if (state === "processing") bar.removeAttribute("value");
  }

  function refresh() {
    queue.hidden = !list.children.length;
    var waiting = items.filter(function (item) { return item.state === "ready"; }).length;
    count.textContent = items.length ? String(items.length) : "";
    submit.disabled = busy;
    return waiting;
  }

  function add(files) {
    if (!items.length) list.textContent = "";  // drop results left by an earlier page load
    Array.prototype.forEach.call(files, function (file) {
      var known = items.some(function (item) { return item.file.name === file.name && item.file.size === file.size && item.state === "ready"; });
      if (known) return;
      var row = template.content.firstElementChild.cloneNode(true);
      var item = { file: file, row: row, state: "ready" };
      row.querySelector("[data-row-name]").textContent = file.name;
      var remove = row.querySelector("[data-row-remove]");
      remove.setAttribute("aria-label", text("remove") + ": " + file.name);
      remove.addEventListener("click", function () {
        if (busy) return;
        items.splice(items.indexOf(item), 1);
        row.remove();
        refresh();
      });
      list.appendChild(row);
      items.push(item);
      if (maxBytes && file.size > maxBytes) setState(item, "failed", text("too-large"));
      else setState(item, "ready", size(file.size));
    });
    refresh();
  }

  input.removeAttribute("required");
  input.addEventListener("change", function () { add(input.files); input.value = ""; });
  ["dragenter", "dragover"].forEach(function (name) {
    zone.addEventListener(name, function (event) { event.preventDefault(); zone.classList.add("dragging"); });
  });
  ["dragleave", "drop"].forEach(function (name) {
    zone.addEventListener(name, function (event) { event.preventDefault(); zone.classList.remove("dragging"); });
  });
  zone.addEventListener("drop", function (event) {
    if (event.dataTransfer && event.dataTransfer.files.length) add(event.dataTransfer.files);
  });

  function send(item, single, done) {
    var data = new FormData();
    ["csrf_token", "folder_id", "tags", "description", "entry_path"].forEach(function (name) {
      var field = form.elements[name];
      if (field) data.append(name, field.value);
    });
    var confirmPublic = form.elements.confirm_public;
    if (confirmPublic && confirmPublic.checked) data.append("confirm_public", "1");
    if (single) data.append("name", form.elements.name.value);
    data.append("files", item.file, item.file.name);

    var progress = item.row.querySelector("[data-row-progress]");
    var request = new XMLHttpRequest();
    request.open("POST", form.getAttribute("action") || window.location.href);
    request.setRequestHeader("X-Requested-With", "fetch");
    request.upload.addEventListener("progress", function (event) {
      if (!event.lengthComputable) return;
      var percent = Math.round(event.loaded * 100 / event.total);
      progress.value = percent;
      item.row.querySelector("[data-row-state]").textContent = text("uploading") + " " + percent + " %";
      item.row.querySelector("[data-row-note]").textContent = size(event.loaded) + " / " + size(event.total);
    });
    request.upload.addEventListener("load", function () { setState(item, "processing", size(item.file.size)); });
    request.addEventListener("load", function () {
      var result = null;
      try { result = JSON.parse(request.responseText).results[0]; } catch (e) { /* not our answer */ }
      if (request.status === 200 && result && result.ok) {
        setState(item, "done", size(item.file.size) + (result.warnings ? " · " + text("notes") : ""));
        var link = document.createElement("a");
        link.className = "btn btn-outline-secondary btn-sm";
        link.href = result.url;
        link.textContent = text("open");
        var slot = item.row.querySelector("[data-row-action]");
        slot.textContent = "";
        slot.appendChild(link);
        if (result.share_url) {
          // Straight from the upload to the link form.
          var share = document.createElement("a");
          share.className = "btn btn-primary btn-sm ms-2";
          share.href = result.share_url;
          share.textContent = text("share");
          slot.appendChild(share);
        }
        item.url = result.url;
        item.shareUrl = result.share_url;
      } else {
        setState(item, "failed", result && result.error ? result.error : request.status === 413 ? text("too-large") : text("error"));
      }
      done();
    });
    request.addEventListener("error", function () { setState(item, "failed", text("error")); done(); });
    setState(item, "uploading", size(item.file.size));
    request.send(data);
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (busy) return;
    var waiting = items.filter(function (item) { return item.state === "ready"; });
    if (!waiting.length) {
      status.textContent = text("none");
      zone.classList.add("dragging");
      setTimeout(function () { zone.classList.remove("dragging"); }, 800);
      input.focus();
      return;
    }
    busy = true;
    refresh();
    var single = items.length === 1;
    var index = 0;
    (function next() {
      if (index < waiting.length) return send(waiting[index++], single, next);
      busy = false;
      refresh();
      var ok = items.filter(function (item) { return item.state === "done"; });
      var failed = items.filter(function (item) { return item.state === "failed"; }).length;
      status.textContent = text("summary").replace("{done}", ok.length).replace("{failed}", failed);
      allFiles.hidden = false;
      // One file that went through: straight on to sharing it.
      if (single && ok.length === 1) window.location.href = ok[0].shareUrl ? ok[0].shareUrl + "?uploaded=1" : ok[0].url;
    })();
  });
})();
