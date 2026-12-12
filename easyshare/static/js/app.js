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

  // Previews and the viewer: a quiet shimmer until the page inside has loaded (at most a few seconds).
  document.querySelectorAll("iframe.preview-frame, iframe.viewer-frame").forEach(function (frame) {
    function shown() { frame.classList.add("is-loaded"); }
    frame.addEventListener("load", shown);
    setTimeout(shown, 3000);
  });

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

  // Selecting files. Without scripts a plain bar with a select and Apply stays visible. With
  // scripts the list's header row turns into the actions once something is ticked (on phones a
  // bar above the bottom menu): Move (folder picker), Copy, Tag and Move to trash post the same
  // form. Shift-click ticks a range; Escape clears; Delete moves the ticked files to the trash.
  document.querySelectorAll("[data-bulk]").forEach(function (form) {
    var items = Array.prototype.slice.call(document.querySelectorAll("[data-bulk-item]"));
    var all = document.querySelector("[data-bulk-all]");
    var count = form.querySelector("[data-bulk-count]");
    var action = form.querySelector("[data-bulk-action]");
    var apply = form.querySelector("[data-bulk-apply]");
    var fallback = form.querySelector("[data-bulk-bar]");
    var bar = document.querySelector("[data-select-bar]");
    var hint = count ? count.textContent : "";
    var last = null;
    var modern = !!(bar && window.bootstrap);
    function chosen() { return items.filter(function (item) { return item.checked; }); }
    function sync() {
      var n = chosen().length;
      items.forEach(function (item) {
        var row = item.closest("[data-select-row]");
        if (row) row.classList.toggle("is-selected", item.checked);
      });
      if (all) { all.checked = n > 0 && n === items.length; all.indeterminate = n > 0 && n < items.length; }
      if (count) count.textContent = n ? count.getAttribute("data-template").replace("{n}", n) : hint;
      if (apply) apply.disabled = !n;
      if (!modern) {
        form.querySelectorAll("[data-bulk-for]").forEach(function (el) { el.hidden = el.getAttribute("data-bulk-for") !== action.value; });
        return;
      }
      var was = bar.classList.contains("is-active");
      bar.classList.toggle("is-active", n > 0);
      document.body.classList.toggle("has-selection", n > 0);
      bar.querySelector("[data-select-n]").textContent = n;
      var selectAll = bar.querySelector("[data-select-all]");
      if (selectAll) selectAll.hidden = n === items.length;
      document.querySelectorAll("[data-select-summary]").forEach(function (el) {
        el.textContent = count.getAttribute("data-template").replace("{n}", n);
      });
      // Focus never sits on a bar that has just gone away.
      if (was && !n && bar.contains(document.activeElement) && last) last.focus();
    }
    if (modern) {
      document.body.classList.add("has-select-js");
      // The plain bar's fields would be sent too: switch them off; the dialogs' fields take over.
      fallback.querySelectorAll("select, input, button").forEach(function (el) { el.disabled = true; });
      document.querySelectorAll("[data-pick], [data-tag-input]").forEach(function (el) { el.disabled = false; });
      var moveDialog = document.getElementById("move-dialog");
      var tagDialog = document.getElementById("tag-dialog");
      var moveOk = moveDialog.querySelector("[data-move-ok]");
      var picks = moveDialog.querySelectorAll("[data-pick]");
      picks.forEach(function (pick) {
        if (pick.hasAttribute("data-current")) { pick.disabled = true; pick.closest("label").classList.add("opacity-50"); }
        pick.addEventListener("change", function () { moveOk.disabled = false; });
      });
      bar.querySelector("[data-select-move]").addEventListener("click", function () {
        picks.forEach(function (pick) { pick.checked = false; });
        moveOk.disabled = true;
        window.bootstrap.Modal.getOrCreateInstance(moveDialog).show();
      });
      moveDialog.addEventListener("shown.bs.modal", function () {
        var first = moveDialog.querySelector("[data-pick]:not(:disabled)");
        if (first) first.focus();
      });
      bar.querySelector("[data-select-tag]").addEventListener("click", function () {
        window.bootstrap.Modal.getOrCreateInstance(tagDialog).show();
      });
      tagDialog.addEventListener("shown.bs.modal", function () { tagDialog.querySelector("[data-tag-input]").focus(); });
      tagDialog.querySelector("[data-tag-ok]").addEventListener("click", function (event) {
        var input = tagDialog.querySelector("[data-tag-input]");
        if (!input.value.trim()) { event.preventDefault(); input.classList.add("is-invalid"); input.focus(); }
      });
      bar.querySelector("[data-select-all]").addEventListener("click", function () {
        items.forEach(function (item) { item.checked = true; });
        sync();
        bar.querySelector("[data-select-clear]").focus();
      });
      bar.querySelector("[data-select-clear]").addEventListener("click", function () {
        items.forEach(function (item) { item.checked = false; });
        sync();
      });
      document.addEventListener("keydown", function (event) {
        if (!chosen().length || document.querySelector(".modal.show, .dropdown-menu.show")) return;
        if (event.key === "Escape") {
          items.forEach(function (item) { item.checked = false; });
          sync();
        } else if ((event.key === "Delete" || event.key === "Backspace") && !event.target.closest("input:not([type=checkbox]), textarea, select, [contenteditable]")) {
          event.preventDefault();   // the trash has Undo, so no question first
          bar.querySelector("[data-select-trash]").click();
        }
      });
      // "Move to folder…" in a row's menu: the same folder picker, for that one file.
      // Cancelled, it leaves nothing ticked.
      var rowMove = false;
      document.querySelectorAll("[data-row-move]").forEach(function (button) {
        button.hidden = false;
        button.addEventListener("click", function () {
          items.forEach(function (item) { item.checked = item.value === button.getAttribute("data-row-move"); });
          sync();
          rowMove = true;
          bar.querySelector("[data-select-move]").click();
        });
      });
      moveDialog.addEventListener("hidden.bs.modal", function () {
        if (!rowMove) return;
        rowMove = false;
        items.forEach(function (item) { item.checked = false; });
        sync();
      });
    } else if (action) {
      action.addEventListener("change", sync);
    }
    items.forEach(function (item) {
      item.addEventListener("click", function (event) {
        // Shift-click: everything between the last ticked box and this one takes this one's state.
        if (event.shiftKey && last && last !== item) {
          var from = items.indexOf(last), to = items.indexOf(item);
          items.slice(Math.min(from, to), Math.max(from, to) + 1).forEach(function (other) { other.checked = item.checked; });
        }
        last = item;
        sync();
      });
      item.addEventListener("change", sync);
    });
    if (all) all.addEventListener("change", function () {
      items.forEach(function (item) { item.checked = all.checked; });
      sync();
    });
    // Moving to the trash needs no question: the message afterwards has an Undo button.
    sync();
  });

  // Inline checks: a required or email field says what is wrong once it is left, in the page's language.
  var messages = document.body.dataset;
  document.querySelectorAll("form input[required], form input[type=email], form textarea[required]").forEach(function (field) {
    if (field.type === "file" || field.type === "hidden" || field.hasAttribute("data-recipients")) return;
    var note = null;
    function show() {
      var wrong = field.validity.valueMissing ? messages.msgRequired : field.validity.typeMismatch ? messages.msgEmail : "";
      field.classList.toggle("is-invalid", !!wrong);
      if (wrong) field.setAttribute("aria-invalid", "true"); else field.removeAttribute("aria-invalid");
      if (!wrong) { if (note) note.hidden = true; return; }
      if (!note) {
        note = document.createElement("div");
        note.className = "field-error";
        note.id = (field.id || field.name) + "-error";
        var holder = field.closest(".reveal-field, .input-group") || field;
        holder.insertAdjacentElement("afterend", note);
        field.setAttribute("aria-describedby", ((field.getAttribute("aria-describedby") || "") + " " + note.id).trim());
      }
      note.textContent = wrong;
      note.hidden = false;
    }
    field.addEventListener("blur", function () { if (field.value || field.dataset.touched) show(); field.dataset.touched = "1"; });
    field.addEventListener("input", function () { if (field.classList.contains("is-invalid")) show(); });
  });

  // Tabs: an underline that slides to the open tab.
  document.querySelectorAll(".page-tabs").forEach(function (tabs) {
    if (window.matchMedia("(max-width: 767.98px)").matches) return;
    var ink = document.createElement("span");
    ink.className = "tab-ink";
    ink.setAttribute("aria-hidden", "true");
    tabs.appendChild(ink);
    tabs.classList.add("has-ink");
    function place() {
      var active = tabs.querySelector("button.active");
      if (!active) { ink.hidden = true; return; }
      ink.hidden = false;
      var left = active.offsetLeft + 8, width = Math.max(active.offsetWidth - 16, 8);
      ink.style.transform = "translateX(" + left + "px) scaleX(" + width + ")";
    }
    tabs.addEventListener("shown.bs.tab", place);
    window.addEventListener("resize", place);
    place();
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

  // A copied button shows a check for a moment, in place of its copy icon.
  var CHECK = '<path d="M20 6 9 17l-5-5"/>';
  function swapIcon(button, done) {
    var svg = button.querySelector("svg.icon");
    button.classList.toggle("copied", done);
    if (!svg) return;
    if (done) { if (!svg.dataset.was) svg.dataset.was = svg.innerHTML; svg.innerHTML = CHECK; }
    else if (svg.dataset.was) { svg.innerHTML = svg.dataset.was; delete svg.dataset.was; }
  }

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
        swapIcon(button, true);
        setTimeout(function () {
          button.setAttribute("title", original);
          if (label) label.textContent = text;
          swapIcon(button, false);
        }, 1800);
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
        swapIcon(button, true);
        var original = label ? label.textContent : "";
        if (label) label.textContent = button.getAttribute("data-copied") || original;
        setTimeout(function () { if (label) label.textContent = original; swapIcon(button, false); }, 1800);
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

/* A folder with a public link asks for a tick before a file goes into it. */
(function () {
  document.querySelectorAll("[data-folder-picker]").forEach(function (box) {
    var select = box.querySelector("select");
    var confirm = box.querySelector("[data-public-confirm]");
    function sync() {
      var option = select.options[select.selectedIndex];
      var isPublic = !!(option && option.dataset.public);
      confirm.hidden = !isPublic;
      if (!isPublic) confirm.querySelector("input").checked = false;
    }
    select.addEventListener("change", sync);
    sync();
  });
})();
