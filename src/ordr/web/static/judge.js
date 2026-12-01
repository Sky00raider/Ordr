// Judge screen: polls /state.json every second. Read only: it never sends anything but GET.
// Every value is set with textContent, never as HTML.
(function () {
  "use strict";
  var STATE_NAMES = {
    WAITING_FOR_CART: "Waiting for cart", PREPARED: "Read back", PARENT_CONFIRMED: "Asker confirmed",
    APPROVED: "Approved", COMMITTING: "Placing", PLACED_PENDING_PAYMENT: "Placed, awaiting payment",
    PAID: "Paid", HELD: "Queued", HANDOFF_WARNED: "Open in store", HANDED_OFF: "Opened in store",
    REJECTED: "Rejected", EXPIRED: "Expired", ABORTED: "Stopped", BLOCKED: "Blocked",
    UNPAID: "Not paid", NEEDS_REVIEW: "Needs review"
  };
  var MARK = { pass: "✓ passed", fail: "✗ failed", skip: "not run", wait: "waiting" };
  function $(id) { return document.getElementById(id); }
  function name(state) { return STATE_NAMES[state] || state || ""; }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
  function li(text, cls) {
    var el = document.createElement("li");
    el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }

  function showOrder(order) {
    $("asker").textContent = order.asker || "an asker";
    $("total").textContent = order.total || "-";
    $("ceiling").textContent = order.ceiling || "-";
    var items = $("items"); clear(items);
    (order.items || []).forEach(function (it) {
      items.appendChild(li((it.qty || "") + " x " + it.name + (it.pack ? " (" + it.pack + ")" : "")));
    });
    var tl = $("timeline"); clear(tl);
    (order.timeline || []).forEach(function (s) { tl.appendChild(li(name(s.state), s.status)); });
    var ended = $("ended");
    if (order.ended_off_path) {
      ended.hidden = false;
      ended.textContent = "Ended: " + name(order.ended_off_path.state) +
        (order.ended_off_path.after ? " (after " + name(order.ended_off_path.after) + ")" : "");
    } else {
      ended.hidden = true;
    }
    var checks = $("checks"); clear(checks);
    (order.checks || []).forEach(function (c) {
      var row = li("", c.status);
      var a = document.createElement("span"); a.textContent = c.label;
      var b = document.createElement("span"); b.textContent = MARK[c.status] || c.status;
      row.appendChild(a); row.appendChild(b);
      checks.appendChild(row);
    });
    var reason = $("reason");
    reason.hidden = !order.blocked_reason;
    reason.textContent = order.blocked_reason ? "Blocked: " + order.blocked_reason : "";
    $("calls").textContent = String(order.checkout_calls);
    $("calls-note").textContent = order.blocked_reason
      ? "Blocked: nothing was ordered."
      : (order.checkout_calls ? "Placed once." : "");
  }

  function showEvents(events) {
    var list = $("events"); clear(list);
    (events || []).forEach(function (e) {
      var row = document.createElement("li");
      var t = document.createElement("time"); t.textContent = e.time;
      row.appendChild(t);
      var text = e.event;
      if (e.from && e.to) text += ": " + name(e.from) + " → " + name(e.to);
      if (e.reason) text += " (" + e.reason + ")";
      if (e.asker) text += " · " + e.asker;
      row.appendChild(document.createTextNode(text));
      list.appendChild(row);
    });
  }

  function show(data) {
    $("queued").textContent = String(data.queued || 0);
    var order = data.order;
    $("waiting").hidden = !!order;
    $("order").hidden = !order;
    $("checks-panel").hidden = !order;
    $("calls-panel").hidden = !order;
    if (order) showOrder(order);
    showEvents(data.events);
  }

  var failures = 0;
  function poll() {
    fetch("/state.json", { cache: "no-store", credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
      .then(function (data) { failures = 0; $("stale").hidden = true; show(data); })
      .catch(function () { failures += 1; if (failures >= 3) $("stale").hidden = false; })
      .then(function () { window.setTimeout(poll, 1000); });
  }
  poll();
})();
