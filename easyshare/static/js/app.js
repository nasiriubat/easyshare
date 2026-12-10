(function () {
  "use strict";

  // Move focus to the error summary so screen readers announce it.
  var summary = document.querySelector("[data-autofocus]");
  if (summary) summary.focus();

  // Confirmation for destructive forms.
  document.addEventListener("submit", function (event) {
    var message = event.target.getAttribute("data-confirm");
    if (message && !window.confirm(message)) event.preventDefault();
  });

  // Filters that apply as soon as they change.
  document.querySelectorAll("[data-autosubmit]").forEach(function (el) {
    el.addEventListener("change", function () { el.form.submit(); });
  });

  // Share form: show only the fields that apply to the chosen access mode.
  document.querySelectorAll("[data-mode-form]").forEach(function (form) {
    function sync() {
      var checked = form.querySelector("input[name=mode]:checked");
      var mode = checked ? checked.value : "";
      var pin = form.querySelector("input[name=pin_strategy]:checked");
      var individual = pin && pin.value === "individual";
      form.querySelectorAll("[data-show-for]").forEach(function (el) {
        var show = el.getAttribute("data-show-for").split(" ").indexOf(mode) !== -1;
        if (show && el.querySelector("#recipients") && mode === "pin" && !individual) show = false;
        el.hidden = !show;
      });
    }
    form.addEventListener("change", sync);
    sync();
  });

  // Bulk actions on the files list.
  document.querySelectorAll("[data-bulk]").forEach(function (form) {
    var items = document.querySelectorAll("[data-bulk-item]");
    var all = document.querySelector("[data-bulk-all]");
    var count = form.querySelector("[data-bulk-count]");
    var action = form.querySelector("[data-bulk-action]");
    var apply = form.querySelector("[data-bulk-apply]");
    var hint = count.textContent;
    function sync() {
      var chosen = Array.prototype.filter.call(items, function (item) { return item.checked; }).length;
      count.textContent = chosen ? count.getAttribute("data-template").replace("{n}", chosen) : hint;
      apply.disabled = !chosen;
      form.querySelectorAll("[data-bulk-for]").forEach(function (el) {
        el.hidden = el.getAttribute("data-bulk-for") !== action.value;
      });
    }
    items.forEach(function (item) { item.addEventListener("change", sync); });
    action.addEventListener("change", sync);
    if (all) all.addEventListener("change", function () {
      items.forEach(function (item) { item.checked = all.checked; });
      sync();
    });
    form.addEventListener("submit", function (event) {
      if (action.value === "trash" && !window.confirm(apply.getAttribute("data-confirm-trash"))) event.preventDefault();
    });
    sync();
  });

  // Tabs: reopen the tab that was last used on this page, or the one named in the address (#links).
  document.querySelectorAll("[data-tabs]").forEach(function (tabs) {
    var key = "tab:" + window.location.pathname;
    function open(name) {
      var button = name && tabs.querySelector('[data-bs-target="#pane-' + name.replace(/[^a-z]/g, "") + '"]');
      if (button && window.bootstrap) window.bootstrap.Tab.getOrCreateInstance(button).show();
    }
    var wanted = window.location.hash.slice(1);
    try { wanted = wanted || sessionStorage.getItem(key); } catch (e) { /* storage unavailable */ }
    open(wanted);
    tabs.addEventListener("shown.bs.tab", function (event) {
      try { sessionStorage.setItem(key, event.target.getAttribute("data-bs-target").replace("#pane-", "")); } catch (e) { /* ignore */ }
    });
  });

  // Toasts: success notes fade away; warnings and errors stay until closed.
  document.querySelectorAll("[data-toast]").forEach(function (toast) {
    function close() { toast.classList.add("toast-leaving"); setTimeout(function () { toast.remove(); }, 200); }
    var button = toast.querySelector("[data-toast-close]");
    if (button) button.addEventListener("click", close);
    if (toast.hasAttribute("data-autohide")) setTimeout(close, 6000);
  });

  // Icon copy buttons that carry the text themselves (link addresses in tables).
  document.querySelectorAll("[data-copy-text]").forEach(function (button) {
    button.addEventListener("click", function () {
      navigator.clipboard.writeText(button.getAttribute("data-copy-text")).then(function () {
        var original = button.getAttribute("title");
        var label = button.querySelector("span");
        var text = label ? label.textContent : "";
        var copied = button.getAttribute("data-copied") || original;
        button.setAttribute("title", copied);
        if (label) label.textContent = copied;
        button.classList.add("copied");
        setTimeout(function () {
          button.setAttribute("title", original);
          if (label) label.textContent = text;
          button.classList.remove("copied");
        }, 2000);
      });
    });
  });

  // Copy buttons. The label change is announced through aria-live.
  document.querySelectorAll("[data-copy]").forEach(function (button) {
    var label = button.querySelector("span");
    if (label) label.setAttribute("aria-live", "polite");
    button.addEventListener("click", function () {
      var source = document.querySelector(button.getAttribute("data-copy"));
      if (!source) return;
      var items = source.querySelectorAll("li");
      var text = (source.tagName === "INPUT" || source.tagName === "TEXTAREA") ? source.value
        : items.length ? Array.prototype.map.call(items, function (li) { return li.textContent; }).join("\n")
        : source.textContent;
      navigator.clipboard.writeText(text).then(function () {
        if (!label) return;
        var original = label.textContent;
        label.textContent = button.getAttribute("data-copied") || original;
        setTimeout(function () { label.textContent = original; }, 2000);
      });
    });
  });
})();

