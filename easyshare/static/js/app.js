(function () {
  "use strict";

  // A page that shows a new PIN once was the answer to a form. Give it the link page's own
  // address, so reloading or sharing the address shows the page without the PIN.
  var replace = document.querySelector("[data-replace-url]");
  if (replace && window.history && history.replaceState) history.replaceState(null, "", replace.getAttribute("data-replace-url"));

  // Move focus to the error summary so screen readers announce it.
  var summary = document.querySelector("[data-autofocus]");
  if (summary) summary.focus();

  // Confirmation for forms with data-confirm: our own dialog, not the browser's. Its button
  // says the action ("Revoke link"), taken from the button that was pressed, or from
  // data-confirm-label. Destructive actions get the danger colour. Escape or Cancel keeps the
  // page as it was and puts focus back on the button. Without scripts the form submits; the
  // server's own checks apply either way.
  var dialog = document.getElementById("confirm-dialog");
  var pending = null;
  var DANGER = /btn-outline-danger|btn-danger|btn-row-danger|btn-icon-danger|dropdown-item-danger/;
  if (dialog && window.bootstrap) {
    var modal = window.bootstrap.Modal.getOrCreateInstance(dialog);
    var ok = dialog.querySelector("[data-confirm-ok]");
    var cancel = dialog.querySelector("[data-confirm-cancel]");
    var text = dialog.querySelector("#confirm-text");
    var opener = null;
    ok.addEventListener("click", function () {
      var job = pending;
      pending = null;
      modal.hide();
      if (!job) return;
      job.form.setAttribute("data-confirmed", "1");
      if (job.form.requestSubmit) job.form.requestSubmit(job.submitter || undefined);
      else job.form.submit();
    });
    dialog.addEventListener("shown.bs.modal", function () {
      // The harmless choice has focus for destructive actions, so Enter does not destroy.
      (ok.classList.contains("btn-danger") ? cancel : ok).focus();
    });
    dialog.addEventListener("hidden.bs.modal", function () {
      pending = null;
      if (opener && document.body.contains(opener)) opener.focus();
    });
    document.addEventListener("submit", function (event) {
      var form = event.target;
      var message = form.getAttribute("data-confirm");
      if (!message) return;
      if (form.getAttribute("data-confirmed") === "1") { form.removeAttribute("data-confirmed"); return; }
      event.preventDefault();
      var submitter = event.submitter || form.querySelector("button:not([type=button]), input[type=submit]");
      var label = form.getAttribute("data-confirm-label") || (submitter ? submitter.textContent.trim() : "") || ok.getAttribute("data-default") || ok.textContent;
      if (!ok.hasAttribute("data-default")) ok.setAttribute("data-default", ok.textContent);
      var danger = form.hasAttribute("data-confirm-danger") || (submitter && DANGER.test(submitter.className));
      text.textContent = message;
      ok.textContent = label;
      ok.className = "btn " + (danger ? "btn-danger" : "btn-primary");
      opener = submitter;
      // A menu item: close its menu, and return focus to the menu button afterwards.
      var menu = submitter && submitter.closest(".dropdown-menu");
      if (menu) {
        var toggle = menu.parentNode.querySelector("[data-bs-toggle=dropdown]");
        if (toggle) { window.bootstrap.Dropdown.getOrCreateInstance(toggle).hide(); opener = toggle; }
      }
      pending = { form: form, submitter: submitter };
      modal.show();
    });
  }

  // A table wider than the screen scrolls sideways: let the keyboard reach and scroll it too.
  document.querySelectorAll(".table-responsive:not([tabindex])").forEach(function (box) {
    if (box.scrollWidth <= box.clientWidth + 1) return;
    var heading = box.closest("section") && box.closest("section").querySelector("h2");
    box.setAttribute("tabindex", "0");
    box.setAttribute("role", "group");   // not a landmark: the section around it is one already
    box.setAttribute("aria-label", heading ? heading.textContent.trim() : document.title);
  });

  // Filters that apply as soon as they change.
  document.querySelectorAll("[data-autosubmit]").forEach(function (el) {
    el.addEventListener("change", function () { el.form.submit(); });
  });

  // Share form: show only the fields that apply to the chosen access mode. "Specific people"
  // with "Also require a PIN" ticked is the combined mode (email_pin).
  document.querySelectorAll("[data-mode-form]").forEach(function (form) {
    function sync() {
      var checked = form.querySelector("input[name=mode]:checked");
      var mode = checked ? checked.value : "";
      var alsoPin = form.querySelector("input[name=also_pin]");
      if (mode === "email" && alsoPin && alsoPin.checked) mode = "email_pin";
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

  // End date: the date field shows right below the choice, only for "On a date".
  document.querySelectorAll("[data-expiry-form]").forEach(function (form) {
    var select = form.querySelector("[data-expiry-select]");
    var box = form.querySelector("[data-expiry-date]");
    if (!select || !box) return;
    function sync() { box.hidden = select.value !== "custom"; }
    select.addEventListener("change", function () {
      sync();
      if (select.value === "custom") { var input = box.querySelector("input"); if (input) input.focus(); }
    });
    sync();
  });

  // Accent colour: the colour picker and the typed code stay the same. An empty code means
  // the built-in colour, which the picker cannot show, so it is left alone then.
  document.querySelectorAll("[data-colour-pair]").forEach(function (box) {
    var picker = box.querySelector("input[type=color]");
    var text = box.querySelector("input[type=text]");
    var reset = box.querySelector("[data-colour-reset]");
    if (!picker || !text) return;
    picker.hidden = false;
    if (reset) {
      reset.hidden = false;
      reset.addEventListener("click", function () { text.value = ""; text.focus(); });
    }
    picker.addEventListener("input", function () { text.value = picker.value; });
    text.addEventListener("input", function () {
      if (/^#[0-9a-fA-F]{6}$/.test(text.value.trim())) picker.value = text.value.trim().toLowerCase();
    });
  });

  // Bulk actions on the files list.
  document.querySelectorAll("[data-bulk]").forEach(function (form) {
    var items = document.querySelectorAll("[data-bulk-item]");
    var all = document.querySelector("[data-bulk-all]");
    var count = form.querySelector("[data-bulk-count]");
    var action = form.querySelector("[data-bulk-action]");
    var apply = form.querySelector("[data-bulk-apply]");
    var bar = form.querySelector("[data-bulk-bar]");
    var hint = count.textContent;
    function sync() {
      var chosen = Array.prototype.filter.call(items, function (item) { return item.checked; }).length;
      count.textContent = chosen ? count.getAttribute("data-template").replace("{n}", chosen) : hint;
      apply.disabled = !chosen;
      // The bar appears once a file is ticked. Without scripts it simply stays visible.
      if (bar) bar.hidden = !chosen;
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
    // Moving to the trash needs no question: the message afterwards has an Undo button.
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
    // An Undo toast stays longer; hovering or focusing it keeps it open.
    if (toast.hasAttribute("data-autohide")) {
      var wait = parseInt(toast.getAttribute("data-autohide"), 10) || 6000;
      var timer = setTimeout(close, wait);
      var hold = function () { clearTimeout(timer); };
      var resume = function () { clearTimeout(timer); timer = setTimeout(close, wait / 2); };
      toast.addEventListener("mouseenter", hold);
      toast.addEventListener("focusin", hold);
      toast.addEventListener("mouseleave", resume);
      toast.addEventListener("focusout", resume);
    }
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
      remove.className = "btn btn-sm btn-row recipient-remove";
      remove.textContent = field.getAttribute("data-t-remove-short") || field.getAttribute("data-t-remove");
      remove.setAttribute("aria-label", field.getAttribute("data-t-remove"));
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
