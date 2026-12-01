// Try-it simulation in the hero chat. A scripted walk through one order, on this page only.
// It makes no network requests, stores nothing and changes nothing: every message it shows is a
// <template> the server rendered at start from the bot's real message templates and a made-up
// cart. Real orders happen only in the chat (rule 2). Without JS the chat is a still preview.
(function () {
  "use strict";
  var chat = document.getElementById("sim-chat");
  if (!chat) return;
  var phone = chat.closest(".phone");
  var initial = chat.innerHTML; // captured before any animation touches it
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var state = { busy: false, tampered: false, approved: false, over: false };
  var BOT_WAIT = reduce ? 250 : 750;
  var TAP_WAIT = reduce ? 0 : 150;
  var CHECK_STEP = reduce ? 120 : 320;

  function each(list, fn) { Array.prototype.forEach.call(list, fn); }
  function ctl(name) { return phone.querySelector('[data-sim-ctl="' + name + '"]'); }
  function scroll() { chat.scrollTop = chat.scrollHeight; }
  function clone(name) {
    var tpl = document.getElementById("sim-" + name);
    return tpl.content.firstElementChild.cloneNode(true);
  }
  function show(el) {
    chat.appendChild(el);
    var m = window.ordrMotion;
    if (m && m.on) m.enter(el, { distance: 10, duration: 350 });
    scroll();
  }
  function typing() {
    var li = document.createElement("li");
    li.className = "msg msg--in msg--typing";
    li.setAttribute("aria-hidden", "true");
    for (var i = 0; i < 3; i++) li.appendChild(document.createElement("span"));
    chat.appendChild(li);
    scroll();
    return li;
  }

  // Steps: names of templates. A name starting with "tap-" is the person's own tap (no wait);
  // "checks" runs the final checks; everything else is a bot message after a typing pause.
  function play(steps, done) {
    state.busy = true;
    var i = 0;
    function next() {
      if (i >= steps.length) { state.busy = false; if (done) done(); return; }
      var name = steps[i++];
      if (name.indexOf("tap-") === 0) {
        window.setTimeout(function () { show(clone(name)); next(); }, TAP_WAIT);
        return;
      }
      if (name === "checks") { runChecks(next); return; }
      var dots = /^(to-|tampered|upi|zero|done)/.test(name) ? null : typing();
      window.setTimeout(function () {
        if (dots) dots.remove();
        show(clone(name));
        next();
      }, dots ? BOT_WAIT : BOT_WAIT / 2);
    }
    next();
  }

  // The six final checks settle one by one. With the tamper test on, the cart hash fails and
  // the rest do not run: zero checkout calls.
  function runChecks(next) {
    var box = clone("checks");
    show(box);
    var rows = box.querySelectorAll("[data-check]");
    var k = 0;
    function step() {
      if (k >= rows.length) { window.setTimeout(next, CHECK_STEP); return; }
      var row = rows[k];
      var fail = state.tampered && k === 2;
      row.className = fail ? "check-fail" : "check-pass";
      var m = window.ordrMotion;
      if (m && m.on) { if (fail) m.shake(row); else m.pop(row); }
      scroll();
      k += 1;
      if (fail) {
        for (var j = k; j < rows.length; j++) rows[j].className = "check-notrun";
        window.setTimeout(next, CHECK_STEP * 2);
        return;
      }
      window.setTimeout(step, CHECK_STEP);
    }
    window.setTimeout(step, CHECK_STEP);
  }

  // A pressed message keeps its buttons, used, like a real chat.
  function lock(msg, pressed) {
    each(msg.querySelectorAll("button[data-sim]"), function (b) {
      b.disabled = true;
      b.classList.add(b === pressed ? "is-pressed" : "is-used");
    });
  }
  function lockAll(action) {
    each(chat.querySelectorAll('button[data-sim="' + action + '"]:not([disabled])'), function (b) {
      b.disabled = true;
      b.classList.add("is-used");
    });
  }
  function end() {
    state.over = true;
    lockAll("confirm"); lockAll("add_more"); lockAll("stop"); lockAll("approve"); lockAll("reject"); lockAll("pay"); lockAll("dont_pay");
    ctl("tamper").hidden = true;
    ctl("reset").hidden = false;
  }

  var flows = {
    // Add item keeps Confirm and Stop on the read-back: only this one button is used.
    add_more: function () {
      play(["tap-add_more", "add-ask"]);
    },
    confirm: function () {
      play(["tap-confirm", "sent", "to-approver", "card"], function () {
        if (!state.over && !state.approved) ctl("tamper").hidden = false;
      });
    },
    stop: function () {
      ctl("tamper").hidden = true;
      play(["tap-stop", "stopped", "done"], end);
    },
    approve: function () {
      state.approved = true;
      lockAll("stop"); // the asker can stop only until the approver approves
      ctl("tamper").hidden = true;
      if (state.tampered) play(["tap-approve", "checks", "blocked", "zero-calls", "done"], end);
      else play(["tap-approve", "checks", "payment"]);
    },
    reject: function () {
      ctl("tamper").hidden = true;
      play(["tap-reject", "rejected-kid", "to-asker", "rejected", "done"], end);
    },
    pay: function () { play(["tap-pay", "upi", "receipt-kid", "to-asker", "receipt", "done"], end); },
    dont_pay: function () { play(["tap-dont_pay", "unpaid", "done"], end); }
  };

  chat.addEventListener("click", function (event) {
    var button = event.target.closest("button[data-sim]");
    if (!button || button.disabled || state.busy || state.over) return;
    var flow = flows[button.getAttribute("data-sim")];
    if (!flow) return;
    if (button.getAttribute("data-sim") === "add_more") {
      button.disabled = true;
      button.classList.add("is-pressed");
    } else {
      lock(button.closest(".msg"), button);
    }
    flow();
  });

  ctl("tamper").addEventListener("click", function () {
    if (state.busy || state.approved || state.over) return;
    state.tampered = true;
    ctl("tamper").hidden = true;
    play(["tampered"]);
  });

  ctl("reset").addEventListener("click", function () {
    chat.innerHTML = initial;
    state = { busy: false, tampered: false, approved: false, over: false };
    ctl("reset").hidden = true;
    ctl("tamper").hidden = true;
    chat.scrollTop = 0;
    var first = chat.querySelector("button[data-sim]");
    if (first) first.focus();
  });
})();
