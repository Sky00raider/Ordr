// English and Kannada switch. Without JS both languages show.
// Order of choice: ?lang=kn or ?lang=en in the link (so a family can share a Kannada link),
// then the choice saved in this browser, then English. Nothing is sent anywhere.
(function () {
  "use strict";
  var KEY = "ordr-lang";
  var root = document.documentElement;
  function valid(lang) { return lang === "en" || lang === "kn" ? lang : null; }
  function fromLink() {
    var match = /[?&]lang=(en|kn)(?:&|$)/.exec(window.location.search);
    return match ? match[1] : null;
  }
  function saved() {
    try { return valid(window.localStorage.getItem(KEY)); } catch (e) { return null; }
  }
  function set(lang, remember) {
    root.setAttribute("data-lang", lang);
    root.setAttribute("lang", lang);
    var buttons = document.querySelectorAll(".lang-switch button");
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].setAttribute("aria-pressed", String(buttons[i].getAttribute("data-lang") === lang));
    }
    if (remember) {
      try { window.localStorage.setItem(KEY, lang); } catch (e) { /* private window: fine */ }
    }
    document.dispatchEvent(new CustomEvent("ordr:lang", { detail: lang }));
  }
  set(fromLink() || saved() || "en", false);
  document.addEventListener("DOMContentLoaded", function () {
    var box = document.querySelector(".lang-switch");
    if (!box) return;
    box.hidden = false;
    var buttons = box.querySelectorAll("button");
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].addEventListener("click", function (event) {
        set(event.currentTarget.getAttribute("data-lang"), true);
      });
    }
    set(root.getAttribute("data-lang"), false);
  });
})();
