/* Northern Ireland live waits: reads data/ni/latest.json (written by
   `python -m edtracker ni`). Plain text only: every value goes in via
   textContent, never as HTML. */
(function () {
  "use strict";

  var STALE_MINS = 180;   // daytime STALE_AFTER in edtracker/ni.py; overnight we still warn readers
  var status = document.getElementById("ni-status");

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function waitText(mins) {
    if (mins == null) return null;
    if (mins < 60) return mins + (mins === 1 ? " minute" : " minutes");
    var h = Math.floor(mins / 60), m = mins % 60;
    return h + (h === 1 ? " hour" : " hours") + (m ? " " + m + " min" : "");
  }

  function whenText(iso, now) {
    var t = new Date(iso);
    if (isNaN(t)) return { text: "", mins: Infinity };
    var mins = Math.round((now - t) / 60000);
    var clock = t.toLocaleTimeString("en-GB", { hour: "numeric", minute: "2-digit", timeZone: "Europe/London" });
    var day = t.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", timeZone: "Europe/London" });
    var ago = mins < 1 ? "just now" : mins < 120 ? mins + " min ago" : Math.round(mins / 60) + " hours ago";
    return { text: "Updated " + clock + ", " + day + " (" + ago + ")", mins: mins };
  }

  function render(list, units) {
    list.textContent = "";
    // Shortest wait first. Units with no figure go last, and the children's
    // ED goes after the rest so a short wait there doesn't draw adults.
    function rank(u) {
      if (u.unit_id === "royal-childrens-hospital") return 2;
      return u.wait_mins == null ? 3 : 1;
    }
    units.slice().sort(function (a, b) {
      return rank(a) - rank(b)
        || (a.wait_mins == null ? 0 : a.wait_mins) - (b.wait_mins == null ? 0 : b.wait_mins)
        || a.name.localeCompare(b.name);
    }).forEach(function (u) {
      var li = el("li", "ni-row");
      var who = el("div", "ni-who");
      who.appendChild(el("b", null, u.name));
      var sub = [u.town, u.unit_type].filter(Boolean).join(" · ");
      if (u.unit_id === "royal-childrens-hospital") sub = "Children only · " + sub;
      who.appendChild(el("small", null, sub));
      who.appendChild(el("small", "ni-hours", u.hours));
      if (u.phone) who.appendChild(el("small", "ni-phone", "Phone first: " + u.phone));
      li.appendChild(who);
      var w = waitText(u.wait_mins);
      li.appendChild(el("div", "ni-wait" + (w ? "" : " ni-none"), w || (u.status || "No figure")));
      list.appendChild(li);
    });
  }

  fetch("data/ni/latest.json", { cache: "no-cache" })
    .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then(function (d) {
      var now = new Date();
      var units = d.units || [];
      var parts = [["ed", "ni-ed"], ["urgent", "ni-uc"]];
      var oldest = 0;
      parts.forEach(function (p) {
        var list = document.getElementById(p[1]);
        var these = units.filter(function (u) { return u.section === p[0]; });
        render(list, these);
        var w = d.sections && d.sections[p[0]] ? whenText(d.sections[p[0]], now) : { text: "", mins: Infinity };
        document.getElementById(p[1] + "-updated").textContent = w.text;
        if (these.length) oldest = Math.max(oldest, w.mins);
      });
      if (oldest > STALE_MINS) {
        status.textContent = "These figures are over 3 hours old. Check NI Direct for the latest.";
        status.className = "ni-status ni-late";
      } else {
        status.textContent = "";
        status.hidden = true;
      }
    })
    .catch(function () {
      status.textContent = "The figures didn't load. They are on NI Direct: nidirect.gov.uk.";
      status.className = "ni-status ni-late";
    });
})();