// Show or hide a password field. The button is hidden until this script runs.
(function () {
  document.querySelectorAll("[data-reveal]").forEach(function (button) {
    var field = document.getElementById(button.getAttribute("data-reveal"));
    if (!field) return;
    button.hidden = false;
    button.addEventListener("click", function () {
      var show = field.type === "password";
      field.type = show ? "text" : "password";
      button.setAttribute("aria-pressed", show ? "true" : "false");
      field.focus();
    });
  });
})();

// Recipients: one row per person with an "add another" button, instead of typing commas.
// The original field stays in the form (hidden) and receives the rows, one per line, so
// the page works the same without scripts.
(function () {
  document.querySelectorAll("[data-recipients]").forEach(function (field) {
    var box = document.createElement("div");
    box.className = "recipient-rows flex-grow-1";
    var list = document.createElement("div");
    var add = document.createElement("button");
    add.type = "button";
    add.className = "btn btn-sm btn-row";
    add.textContent = "+ " + field.getAttribute("data-t-add");
    box.appendChild(list);
    box.appendChild(add);

    function sync() {
      var values = Array.prototype.map.call(list.querySelectorAll("input"), function (i) { return i.value.trim(); });
      field.value = values.filter(Boolean).join("\n");
    }
    function row(value, focus) {
      var line = document.createElement("div");
      line.className = "recipient-row";
      var input = document.createElement("input");
      input.type = "text";
      input.className = "form-control";
      input.setAttribute("inputmode", "email");
      input.setAttribute("autocomplete", "off");
      input.setAttribute("autocapitalize", "off");
      input.setAttribute("spellcheck", "false");
      input.placeholder = field.getAttribute("data-placeholder") || "";
      input.value = value || "";
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "btn btn-icon";
      remove.setAttribute("aria-label", field.getAttribute("data-t-remove"));
      remove.title = field.getAttribute("data-t-remove");
      remove.textContent = "\u00d7";
      remove.addEventListener("click", function () {
        if (list.children.length > 1) line.remove(); else input.value = "";
        sync();
      });
      // A pasted or typed list ("a@x.org, b@x.org") becomes one row each.
      input.addEventListener("input", function () {
        var parts = input.value.split(/[\n,;]+/);
        if (parts.length > 1) {
          input.value = parts.shift().trim();
          parts.map(function (p) { return p.trim(); }).filter(Boolean).forEach(function (p) { row(p); });
        }
        sync();
      });
      input.addEventListener("keydown", function (event) {
        if (event.key === "Enter") { event.preventDefault(); row("", true); }
      });
      line.appendChild(input);
      line.appendChild(remove);
      list.appendChild(line);
      if (focus) input.focus();
      return input;
    }

    var initial = field.value.split(/[\n,;]+/).map(function (v) { return v.trim(); }).filter(Boolean);
    var first = row(initial.shift() || "");
    initial.forEach(function (v) { row(v); });
    add.addEventListener("click", function () { row("", true); });

    if (field.id) {
      var label = document.querySelector('label[for="' + field.id + '"]');
      first.id = field.id + "-first";
      if (label) label.setAttribute("for", first.id);
    }
    field.removeAttribute("required");
    field.hidden = true;
    field.parentNode.insertBefore(box, field.nextSibling);
    if (field.form) field.form.addEventListener("submit", sync);
  });
})();
