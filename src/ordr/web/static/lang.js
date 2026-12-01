// English and Kannada toggle. Without JS both languages show. The choice stays in this browser.
(function () {
  "use strict";
  var KEY = "ordr-lang";
  var root = document.documentElement;
  function set(lang) {
    root.setAttribute("data-lang", lang);
    root.setAttribute("lang", lang);
    var buttons = document.querySelectorAll(".lang-toggle button");
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].setAttribute("aria-pressed", String(buttons[i].getAttribute("data-lang") === lang));
    }
    try { window.localStorage.setItem(KEY, lang); } catch (e) { /* private window: fine */ }
  }
  var saved = null;
  try { saved = window.localStorage.getItem(KEY); } catch (e) { saved = null; }
  set(saved === "kn" ? "kn" : "en");
  document.addEventListener("DOMContentLoaded", function () {
    var toggle = document.querySelector(".lang-toggle");
    if (!toggle) return;
    toggle.hidden = false;
    var buttons = toggle.querySelectorAll("button");
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].addEventListener("click", function (event) {
        set(event.currentTarget.getAttribute("data-lang"));
      });
    }
    set(root.getAttribute("data-lang"));
  });
})();
