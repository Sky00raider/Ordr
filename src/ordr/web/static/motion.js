// Shared motion helpers on top of anime.js (static/vendor, served locally).
// Patterns adapted from motion-primitives (In View, Text Effect, Animated Number) and
// Kokonut UI (shimmer text, in CSS), rebuilt without React or a build step.
//
// Rules: every animation explains something and plays once. 300 to 500 ms, at most 16 px of
// movement. Nothing moves for prefers-reduced-motion. Without JS or anime.js everything is
// already visible: nothing is hidden in CSS, only here, right before it animates in.
(function () {
  "use strict";
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var a = window.anime;
  var on = !!(a && a.animate && !reduce);
  var EASE = "outCubic";

  function list(targets) {
    if (!targets) return [];
    if (targets.length === undefined) return [targets];
    return Array.prototype.slice.call(targets);
  }

  // Fade up, staggered. Used for content entering the screen.
  function enter(targets, opts) {
    var els = list(targets);
    if (!on || !els.length) return;
    opts = opts || {};
    // Explicit ends: `from` alone would animate to the current value, which inView set to 0.
    a.animate(els, {
      opacity: { from: 0, to: 1 },
      y: { from: opts.distance === undefined ? 12 : opts.distance, to: 0 },
      duration: opts.duration || 450,
      delay: a.stagger(opts.stagger === undefined ? 70 : opts.stagger, { start: opts.start || 0 }),
      ease: EASE
    });
  }

  // Hide now, fade up when it scrolls into view (once). motion-primitives "In View".
  function inView(targets, onShow) {
    var els = list(targets);
    if (!on || !els.length || !("IntersectionObserver" in window)) return;
    a.utils.set(els, { opacity: 0 });
    var seen = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        seen.unobserve(entry.target);
        enter(entry.target, { distance: 16 });
        // Safety net: if the animation fails for any reason, the content still shows.
        window.setTimeout(function () { entry.target.style.opacity = "1"; }, 1200);
        if (onShow) onShow(entry.target);
      });
    }, { threshold: 0.15 });
    els.forEach(function (el) { seen.observe(el); });
  }

  // Word by word. motion-primitives "Text Effect". Splits text nodes only; keeps elements.
  function words(el, start) {
    if (!on || !el) return;
    var spans = [];
    list(el.querySelectorAll("[lang]")).concat(el.querySelector("[lang]") ? [] : [el])
      .forEach(function (box) {
        var text = box.textContent;
        if (!text) return;
        box.textContent = "";
        text.split(/(\s+)/).forEach(function (part) {
          if (/^\s+$/.test(part)) { box.appendChild(document.createTextNode(part)); return; }
          var w = document.createElement("span");
          w.className = "word";
          w.textContent = part;
          box.appendChild(w);
          spans.push(w);
        });
      });
    a.animate(spans, {
      opacity: { from: 0, to: 1 },
      y: { from: 8, to: 0 },
      duration: 400,
      delay: a.stagger(45, { start: start || 0 }),
      ease: EASE
    });
  }

  // One press, as a finger would on the chat button. Shows the picture is something you tap.
  function tap(targets, start) {
    var els = list(targets);
    if (!on || !els.length) return;
    a.animate(els, {
      scale: [1, 0.94, 1],
      duration: 360,
      delay: a.stagger(140, { start: start || 0 }),
      ease: "inOutQuad"
    });
  }

  // Count to a whole number. motion-primitives "Animated Number".
  function count(el, to) {
    if (!el) return;
    var from = parseInt(el.textContent, 10);
    if (!on || isNaN(from) || from === to) { el.textContent = String(to); return; }
    var box = { n: from };
    a.animate(box, {
      n: to,
      duration: 500,
      ease: EASE,
      modifier: Math.round,
      onUpdate: function () { el.textContent = String(Math.round(box.n)); }
    });
  }

  // A pop for a value that just changed and matters.
  function pop(el) {
    if (!on || !el) return;
    a.animate(el, { scale: [0.85, 1], duration: 450, ease: "outBack(1.6)" });
  }

  // A short shake for a failed check. Once, small.
  function shake(el, delay) {
    if (!on || !el) return;
    a.animate(el, { x: [0, -8, 8, -5, 5, 0], duration: 420, delay: delay || 0, ease: "inOutSine" });
  }

  window.ordrMotion = {
    on: on, enter: enter, inView: inView, words: words, tap: tap, count: count, pop: pop,
    shake: shake
  };
})();
