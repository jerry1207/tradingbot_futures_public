"use strict";
var REFRESH = 60, left = REFRESH, timer = null;
// (2.3.0) controls: CSRF token from /api/data, unsaved settings per bot, open positions of the last render, modal / busy flags
var CSRF = "", FORM = {}, POS = {}, CTL = {}, MODAL = false, BUSY = false, MSG = {};
// (2.7.0) ACC = account snapshot of the last render (보유금 표시), MANUAL[bot][field] = typed by hand (no auto-fill)
var ACC = null, MANUAL = {};
function render(d) {
  LAST = d; ACC = d.account || null;
  if (!/futures/.test(d.version || "") || !d.bots || d.bots.some(function (b) { return b.kind !== "s7f" && b.kind !== "scalpf"; })) {
    document.getElementById("app").innerHTML = '<div class="card"><div class="warnbox">⚠️ 서버에서 <b>옛 봇보드 프로그램(버전 ' + esc(d.version || "?") +
      ')</b>이 아직 돌고 있어요. 화면 파일만 새것이라 옛 현물 봇이 보여요.<br>서버에서: <code>pkill -u $USER -f "botboard.py serve"; cd ~/botboard && ./setup.sh</code></div></div>';
    document.getElementById("updated").textContent = "업데이트 " + d.generated + " KST";
    return;
  }
  var h = '<nav class="tabs"><a href="#top">요약</a><a href="#scalpf">단타 선물</a><a href="#stock">주식</a><a href="#alloc">자산</a><a href="#pnl">기간별 손익</a>' + (d.archive && d.archive.length ? '<a href="#archive">보관함</a>' : "") + "</nav>";
  var c = d.combined || {};
  var G = (d.periods && d.periods.groups) || ["scalpf_real", "scalpf_hypo", "s7f_real"], MODE = (d.weekly && d.weekly.mode) || {};
  var s7 = (d.bots || []).filter(function (b) { return b.kind === "s7f" && b.installed; })[0];
  h += '<div id="top" class="grid">' + weeklyCard(d.weekly, G) + econCard(d.econ) + "</div>";
  h += accountCard(d.account, c);
  h += capitalCard(d.capital);
  h += allocationCard(d.allocation);
  h += stockCard(d.stock);
  h += '<div class="grid">' + d.bots.filter(function (b) { return !b.retired; }).map(futSummaryCard).join("") + "</div>";
  h += incomeCard(d.income);
  h += calCard(d.calendar, true);
  var w = c.wallet && !(d.account && d.account.available) ? '<div class="small">선물 지갑 (장부 추정) <b>' + usd(c.wallet.est) + "</b> · 시작 " + usd(c.wallet.start) + ' <span class="mut">· 정확한 잔고는 바이낸스 앱 선물 지갑에서 확인</span></div>' : "";
  var legacy = s7 ? '<div class="small">스윙(종료) 실현 ' + usd(s7.pnl, true) + (s7.open_n ? " · 상태 파일 보유 " + s7.open_n + "개" : "") + "<br>" + esc(s7.legacy_note || "") + "</div>" : "";
  h += '<div class="card"><h2>선물 합계 <span class="mut small">봇 기록 기준(수수료·펀딩 포함)</span></h2><div class="row"><span class="big">' + money(c.pnl) + '</span><span class="mut small">단타 실현 ' + usd(c.scalpf_pnl, true) +
    (num(c.scalpf_upnl) && c.scalpf_upnl ? " · 단타 미실현 " + usd(c.scalpf_upnl, true) : "") + (num(c.s7f_pnl) ? " · 스윙(종료) " + usd(c.s7f_pnl, true) : "") + "</span></div>" +
    legacy +
    '<div class="small mut">누적 펀딩 ' + usd(c.funding, true) + " · 누적 수수료 " + usd(-(c.fees || 0)) + " (손익에 이미 포함)</div>" + w +
    chart([{name: "합계 손익", color: "#58a6ff", lg: "lg1", pts: c.curve || []}], {zero: true, label: "선물 합계 손익"}) + "</div>";
  h += pnlCard(d.periods, MODE);
  INC = d.income;
  d.bots.forEach(function (b) { if (!b.retired) h += scalpfSection(b); });
  if (d.archive && d.archive.length) {
    h += '<div class="card" id="archive"><details><summary>보관함: 옛 현물 봇 (cron 꺼짐, 참고용)</summary>';
    d.archive.forEach(function (b) { h += b.kind === "scalp" ? scalpSection(b) : trendSection(b); });
    h += "</details></div>";
  }
  if (d.market_errors && d.market_errors.length) h += '<div class="card"><h3>시세 조회 경고</h3>' + d.market_errors.map(function (e) { return '<div class="err">' + esc(e) + "</div>"; }).join("") + "</div>";
  document.getElementById("app").innerHTML = h;
  document.getElementById("updated").textContent = "업데이트 " + d.generated + " KST";
}

function load() {
  var x = new XMLHttpRequest();
  x.open("GET", "/api/data", true);
  x.onload = function () {
    if (x.status === 401) { location.href = "/login"; return; }
    try { var d = JSON.parse(x.responseText); if (d.csrf) CSRF = d.csrf; render(d); }
    catch (e) { document.getElementById("updated").textContent = "표시 오류: " + e.message; }
  };
  x.onerror = function () { document.getElementById("updated").textContent = "서버에 연결 안 됨 (SSH 터널이 끊겼나요?)"; };
  x.send();
  left = REFRESH;
}
function tick() {
  if (paused()) { document.getElementById("countdown").textContent = MODAL || BUSY ? "처리 중 · 자동 새로고침 멈춤" : "설정 편집 중 · 자동 새로고침 멈춤"; return; }
  left -= 1;
  document.getElementById("countdown").textContent = left + "초 뒤 새로고침";
  if (left <= 0) load();
}
var app = document.getElementById("app");
app.addEventListener("click", onClick);
app.addEventListener("input", onInput);
app.addEventListener("change", onInput);
app.addEventListener("change", onPeriod);
document.addEventListener("keydown", function (e) { if (e.key === "Escape" && MODAL && !BUSY) closeModal(); });
load();
timer = setInterval(tick, 1000);
// (2.9.0) 홈 화면 앱(PWA): HTTPS(예: tailscale serve)에서만 서비스 워커 등록. 캐시는 안 해요 (sw.js 참고).
if ("serviceWorker" in navigator && window.isSecureContext) { navigator.serviceWorker.register("/sw.js").catch(function () {}); }
