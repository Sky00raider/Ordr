// Judge screen: polls /state.json every second. Read only: it never sends anything but GET.
// Every value is set with textContent, never as HTML.
// Each part is redrawn only when its data changed, so motion plays once per change, not per poll.
(function () {
  "use strict";
  var STATE_NAMES = {
    WAITING_FOR_CART: "Finding items", PREPARED: "Read back", PARENT_CONFIRMED: "Asker confirmed",
    APPROVED: "Approved", COMMITTING: "Placing", PLACED_PENDING_PAYMENT: "Placed",
    PAID: "Paid", HELD: "Queued", HANDOFF_WARNED: "Open in store", HANDED_OFF: "Opened in store",
    REJECTED: "Rejected", EXPIRED: "Expired", ABORTED: "Stopped", BLOCKED: "Blocked",
    UNPAID: "Not paid", NEEDS_REVIEW: "Needs review"
  };
  var BAD = { BLOCKED: 1, REJECTED: 1, EXPIRED: 1, ABORTED: 1, NEEDS_REVIEW: 1, UNPAID: 1 };
  var GOOD = { PAID: 1, PLACED_PENDING_PAYMENT: 1 };
  var ICON = { pass: "✓", fail: "✗", skip: "–", wait: "…" };
  var WORD = { pass: "passed", fail: "failed", skip: "not run", wait: "waiting" };
  var CHECK_STEP = 220; // ms between check tiles, so the room can follow them one by one
  var last = {};
  var seenEvents = null;

  function m() { return window.ordrMotion || null; }
  function $(id) { return document.getElementById(id); }
  function name(state) { return STATE_NAMES[state] || state || ""; }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  // True if this part's data differs from what is on screen. The first draw counts as a change.
  function changed(key, value) {
    var text = JSON.stringify(value === undefined ? null : value);
    if (last[key] === text) return false;
    last[key] = text;
    return true;
  }

  function showHead(order, animate) {
    $("asker").textContent = order.asker || "an asker";
    $("total").textContent = order.total || "-";
    $("ceiling").textContent = order.ceiling || "-";
    var items = $("items"); clear(items);
    (order.items || []).forEach(function (it) {
      var row = el("li");
      var left = el("span");
      left.appendChild(el("span", "qty", (it.qty || "") + " x"));
      left.appendChild(document.createTextNode(it.name));
      row.appendChild(left);
      row.appendChild(el("span", "pack", it.pack || ""));
      items.appendChild(row);
    });
    if (!items.firstChild) items.appendChild(el("li", "pack", "Items appear after the store search."));
    if (animate && m()) m().enter(document.querySelectorAll(".order .order-top, #items > li, .sums"), { stagger: 60 });
  }

  function showState(order, animate) {
    var badge = $("state-badge");
    badge.textContent = name(order.state);
    badge.className = "state-badge" + (BAD[order.state] ? " state-badge--bad" : GOOD[order.state] ? " state-badge--good" : "");
    var list = $("timeline"); clear(list);
    var popped = null;
    var end = order.ended_off_path;
    (order.timeline || []).forEach(function (s) {
      var step = el("li", s.status, name(s.state));
      if (s.status === "done") step.insertBefore(el("span", "mark-in", "✓"), step.firstChild);
      if (s.status === "current") popped = step;
      list.appendChild(step);
      if (end && end.after === s.state) {
        var stop = el("li", "end", name(end.state));
        stop.insertBefore(el("span", "mark-in", "✗"), stop.firstChild);
        list.appendChild(stop);
        popped = stop;
      }
    });
    if (animate && m()) { m().pop(badge); m().pop(popped); }
  }

  // The demo moment: after Approve, tiles settle one by one; a failed one shakes once.
  function showChecks(order, animate) {
    var list = $("checks"); clear(list);
    var tiles = [];
    (order.checks || []).forEach(function (c) {
      var tile = el("li", "check check--" + c.status);
      tile.appendChild(el("span", "check-icon", ICON[c.status] || ""));
      var head = el("span", "check-name", c.label);
      head.appendChild(el("span", "state-word", WORD[c.status] || c.status));
      tile.appendChild(head);
      tile.appendChild(el("span", "check-means", c.means));
      list.appendChild(tile);
      tiles.push({ el: tile, status: c.status });
    });
    var reason = $("reason");
    var text = order.blocked_text || (order.blocked_reason ? "Blocked: " + order.blocked_reason : "");
    reason.hidden = !text;
    reason.textContent = text ? "Why: " + text : "";
    var settled = tiles.some(function (t) { return t.status === "pass" || t.status === "fail"; });
    if (!animate || !settled || !m()) return;
    m().enter(tiles.map(function (t) { return t.el; }), { stagger: CHECK_STEP, distance: 10 });
    tiles.forEach(function (t, i) {
      if (t.status === "fail") m().shake(t.el, i * CHECK_STEP + 380);
    });
    if (text) m().enter(reason, { start: tiles.length * CHECK_STEP + 250 });
  }

  function showCalls(order, animate) {
    var panel = $("calls-panel");
    var calls = $("calls");
    var blocked = !!order.blocked_reason;
    panel.className = "card calls" + (blocked ? " calls--blocked" : order.checkout_calls ? " calls--placed" : "");
    if (animate && m()) {
      m().count(calls, order.checkout_calls);
      m().pop(calls);
    } else {
      calls.textContent = String(order.checkout_calls);
    }
    $("calls-note").textContent = blocked
      ? "Blocked. Nothing was ordered."
      : order.checkout_calls ? "Placed once. Never retried." : "None until every check passes.";
  }

  function eventKey(e) { return [e.time, e.event, e.from, e.to, e.reason, e.asker].join("|"); }

  // New audit rows slide in at the top. Rows already shown stay still.
  function showEvents(events) {
    events = events || [];
    if (!changed("events", events)) return;
    var list = $("events"); clear(list);
    var fresh = [];
    events.forEach(function (e) {
      var row = el("li");
      row.appendChild(el("time", null, e.time));
      row.appendChild(el("span", "ev", (e.event || "").replace(/_/g, " ")));
      var text = "";
      if (e.from && e.to) text += "  " + name(e.from) + " → " + name(e.to);
      if (e.reason) text += " (" + e.reason + ")";
      if (e.asker) text += " · " + e.asker;
      row.appendChild(document.createTextNode(text));
      list.appendChild(row);
      if (seenEvents && !seenEvents[eventKey(e)]) fresh.push(row);
    });
    seenEvents = {};
    events.forEach(function (e) { seenEvents[eventKey(e)] = true; });
    if (fresh.length && m()) m().enter(fresh, { stagger: 60, distance: -8 });
  }

  function show(data) {
    if (changed("queued", data.queued || 0)) {
      $("queued").textContent = String(data.queued || 0);
      if (last.started && m()) m().pop($("queued"));
    }
    var order = data.order;
    if (changed("hasOrder", !!order)) {
      $("waiting").hidden = !!order;
      $("board").hidden = !order;
    }
    if (order) {
      // A different order redraws everything without replaying old results; only changes
      // within the same order animate.
      var head = { asker: order.asker, items: order.items, total: order.total, ceiling: order.ceiling };
      var fresh = changed("head", head);
      if (fresh) { delete last.state; delete last.checks; delete last.calls; showHead(order, !!last.started); }
      var same = !fresh;
      if (changed("state", [order.state, order.timeline, order.ended_off_path])) showState(order, same);
      if (changed("checks", [order.checks, order.blocked_reason])) showChecks(order, same || order.checks_ran);
      if (changed("calls", [order.checkout_calls, order.blocked_reason])) showCalls(order, same);
    }
    showEvents(data.events);
    last.started = true;
  }

  function clock() {
    var d = new Date();
    function two(n) { return (n < 10 ? "0" : "") + n; }
    return two(d.getHours()) + ":" + two(d.getMinutes()) + ":" + two(d.getSeconds());
  }

  var failures = 0;
  function poll() {
    fetch("/state.json", { cache: "no-store", credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
      .then(function (data) {
        failures = 0;
        $("stale").hidden = true;
        $("live").className = "pill pill--live";
        $("updated").textContent = clock();
        show(data);
      })
      .catch(function () {
        failures += 1;
        if (failures >= 3) { $("stale").hidden = false; $("live").className = "pill pill--live pill--stale"; }
      })
      .then(function () { window.setTimeout(poll, 1000); });
  }
  poll();
})();
