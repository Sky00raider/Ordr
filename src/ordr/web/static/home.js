// Home page: role tabs (WAI-ARIA tabs pattern) and motion. Each animation plays once.
// Without JS: no tabs, both role panels show. See motion.js for the motion rules.
(function () {
  "use strict";

  // ----- role tabs ----------------------------------------------------------------------
  function setupTabs() {
    var list = document.querySelector(".tabs");
    if (!list) return null;
    var tabs = Array.prototype.slice.call(list.querySelectorAll('[role="tab"]'));
    var panels = tabs.map(function (tab) { return document.getElementById(tab.getAttribute("aria-controls")); });
    document.documentElement.classList.add("js-tabs");
    list.hidden = false;

    function select(index, focus) {
      tabs.forEach(function (tab, i) {
        var on = i === index;
        tab.setAttribute("aria-selected", String(on));
        tab.tabIndex = on ? 0 : -1;
        panels[i].hidden = !on;
      });
      if (focus) tabs[index].focus();
      var m = window.ordrMotion;
      if (m && m.on) m.enter(panels[index].querySelectorAll(".panel-lead, .step, .switch-role"), { stagger: 60, distance: 8 });
    }
    tabs.forEach(function (tab, i) {
      tab.addEventListener("click", function () { select(i, false); });
      tab.addEventListener("keydown", function (event) {
        var next = null;
        if (event.key === "ArrowRight") next = (i + 1) % tabs.length;
        else if (event.key === "ArrowLeft") next = (i - 1 + tabs.length) % tabs.length;
        else if (event.key === "Home") next = 0;
        else if (event.key === "End") next = tabs.length - 1;
        if (next === null) return;
        event.preventDefault();
        select(next, true);
      });
    });
    // "See the approver steps" links switch tabs instead of jumping.
    Array.prototype.forEach.call(document.querySelectorAll("[data-tab]"), function (link) {
      link.addEventListener("click", function (event) {
        var index = link.getAttribute("data-tab") === "approver" ? 1 : 0;
        event.preventDefault();
        select(index, true);
        list.scrollIntoView({ block: "start", behavior: "smooth" });
      });
    });
    var start = /[?&]role=approver(?:&|$)/.test(window.location.search) ? 1 : 0;
    tabs.forEach(function (tab, i) { tab.setAttribute("aria-selected", String(i === start)); tab.tabIndex = i === start ? 0 : -1; panels[i].hidden = i !== start; });
    return list;
  }

  // ----- motion ---------------------------------------------------------------------------
  function heroChat(m) {
    var chat = document.querySelector(".hero-demo .chat");
    if (!chat) return;
    var msgs = chat.querySelectorAll(".msg");
    var voice = chat.querySelector(".msg--voice .bar");
    window.anime.utils.set(msgs, { opacity: 0 });
    // The conversation plays once: the voice note, its bars "playing", what Ordr heard, the
    // read-back, then a single tap on its buttons.
    m.enter(msgs[0], { start: 500, distance: 12 });
    if (voice) {
      window.anime.animate(chat.querySelectorAll(".msg--voice .bar"), {
        scaleY: [0.35, 1],
        duration: 420,
        delay: window.anime.stagger(45, { start: 800 }),
        ease: "outCubic"
      });
    }
    m.enter(msgs[1], { start: 1900, distance: 12 });
    m.enter(msgs[2], { start: 2600, distance: 12 });
    m.tap(chat.querySelectorAll(".msg-btns .chat-btn"), 3500);
    // Safety net: whatever happens, the chat is readable after the sequence.
    window.setTimeout(function () {
      Array.prototype.forEach.call(msgs, function (el) { el.style.opacity = "1"; });
    }, 4500);
  }

  document.addEventListener("DOMContentLoaded", function () {
    setupTabs();
    var m = window.ordrMotion;
    if (!m || !m.on) return;

    m.enter(document.querySelectorAll(".hero-copy > :not(.hero-title)"), { stagger: 90, distance: 14 });
    m.words(document.querySelector(".hero-title"), 150);
    m.enter(document.querySelector(".phone"), { start: 250, distance: 24, duration: 600 });
    heroChat(m);

    m.inView(document.querySelectorAll(".section-title"));
    m.inView(document.querySelectorAll(".how-card"));
    m.inView(document.querySelectorAll(".promise"));
    m.inView(document.querySelectorAll(".panel:not([hidden]) .step"), function (step) {
      var row = step.querySelector(".chat-btns");
      if (row) m.tap(row.querySelectorAll(".chat-btn"), 450);
    });
  });
})();
