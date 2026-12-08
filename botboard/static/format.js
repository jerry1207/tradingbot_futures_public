"use strict";
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]; }); }
function num(x) { return typeof x === "number" && isFinite(x); }
function px(x) {
  if (!num(x)) return "-";
  var a = Math.abs(x), d = a >= 1000 ? 2 : a >= 1 ? 4 : a >= 0.01 ? 5 : 8;
  return x.toLocaleString("en-US", {maximumFractionDigits: d});
}
function qty(x) { return num(x) ? x.toLocaleString("en-US", {maximumFractionDigits: 8}) : "-"; }
function usd(x, sign) { if (!num(x)) return "-"; var s = (sign && x > 0 ? "+" : "") + (x < 0 ? "-" : "") + "$" + Math.abs(x).toFixed(2); return s; }
function krw(x) { if (!num(x)) return "-"; return Math.round(x).toLocaleString("ko-KR") + "원"; }
function cls(x) { return !num(x) ? "" : x > 0 ? "pos" : x < 0 ? "neg" : ""; }
function pct(x) { return num(x) ? '<span class="' + cls(x) + '">' + (x > 0 ? "+" : "") + x.toFixed(2) + "%</span>" : "-"; }
function money(x) { return num(x) ? '<span class="' + cls(x) + '">' + usd(x, true) + "</span>" : "-"; }
function badge(t, c) { return '<span class="badge ' + (c || "") + '">' + esc(t) + "</span>"; }
function table(head, rows, leftCols) {
  leftCols = leftCols || [0];
  var h = "<tr>" + head.map(function (x, i) { return '<th class="' + (leftCols.indexOf(i) >= 0 ? "l" : "") + '">' + esc(x) + "</th>"; }).join("") + "</tr>";
  var b = rows.map(function (r) { return "<tr>" + r.map(function (x, i) {
    var c = typeof x === "object" && x && x.c ? x.c : (leftCols.indexOf(i) >= 0 ? "l" : "");
    return '<td class="' + c + '">' + (typeof x === "object" && x ? x.h : x) + "</td>"; }).join("") + "</tr>"; }).join("");
  return '<div class="tbl"><table>' + h + b + "</table></div>";
}
function d2(ms) { var d = new Date(ms + 9 * 3600e3); return (d.getUTCMonth() + 1) + "/" + d.getUTCDate(); }

// ---------- inline SVG line chart (no external library)
function chart(series, opt) {
  opt = opt || {};
  var all = [];
  series.forEach(function (s) { s.pts.forEach(function (p) { all.push(p); }); });
  if (all.length < 2) return '<div class="mut small">아직 그래프를 그릴 데이터가 부족해요 (실행이 쌓이면 생겨요).</div>';
  var W = 640, H = 200, L = 52, R = 10, T = 10, B = 24;
  var t0 = Math.min.apply(null, all.map(function (p) { return p[0]; })), t1 = Math.max.apply(null, all.map(function (p) { return p[0]; }));
  var v0 = Math.min.apply(null, all.map(function (p) { return p[1]; })), v1 = Math.max.apply(null, all.map(function (p) { return p[1]; }));
  if (opt.zero) { v0 = Math.min(v0, 0); v1 = Math.max(v1, 0); }
  if (v1 - v0 < 1e-9) { v0 -= 1; v1 += 1; }
  var pad = (v1 - v0) * 0.08; v0 -= pad; v1 += pad;
  if (t1 === t0) t1 = t0 + 1;
  function X(t) { return L + (t - t0) / (t1 - t0) * (W - L - R); }
  function Y(v) { return T + (1 - (v - v0) / (v1 - v0)) * (H - T - B); }
  var g = "";
  for (var i = 0; i <= 4; i++) {
    var v = v0 + (v1 - v0) * i / 4, y = Y(v).toFixed(1);
    g += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + y + '" y2="' + y + '" stroke="#30363d" stroke-width="1"/>';
    g += '<text x="' + (L - 6) + '" y="' + (+y + 4) + '" fill="#8b949e" font-size="11" text-anchor="end">' + (v < 0 ? "-" : "") + "$" + Math.abs(v).toFixed(Math.abs(v1 - v0) < 10 ? 2 : 0) + "</text>";
  }
  if (opt.zero && v0 < 0 && v1 > 0) g += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(0).toFixed(1) + '" y2="' + Y(0).toFixed(1) + '" stroke="#8b949e" stroke-dasharray="3 3"/>';
  for (var j = 0; j <= 4; j++) {
    var t = t0 + (t1 - t0) * j / 4;
    g += '<text x="' + X(t).toFixed(1) + '" y="' + (H - 6) + '" fill="#8b949e" font-size="11" text-anchor="' + (j === 0 ? "start" : j === 4 ? "end" : "middle") + '">' + d2(t) + "</text>";
  }
  series.forEach(function (s) {
    if (!s.pts.length) return;
    var d = s.pts.map(function (p, k) { return (k ? "L" : "M") + X(p[0]).toFixed(1) + " " + Y(p[1]).toFixed(1); }).join(" ");
    if (s.pts.length === 1) d += " l0.1 0";
    g += '<path d="' + d + '" fill="none" stroke="' + s.color + '" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>';
    var last = s.pts[s.pts.length - 1];
    g += '<circle cx="' + X(last[0]).toFixed(1) + '" cy="' + Y(last[1]).toFixed(1) + '" r="3" fill="' + s.color + '"/>';
  });
  var leg = series.length > 1 || opt.legend ? '<div class="legend">' + series.map(function (s) { return '<i class="' + s.lg + '"></i>' + esc(s.name); }).join("") + "</div>" : "";
  return '<svg class="chart" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' + esc(opt.label || "그래프") + '">' + g + "</svg>" + leg;
}

