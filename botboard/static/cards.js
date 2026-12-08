"use strict";
function statusBadges(b) {
  var h = "";
  if (b.mode) h += badge(b.mode, b.dry ? "b-dry" : "b-live");
  if (b.kill) h += b.kill.on ? badge("⛔ 킬 스위치 ON", "b-bad") : badge("작동 중", "b-ok");
  if (b.missed_run) h += badge("오늘 실행 기록 없음", "b-warn");
  if (b.errors && b.errors.length) h += badge("경고·오류 " + b.errors.length, "b-warn");
  return h;
}
function lastRun(b) {
  var h = "";
  if (b.plan) h += '<div class="small">최근 계획 <b>' + esc(b.plan.plan_id) + "</b> 일봉 · 생성 " + esc(b.plan.created) + " · " + badge(b.plan.status, "b-" + b.plan.level) + "</div>";
  if (b.last_proposal !== undefined) h += '<div class="small">마지막 제안: ' + esc(b.last_proposal || "아직 없음") + "</div>";
  if (b.last_log) h += '<div class="small mut">마지막 로그 ' + esc(b.last_log.t) + " · " + esc(b.last_log.msg) + "</div>";
  else h += '<div class="small mut">로그가 아직 없어요.</div>';
  return h;
}
function errorsBlock(b) {
  if (!b.errors || !b.errors.length) return '<div class="small mut">최근 로그에 오류 없음 ✅</div>';
  return b.errors.map(function (e) { return '<div class="err"><b>' + esc(e.t) + "</b> " + esc(e.msg) + "</div>"; }).join("");
}
function notes(b) {
  var h = "";
  if (b.kill && b.kill.on) h += '<div class="warnbox">⛔ 킬 스위치가 켜져 있어요: ' + esc(b.kill.why) + "</div>";
  if (b.missed_run) h += '<div class="warnbox">오늘 일봉(' + "09시 마감" + ") 실행 기록이 없어요. cron 과 logs/cron.log 를 확인하세요.</div>";
  if (b.config_found === false) h += '<div class="warnbox">config.json 이 없어요 (모드는 상태 파일로 추정).</div>';
  if (b.other_state_exists) h += '<div class="small mut">참고: 다른 모드의 상태 파일도 있어요. 지금은 ' + esc(b.state_file) + " 기준으로 보여 줘요.</div>";
  if (b.note) h += '<div class="warnbox">' + esc(b.note) + "</div>";
  if (b.error) h += '<div class="err">' + esc(b.error) + "</div>";
  return h;
}

function fr(x) { return num(x) ? '<span class="' + (x > 0.0005 ? "neg" : "") + '">' + (x * 100).toFixed(4) + "%</span>" : "-"; }
function fsettings(b) {
  if (!b.settings) return "";
  return '<div class="small mut">설정: ' + Object.keys(b.settings).map(function (k) { return esc(k) + "=" + esc(Array.isArray(b.settings[k]) ? b.settings[k].join("/") : b.settings[k]); }).join(" · ") + "</div>";
}
function fnotes(b) {
  var h = notes(b);
  if (b.coin_note) h += '<div class="warnbox">' + esc(b.coin_note) + "</div>";
  return h;
}

function futSummaryCard(b) {
  var h = '<div class="card"><h2>' + esc(b.name) + "</h2>";
  if (!b.installed) return h + '<div class="mut">' + esc(b.note || "설치 안 됨") + "</div></div>";
  h += "<div>" + statusBadges(b) + badge("롱 · " + (b.leverage || 1) + "배 격리", "") + "</div>";
  if (b.kind === "s7f") {
    if (num(b.equity)) h += '<div class="row"><span class="big">' + usd(b.equity) + "</span>" + pct(b.pnl_pct) + '<span class="mut small">시작 ' + usd(b.start_value) + " · 보유 " + (b.positions || []).length + "개</span></div>";
    else h += '<div class="small mut">' + esc(b.note || "") + "</div>";
  } else {
    var s = b.summary || {}, n = 0; Object.keys(s).forEach(function (k) { n += s[k].n; });
    h += '<div class="row"><span class="big">' + money(b.real_pnl || 0) + '</span><span class="mut small">실현 손익 · 봇 기록 기준(수수료·펀딩 포함) · 진행 중 ' + (b.positions || []).length + "건 · 제안 " + n + "건</span></div>";
  }
  return h + lastRun(b) + "</div>";
}

function s7fSection(b) {
  var h = '<section class="card" id="s7f"><h2>' + esc(b.name) + "</h2>" + statusBadges(b) + fnotes(b);
  if (!b.installed) return h + "</section>";
  h += lastRun(b) + fsettings(b) + settingsCard(b);
  if (b.equity_curve) h += "<h3>평가액 추이 (증거금 + 미실현, 매일 09시 선물 일봉 종가 + 지금)</h3>" + chart([{name: b.name, color: "#d2a8ff", lg: "lg3", pts: b.equity_curve}], {label: b.name + " 평가액"});
  h += incomeLine(INC, "s7f") + mismatchBox(INC, "s7f");
  POS.s7f = b.positions || [];
  if (b.positions) {
    h += '<div class="row small"><span>누적 펀딩 ' + money(b.funding_total) + "</span><span>누적 수수료 " + usd(-(b.fees_total || 0)) + "</span><span>사용 증거금 " + usd(b.margin_used) + "</span><span>장부 현금(대기) " + usd(b.cash) + "</span></div>";
    h += "<h3>보유 포지션 (롱)</h3>";
    if (!b.positions.length) h += '<div class="small mut">지금 열린 포지션이 없어요 (전부 USDT 대기).</div>';
    else h += table(["코인", "종료", "수량", "진입가", "현재가", "명목", "증거금", "미실현", "증거금 %", "청산 기준(종가)", "비상손절", "청산가", "펀딩", "신호일", "보유일"], b.positions.map(function (p, i) {
      var st = p.stop_state === "on" ? '<span class="pos">' + px(p.stop_trigger) + " ✓</span>" : p.stop_state === "dry" ? px(p.stop_trigger) + " (모의)" : '<span class="neg">⚠️ 없음</span>';
      return ["<b>" + esc(p.coin) + "</b>", {h: closeBtn("s7f", p, i), c: "l"}, qty(p.qty), px(p.entry), px(p.price), usd(p.value), usd(p.margin) + " ×" + esc(p.leverage), money(p.upnl), pct(p.upnl_pct),
        px(p.stop_line), st, num(p.liq_px) && p.liq_px > 0 ? px(p.liq_px) : "없음(1배)", money(p.funding), esc(p.signal_day || "-"), num(p.days_held) ? p.days_held + "일" : "-"];
    }));
  }
  if (b.signals) {
    h += '<h3>S7 신호 상태 (마지막 마감 선물 일봉 · 조건: 양봉, 몸통 ≥60%, 거래대금 ≥2배, 20일 최고 종가 돌파)</h3>' +
      table(["코인", "양봉", "몸통", "거래대금", "돌파", "펀딩(8h)", "신호", "봇 최근 판단"], b.signals.map(function (r) {
        if (r.error) return ["<b>" + esc(r.coin) + "</b>", "-", "-", "-", "-", fr(r.funding_rate), badge("조회 실패", "b-warn"), {h: esc(r.error), c: "wrap"}];
        var sig = r.holding ? badge("보유 중", "b-dry") : r.signal ? badge("✅ 진입 신호", "b-ok") : badge("신호 없음", "");
        return ["<b>" + esc(r.coin) + "</b>", r.green ? "O" : "X", r.body_pct + "%", r.vol_x + "배", r.breakout ? "O" : "X", fr(r.funding_rate), sig, {h: esc(r.plan || "-"), c: "wrap"}];
      }), [0, 7]);
  }
  if (b.trades) {
    h += "<h3>최근 거래</h3>";
    if (!b.trades.length) h += '<div class="small mut">아직 거래가 없어요.</div>';
    else h += table(["시각", "코인", "구분", "수량", "가격", "명목", "수수료", "펀딩", "손익(수수료 전)", "순손익"], b.trades.map(function (t) {
      var why = {signal: "", disaster_stop: " · 비상손절", closed_outside: " · 앱에서 정리", manual: " · 봇보드/수동 종료"}[t.reason];
      return [esc(t.t), "<b>" + esc(t.coin) + "</b>", (t.side === "BUY" ? '<span class="pos">롱 진입</span>' : '<span class="neg">청산</span>' + esc(why || "")) + (t.dry ? " (모의)" : ""),
        qty(t.qty), px(t.price), usd(t.usdt), (num(t.fees_trade) ? usd(-t.fees_trade) + ' <span class="mut small">(왕복)</span>' : num(t.fee) ? usd(-t.fee) : "-"), num(t.funding) ? money(t.funding) : "-",
        num(t.gross_usdt) ? money(t.gross_usdt) : "-", t.pnl_usdt === null ? "-" : "<b>" + money(t.pnl_usdt) + "</b> " + pct(t.pnl_pct) +
        (t.x_flag ? ' <span class="neg small">⚠️ ' + esc(t.x_flag.why) + (num(t.x_flag.exchange) ? " · 거래소 " + usd(t.x_flag.exchange, true) : "") + " → repair-journal</span>" : "") +
        (t.src && t.src !== "fills" ? ' <span class="mut small">(' + esc({order: "주문 기록 기준", position: "포지션 기준", income: "거래소 손익 기록 기준", ledger: "거래소 손익 기록 기준"}[t.src] || t.src) + ")</span>" : "")];
    }), [0, 1, 2]);
  }
  if (b.plan && b.plan.lines && b.plan.lines.length) h += "<details><summary>최근 계획 원문 보기</summary><pre class=\"lines\">" + esc(b.plan.lines.join("\n")) + "</pre></details>";
  h += "<h3>오류 / 경고 (로그)</h3>" + errorsBlock(b);
  return h + "</section>";
}

function scalpfSection(b) {
  var h = '<section class="card" id="scalpf"><h2>' + esc(b.name) + "</h2>" + statusBadges(b) + fnotes(b);
  if (!b.installed) return h + "</section>";
  h += lastRun(b) + fsettings(b) + settingsCard(b) + guardCard(b.btc_guard);
  POS.scalpf = b.positions || [];
  if (b.bad_sig) h += '<div class="warnbox">서명이 안 맞는 피드 메시지 ' + esc(b.bad_sig) + "건을 무시했어요.</div>";
  h += '<div class="row small"><span>실현 손익 <span class="mut">(봇 기록 기준, 수수료·펀딩 포함)</span> ' + money(b.real_pnl || 0) + "</span><span>미실현 " + money(b.upnl) + "</span><span>누적 펀딩 " + money(b.funding_total) + "</span><span>누적 수수료 " + usd(-(b.fees_total || 0)) + "</span><span>투입 중 " + usd(b.in_use) + "</span></div>";
  h += incomeLine(INC, "scalpf") + mismatchBox(INC, "scalpf");
  h += calCard(LAST && LAST.calendar, false);
  h += "<h3>진행 중 거래 · 걸린 주문</h3>";
  if (!b.positions || !b.positions.length) h += '<div class="small mut">진행 중인 거래가 없어요.</div>';
  else h += table(["코인", "종료", "상태", "금액", "수량", "진입가", "현재가", "손절", "익절", "남은 시간", "펀딩(8h)", "쌓인 펀딩", "미실현", "%"], b.positions.map(function (p, i) {
    var sl = p.sl_off ? '<span class="neg">꺼짐</span>' : p.status === "buy_open" ? px(p.stop) + " (체결 후)" : p.sl_on ? '<span class="pos">' + px(p.stop) + " ✓</span>" : p.mode === "dry" ? px(p.stop) + " (모의)" : '<span class="neg">' + px(p.stop) + " ⚠️</span>";
    var tp = p.tp_off ? '<span class="mut">꺼짐</span>' : p.status === "buy_open" ? px(p.tp) + " (체결 후)" : p.tp_on ? '<span class="pos">' + px(p.tp) + " ✓</span>" : p.mode === "dry" ? px(p.tp) + " (모의)" : '<span class="neg">' + px(p.tp) + " ⚠️</span>";
    if (p.edits && p.edits.length) { sl += ' <span class="mut" title="봇보드/수동 수정됨">✎</span>'; }
    return ["<b>" + esc(p.coin) + "</b>" + syncMark(p), {h: closeBtn("scalpf", p, i) + manageBtn(p, i), c: "l"}, esc(TST[p.status] || p.status), usd(p.usdt), qty(p.qty), px(p.entry) + (p.filled ? "" : " (지정가)"), px(p.price), sl, tp,
      num(p.hold_left_h) ? p.hold_left_h + "시간" : "-", fr(p.funding_rate), num(p.funding_paid) ? money(p.funding_paid) : "-", money(p.upnl), pct(p.upnl_pct)];
  }), [0, 1, 2]);
  var s = b.summary || {};
  h += "<h3>출처별 성적</h3>";
  var keys = Object.keys(s);
  if (!keys.length) h += '<div class="small mut">아직 제안이 없어요.</div>';
  else h += table(["출처", "제안", "거부", "매수", "패스", "만료", "가상 종료", "가상 승률", "가상 평균", "실제 종료", "실제 승률", "실제 평균", "실제 손익"], keys.map(function (k) {
    var x = s[k];
    return ["<b>" + esc(SRC[k] || k) + "</b>", x.n, x.refused, x.buy, x.pass, x.expired, x.hypo_closed,
      num(x.hypo_winrate) ? x.hypo_winrate + "%" : "-", pct(x.hypo_avg), x.real_closed, num(x.real_winrate) ? x.real_winrate + "%" : "-", pct(x.real_avg_pct), money(x.real_pnl)];
  }));
  h += '<div class="small mut">가상 = 제안대로 샀다면 (거부된 제안 제외). 실제 = 매수 버튼을 누른 거래(🤖 = 자동주문), 손익에 수수료와 펀딩 포함 (봇 기록 기준). 가상 $ = 제안마다 그때 금액(실제 매수 금액 → 제안 금액)으로 계산' + (b.dry ? " (지금은 모의 체결)" : "") + ".</div>";
  h += "<h3>누적 손익 ($)</h3>" + chart([{name: "실제 (버튼 매수)", color: "#3fb950", lg: "lg2", pts: b.real_curve || []},
    {name: "가상 (전부 샀다면)", color: "#d29922", lg: "lg4", pts: b.hypo_curve || []}], {zero: true, legend: true, label: "단타 선물 누적 손익"});
  h += realFillsCard(b.real_fills);
  h += "<h3>제안 일지 (최근 " + (b.proposals || []).length + "건 · " + esc(b.source_file || "") + ")</h3>";
  if (!b.proposals || !b.proposals.length) h += '<div class="small mut">기록이 없어요.</div>';
  else h += table(["시각", "출처", "코인", "진입", "손절", "익절", "펀딩", "결정", "거래", "결과(순손익)", "수수료 전 / 수수료 / 펀딩", "가상 결과", "메모"], b.proposals.map(function (p) {
    var t = p.trade || {}, hy = p.hypo || {};
    var res = t.status === "closed" ? esc(RES[t.exit_reason] || t.exit_reason || "") + " " + (num(t.pnl_usdt) ? money(t.pnl_usdt) + " " : "") + (num(t.pnl_pct) ? pct(t.pnl_pct) : "") : "-";
    var ff = t.status === "closed" ? (num(t.gross_usdt) ? money(t.gross_usdt) : "-") + " / " + (num(t.fees_usdt) ? usd(-t.fees_usdt) : "-") + " / " + (num(t.funding_usdt) ? money(t.funding_usdt) : "-") : "-";
    if (t.x_flag) ff += '<br><span class="neg small">⚠️ ' + esc(t.x_flag.why) + (num(t.x_flag.exchange) ? " · 거래소 " + usd(t.x_flag.exchange, true) : "") + " → repair-journal</span>";
    else if (t.x && t.status === "closed" && num(t.pnl_usdt) && Math.abs(t.x.net - t.pnl_usdt) >= 0.01) ff += '<br><span class="mut small">거래소 ' + usd(t.x.net, true) + "</span>";
    var hyp = hy.result ? esc(RES[hy.result] || hy.result) + " " + (num(hy.pnl_pct) ? pct(hy.pnl_pct) : "") : "-";
    var dc = {buy: "b-ok", pass: "", expired: "", refused: "b-bad", pending: "b-warn"}[p.decision] || "";
    var src = esc(SRC[p.src] || p.src) + (p.auto === "auto" || p.auto === "skipped" ? " 🤖" : "");
    return [esc(p.created), src, "<b>" + esc(p.coin) + "</b>", px(p.entry), px(p.stop), px(p.tp), fr(p.funding_rate), badge(DEC[p.decision] || p.decision, dc),
      t.status ? esc(TST[t.status] || t.status) : "-", res, ff, hyp, {h: esc(p.refusal || p.reason || ""), c: "wrap"}];
  }), [0, 1, 2, 12]);
  h += "<h3>오류 / 경고 (로그)</h3>" + errorsBlock(b);
  return h + "</section>";
}

// (2.9.0) 실전 체결 대조: 단타봇F real_trades.csv (바이낸스 userTrades·수수료·펀딩 기준). 저널(가상)과 비교용
var RREASON = {tp: "익절", sl: "손절", timeout: "시간 정리", manual: "수동"};
function realFillsCard(v) {
  var h = "<h3>실전 체결 (바이낸스 체결 기준)</h3>";
  if (!v || !v.available) return h + '<div class="small mut">' + esc((v && v.note) || "실전 체결 기록이 아직 없어요.") + "</div>";
  var t = v.total || {};
  h += '<div class="row small"><span>종료 ' + esc(t.n) + "건 · 승률 " + (num(t.winrate) ? t.winrate + "%" : "-") + "</span><span>순손익 " + money(t.net) +
    "</span><span>수수료 전 " + money(t.gross) + "</span><span>수수료 " + usd(-(t.fees || 0)) + "</span><span>펀딩 " + money(t.funding) +
    "</span><span>평균 " + pct(t.avg_pct) + "</span><span>진행 중 " + esc(v.open) + " · 미체결 " + esc(v.unfilled) + "</span></div>";
  h += '<div class="small mut">진입 미끄러짐 평균 ' + (num(v.avg_slip_pct) ? v.avg_slip_pct.toFixed(3) + "%" : "-") +
    (v.diff_n ? " · 봇 기록과 $0.05 이상 차이 " + esc(v.diff_n) + "건 (" + usd(v.diff_sum, true) + ")" : " · 봇 기록과 차이 없음") +
    (v.from_bot ? " · 체결 내역을 못 읽어 봇 기록 사용 " + esc(v.from_bot) + "건" : "") +
    " · 갱신 " + esc(v.updated || "-") + ' · <a href="/api/real_trades.csv">CSV 받기</a></div>';
  if (v.per_day && v.per_day.length) h += table(["날짜(KST)", "건수", "승", "승률", "순손익", "수수료", "펀딩"], v.per_day.map(function (d) {
    return [esc(d.day), d.n, d.wins, num(d.winrate) ? d.winrate + "%" : "-", money(d.net), usd(-(d.fees || 0)), money(d.funding)];
  }), [0]);
  if (v.recent && v.recent.length) h += '<details><summary class="small">최근 체결 ' + v.recent.length + "건</summary>" +
    table(["진입(KST)", "코인", "상태", "제안가", "체결가", "차이", "종료", "청산가", "수수료 전", "수수료", "순손익", "%", "봇 기록 차"], v.recent.map(function (r) {
      return [esc((r.entry_kst || "").replace("T", " ").slice(5, 16)), "<b>" + esc(r.coin) + "</b>", esc(r.status), px(r.planned_entry), px(r.entry_px),
        num(r.entry_slip_pct) ? pct(r.entry_slip_pct) : "-", esc(RREASON[r.exit_reason] || r.exit_reason || "-"), px(r.exit_px), money(r.gross_usdt),
        num(r.fees_usdt) ? usd(-r.fees_usdt) : "-", money(r.net_usdt), pct(r.net_pct), num(r.diff_usdt) && Math.abs(r.diff_usdt) >= 0.01 ? money(r.diff_usdt) : "-"];
    }), [0, 1, 2]) + "</details>";
  return h;
}

function summaryCard(b) {
  var h = '<div class="card"><h2>' + esc(b.name) + "</h2>";
  if (!b.installed) return h + '<div class="mut">' + esc(b.note || "설치 안 됨") + "</div></div>";
  h += "<div>" + statusBadges(b) + "</div>";
  if (b.kind !== "scalp" && num(b.equity)) h += '<div class="row"><span class="big">' + usd(b.equity) + "</span>" + pct(b.pnl_pct) + '<span class="mut small">시작 ' + usd(b.start_value) + "</span></div>";
  if (b.kind === "scalp") {
    var s = b.summary || {}, n = 0; Object.keys(s).forEach(function (k) { n += s[k].n; });
    h += '<div class="row"><span class="big">' + money(b.real_pnl || 0) + '</span><span class="mut small">매수한 거래 실현 손익 · 제안 ' + n + "건</span></div>";
  }
  return h + lastRun(b) + "</div>";
}

function trendSection(b) {
  var h = '<section class="card" id="' + b.kind + '"><h2>' + esc(b.name) + "</h2>" + statusBadges(b) + notes(b);
  if (!b.installed) return h + "</section>";
  h += lastRun(b);
  if (b.settings) h += '<div class="small mut">설정: ' + Object.keys(b.settings).map(function (k) { return esc(k) + "=" + esc(b.settings[k]); }).join(" · ") + "</div>";
  if (b.equity_curve) {
    h += "<h3>평가액 추이 (매일 09시 일봉 종가 기준 + 지금)</h3>" + chart([{name: b.name, color: b.kind === "c4" ? "#58a6ff" : "#d2a8ff", lg: b.kind === "c4" ? "lg1" : "lg3", pts: b.equity_curve}], {label: b.name + " 평가액"});
  }
  if (b.positions) {
    h += "<h3>보유 코인 (현금 " + usd(b.cash) + ")</h3>";
    if (!b.positions.length) h += '<div class="small mut">지금 보유 중인 코인이 없어요 (전부 USDT 대기).</div>';
    else {
      var head = ["코인", "수량", "진입가", "현재가", "평가액", "미실현 손익", "%"];
      if (b.kind === "s7") head = head.concat(["손절선(종가)", "신호일", "보유일"]);
      h += table(head, b.positions.map(function (p) {
        var r = ["<b>" + esc(p.coin) + "</b>", qty(p.qty), px(p.entry), px(p.price), usd(p.value), money(p.upnl), pct(p.upnl_pct)];
        if (b.kind === "s7") r = r.concat([px(p.stop_line), esc(p.signal_day || "-"), num(p.days_held) ? p.days_held + "일" : "-"]);
        return r;
      }));
    }
  }
  if (b.kind === "c4" && b.sma) {
    h += "<h3>SMA" + esc(b.sma_days) + " 상태 (마지막 마감 일봉)</h3>" + table(["코인", "종가", "SMA" + b.sma_days, "거리", "상태", "봇 최근 판단"], b.sma.map(function (r) {
      if (r.error) return ["<b>" + esc(r.coin) + "</b>", "-", "-", "-", badge("조회 실패", "b-warn"), {h: esc(r.error), c: "wrap"}];
      return ["<b>" + esc(r.coin) + "</b>", px(r.close), px(r.sma), pct(r.dist_pct),
        r.above === null ? badge("데이터 부족", "b-warn") : r.above ? badge("▲ 위 (보유)", "b-ok") : badge("▼ 아래 (현금)", "b-bad"), {h: esc(r.plan || "-"), c: "wrap"}];
    }), [0, 5]);
  }
  if (b.kind === "s7" && b.signals) {
    h += '<h3>S7 신호 상태 (마지막 마감 일봉 · 조건: 양봉, 몸통 ≥60%, 거래대금 ≥2배, 20일 최고 종가 돌파)</h3>' +
      table(["코인", "양봉", "몸통", "거래대금", "돌파", "신호", "봇 최근 판단"], b.signals.map(function (r) {
        if (r.error) return ["<b>" + esc(r.coin) + "</b>", "-", "-", "-", "-", badge("조회 실패", "b-warn"), {h: esc(r.error), c: "wrap"}];
        var sig = r.holding ? badge("보유 중", "b-dry") : r.signal ? badge("✅ 진입 신호", "b-ok") : badge("신호 없음", "");
        return ["<b>" + esc(r.coin) + "</b>", r.green ? "O" : "X", r.body_pct + "%", r.vol_x + "배", r.breakout ? "O" : "X", sig, {h: esc(r.plan || "-"), c: "wrap"}];
      }), [0, 6]);
  }
  if (b.trades) {
    h += "<h3>최근 거래</h3>";
    if (!b.trades.length) h += '<div class="small mut">아직 거래가 없어요.</div>';
    else h += table(["시각", "코인", "구분", "수량", "가격", "금액", "실현 손익"], b.trades.map(function (t) {
      return [esc(t.t), "<b>" + esc(t.coin) + "</b>", (t.side === "BUY" ? '<span class="pos">매수</span>' : '<span class="neg">매도</span>') + (t.dry ? " (모의)" : ""),
        qty(t.qty), px(t.price), usd(t.usdt), t.pnl_usdt === null ? "-" : money(t.pnl_usdt) + " " + pct(t.pnl_pct)];
    }), [0, 1, 2]);
  }
  if (b.plan && b.plan.lines && b.plan.lines.length) h += "<details><summary>최근 계획 원문 보기</summary><pre class=\"lines\">" + esc(b.plan.lines.join("\n")) + "</pre></details>";
  h += "<h3>오류 / 경고 (로그)</h3>" + errorsBlock(b);
  return h + "</section>";
}

var INC = null;
var SRC = {assistant: "피코", screener: "스크리너", "assistant·auto": "피코 🤖자동"};
var DEC = {buy: "매수", pass: "패스", expired: "만료", refused: "거부", pending: "대기", skipped: "건너뜀"};
var RES = {tp: "익절", stop: "손절", timeout: "시간초과", unfilled: "미체결", pending: "대기", open: "진행 중", stopped: "수동 정리", dust: "소액", stop_now: "즉시 손절", tp_now: "즉시 익절", closed_outside: "앱에서 정리", manual: "봇보드/수동 종료"};
var TST = {sending: "주문 중", buy_open: "매수 대기", unprotected: "⚠️보호 주문 없음", protected: "보유 (손절/익절 걸림)", closing: "정리됨 · 체결 기록 확인 중", closed: "종료", cancelled: "취소", error: "오류"};

function scalpSection(b) {
  var h = '<section class="card" id="scalp"><h2>' + esc(b.name) + "</h2>" + statusBadges(b) + notes(b);
  if (!b.installed) return h + "</section>";
  h += lastRun(b);
  if (b.settings) h += '<div class="small mut">설정: ' + Object.keys(b.settings).map(function (k) { return esc(k) + "=" + esc(b.settings[k]); }).join(" · ") + "</div>";
  if (b.bad_sig) h += '<div class="warnbox">서명이 안 맞는 피드 메시지 ' + esc(b.bad_sig) + "건을 무시했어요.</div>";
  var s = b.summary || {};
  h += "<h3>출처별 성적</h3>";
  var keys = Object.keys(s);
  if (!keys.length) h += '<div class="small mut">아직 제안이 없어요.</div>';
  else h += table(["출처", "제안", "거부", "매수", "패스", "만료", "가상 종료", "가상 승률", "가상 평균", "실제 종료", "실제 승률", "실제 평균", "실제 손익"], keys.map(function (k) {
    var x = s[k];
    return ["<b>" + esc(SRC[k] || k) + "</b>", x.n, x.refused, x.buy, x.pass, x.expired, x.hypo_closed,
      num(x.hypo_winrate) ? x.hypo_winrate + "%" : "-", pct(x.hypo_avg), x.real_closed, num(x.real_winrate) ? x.real_winrate + "%" : "-", pct(x.real_avg_pct), money(x.real_pnl)];
  }));
  h += '<div class="small mut">가상 = 제안대로 샀다면 (거부된 제안 제외, 수수료·슬리피지 0.3% 차감). 실제 = 매수 버튼을 누른 거래' + (b.dry ? " (지금은 모의 체결)" : "") + ".</div>";
  h += "<h3>누적 손익 ($)</h3>" + chart([{name: "실제 (버튼 매수)", color: "#3fb950", lg: "lg2", pts: b.real_curve || []},
    {name: "가상 (전부 샀다면)", color: "#d29922", lg: "lg4", pts: b.hypo_curve || []}], {zero: true, legend: true, label: "단타 누적 손익"});
  h += "<h3>진행 중 거래</h3>";
  if (!b.positions || !b.positions.length) h += '<div class="small mut">진행 중인 거래가 없어요.</div>';
  else h += table(["코인", "상태", "수량", "진입가", "현재가", "손절", "익절", "미실현", "%"], b.positions.map(function (p) {
    return ["<b>" + esc(p.coin) + "</b>", esc(TST[p.status] || p.status), qty(p.qty), px(p.entry), px(p.price), px(p.stop), px(p.tp), money(p.upnl), pct(p.upnl_pct)];
  }), [0, 1]);
  h += "<h3>제안 일지 (최근 " + (b.proposals || []).length + "건 · " + esc(b.source_file || "") + ")</h3>";
  if (!b.proposals || !b.proposals.length) h += '<div class="small mut">기록이 없어요.</div>';
  else h += table(["시각", "출처", "코인", "진입", "손절", "익절", "결정", "거래", "결과", "가상 결과", "메모"], b.proposals.map(function (p) {
    var t = p.trade || {}, hy = p.hypo || {};
    var res = t.status === "closed" ? esc(RES[t.exit_reason] || t.exit_reason || "") + " " + (num(t.pnl_pct) ? pct(t.pnl_pct) : "") : "-";
    var hyp = hy.result ? esc(RES[hy.result] || hy.result) + " " + (num(hy.pnl_pct) ? pct(hy.pnl_pct) : "") : "-";
    var dc = {buy: "b-ok", pass: "", expired: "", refused: "b-bad", pending: "b-warn"}[p.decision] || "";
    return [esc(p.created), esc(SRC[p.src] || p.src), "<b>" + esc(p.coin) + "</b>", px(p.entry), px(p.stop), px(p.tp), badge(DEC[p.decision] || p.decision, dc),
      t.status ? esc(TST[t.status] || t.status) : "-", res, hyp, {h: esc(p.refusal || p.reason || ""), c: "wrap"}];
  }), [0, 1, 2, 10]);
  h += "<h3>오류 / 경고 (로그)</h3>" + errorsBlock(b);
  return h + "</section>";
}

// ---------- Binance-app style asset card (2.1.0): whole USDT-M futures wallet, from 단타봇F's account snapshot
function pnlCell(label, p) {
  if (!p) return '<div class="kv"><span class="mut small">' + esc(label) + '</span><b>-</b></div>';
  return '<div class="kv"><span class="mut small">' + esc(label) + (p.partial ? " *" : "") + "</span><b>" + money(p.pnl) + "</b> " + pct(p.pct) + "</div>";
}
function accountCard(a, c) {
  var h = '<div class="card acct"><h2>선물 계좌 자산 <span class="mut small">USDT-M · 스윙F+단타F 공용 지갑 · 손익 = 지갑 기준(입금 제외, 평가손익 포함)</span></h2>';
  if (!a || !a.available) {
    h += c && c.wallet ? '<div class="row"><span class="big">' + usd(c.wallet.est) + '</span><span class="mut small">장부 추정 · 시작 ' + usd(c.wallet.start) + "</span></div>" : "";
    h += '<div class="small mut">' + (a && a.error ? esc(a.error) + " · " : "") + "아직 계좌 스냅샷이 없어요. 단타봇F 1.1.2 의 1분 tick 이 5분 안에 만들어요" +
      (c && c.wallet ? " (그 전까지는 위 장부 추정값)" : "") + ".</div>";
    return h + "</div>";
  }
  h += '<div class="row"><span class="mut small">총 자산(마진 잔고)</span></div><div class="row"><span class="big xl">' + usd(a.equity) + "</span>" +
    (a.today ? '<span class="small">오늘 ' + money(a.today.pnl) + " " + pct(a.today.pct) + "</span>" : "") + "</div>";
  h += '<div class="kvs">' +
    '<div class="kv"><span class="mut small">지갑 잔고</span><b>' + usd(a.wallet) + "</b></div>" +
    '<div class="kv"><span class="mut small">미실현 손익</span><b>' + money(a.upnl) + "</b></div>" +
    '<div class="kv"><span class="mut small">사용 가능</span><b>' + usd(a.available_balance) + "</b></div>" +
    pnlCell("오늘 손익", a.today) + pnlCell("7일 손익", a.d7) + pnlCell("30일 손익", a.d30) + pnlCell("누적 손익 (" + (a.since || "").slice(5, 10) + "~)", a.total) + "</div>";
  if (a.stale) h += '<div class="warnbox">계좌 스냅샷이 ' + esc(a.age_min) + "분 전 거예요. 단타봇F tick(cron) 이 도는지 확인하세요.</div>";
  if (a.error) h += '<div class="small mut">최근 스냅샷 오류: ' + esc(a.error) + " (이전 값 표시)</div>";
  var cs = [{name: "총 자산", color: "#f0b90b", lg: "lg5", pts: a.equity_curve || []}];
  if (a.equity_curve_adj && a.equity_curve_adj.length) cs.push({name: "출금 보정 (총 자산 + 출금 − 입금)", color: "#3fb950", lg: "lg2", pts: a.equity_curve_adj});
  h += chart(cs, {label: "총 자산 추이"});
  if (cs.length > 1) h += '<div class="small mut">출금한 돈은 거래 손실이 아니에요. 초록 선은 출금액을 더해서 거래 성과만 보여 줘요 (노란 선은 지갑에 남은 돈).</div>';
  if (a.daily && a.daily.length) h += '<div class="days">' + a.daily.map(function (d) {
    return '<div class="day"><span class="mut small">' + esc(d.day) + (d.partial ? "*" : "") + "</span>" + money(d.pnl) + "</div>"; }).join("") + "</div>";
  var tr = a.transfers_recent && a.transfers_recent.length ? " · 최근 이체 " + a.transfers_recent.map(function (x) { return esc(x.t.slice(5)) + " " + usd(x.amount, true); }).join(", ") : "";
  h += '<div class="small mut">지갑 기준 손익 = 자산 변화 − 순입금(입금·출금·이체 ' + usd(a.net_transfers_total, true) + ")" + tr + " · 오늘 기준 " + esc(a.today_reset) +
    " · 스냅샷 " + esc(a.time) + " (5분마다)" + ([a.today, a.d7, a.d30, a.total].some(function (p) { return p && p.partial; }) ? " · * 기록 시작(" + esc(a.since) + ") 이후만" : "") + "</div>";
  return h + "</div>";
}


// ---------- (2.8.0) 자금 · 출금: 시작 자본, 잔고, 출금 기록, 진짜 누적 손익, 출금 안내
var CF = {type: "w", date: "", amount: "", kind: "monthly", memo: "", start: ""}, CFD = false, CAPMSG = null, CAPBUSY = false, CAPD = null;
var AL = {realty: "", stock: "", usd: "", label: ""}, ALD = false, ALMSG = null;
function ym2(ym) { return ym.slice(0, 4) + "." + ym.slice(5); }
function capitalCard(c) {
  CAPD = c || null;
  if (!c) return "";
  var h = '<div class="card capital" id="capital"><h2>자금 · 출금 <span class="mut small">시작 자본·출금 기록으로 진짜 누적 손익 계산 (출금은 손실이 아니에요)</span></h2>';
  if (c.error && c.start == null) return h + '<div class="err">' + esc(c.error) + "</div></div>";
  if (c.error) h += '<div class="warnbox">' + esc(c.error) + "</div>";
  h += '<div class="kvs">' +
    '<div class="kv"><span class="mut small">시작 자본' + (c.deposits_total ? " (+추가 입금 " + usd(c.deposits_total) + ")" : "") + "</span><b>" + usd(c.invested) + "</b></div>" +
    '<div class="kv"><span class="mut small">현재 잔고 (마진 잔고)</span><b>' + (num(c.balance) ? usd(c.balance) : "-") + "</b></div>" +
    '<div class="kv"><span class="mut small">총 출금</span><b>' + usd(c.withdrawn_total) + "</b></div>" +
    '<div class="kv"><span class="mut small">잔고 + 출금</span><b>' + (num(c.total) ? usd(c.total) : "-") + "</b></div>" +
    '<div class="kv"><span class="mut small">진짜 누적 손익</span><b>' + (num(c.pnl) ? money(c.pnl) + " " + pct(c.pnl_pct) : "-") + "</b></div>" +
    '<div class="kv"><span class="mut small">목표 (시작의 2배)</span><b>' + usd(c.target) + (num(c.target_progress) ? ' <span class="mut small">' + c.target_progress.toFixed(0) + "%</span>" : "") + "</b></div></div>";
  if (!num(c.balance)) h += '<div class="small mut">계좌 스냅샷이 아직 없어서 잔고를 못 불러왔어요 (5분 안에 생겨요).</div>';
  var g = c.suggest;
  if (g) {
    h += '<div class="guide"><b>출금 안내</b> ';
    var parts = [];
    if (g.monthly_owed > 0 || g.monthly_taken > 0) parts.push("월 정기: 지난 달들 이익의 50% 합계 " + usd(g.monthly_owed) + " − 이미 출금(월 정기) " + usd(g.monthly_taken) + " = " + usd(g.monthly_left));
    if (g.target_reached && !g.target_done) parts.push("🎯 목표 달성! 잔고의 20% = " + usd(g.target_amount));
    else if (g.target_reached) parts.push("목표 달성 출금은 이미 기록했어요");
    h += parts.length ? parts.map(esc).join("<br>") : esc(g.history_note || "지금 제안할 출금은 없어요.");
    h += '<div class="big2">지금 제안 출금액 ' + usd(g.amount) + (g.pnl_capped ? ' <span class="warn small">(진짜 누적 손익까지만)</span>' : "") + (g.capped ? ' <span class="warn small">(안전 한도로 줄임)</span>' : "") + "</div>";
    var sw = c.safe;
    h += sw ? '<div class="small mut">안전 출금 한도 ' + usd(sw.safe) + " = 지금 보유금 " + usd(sw.usable) + " − 단타 필요 증거금 " + usd(sw.required) + " (1회 $" + sw.per_trade + " × 동시 " + sw.max_open + "건 × 1.01), 지갑에서 실제로 뺄 수 있는 돈(사용 가능 " + usd(sw.available) + ") 이내</div>"
      : '<div class="small mut">안전 한도를 계산할 수 없어요 (단타 설정이나 계좌 스냅샷 없음). 출금해도 단타 1회 × 동시 건수의 증거금은 지갑에 남겨 주세요.</div>';
    if (g.current_month) h += '<div class="small mut">이번 달 진행 중: 손익 ' + money(g.current_month.pnl) + (g.current_month.carry_in > 0 ? " (이월 손실 " + usd(g.current_month.carry_in) + " 먼저 메움)" : "") +
      " → 지금 끝나면 제안 " + usd(g.current_month.suggest) + " (이익이 난 달만, 월말에 확정)</div>";
    h += "</div>";
  }
  if (c.months && c.months.length) {
    h += "<h3>월별 손익 · 출금 제안</h3>" + table(["월", "월초→월말 잔고", "출금(+)·입금(−)", "월 손익", "이월 손실", "제안 (50%)"], c.months.slice(-8).map(function (m) {
      return [esc(ym2(m.ym)) + (m.done ? "" : " (진행 중)") + (m.partial ? "*" : ""), usd(m.base) + " → " + usd(m.end), usd(m.withdrawn - m.deposited, true), money(m.pnl), m.carry_out > 0 ? usd(m.carry_out) : "-", m.done || m.suggest > 0 ? usd(m.suggest) : "-"];
    })) + '<div class="small mut">월 손익 = 월말 잔고 − 월초 잔고 + 그 달 출금 − 그 달 입금. 선물 지갑 이체(바이낸스 TRANSFER)는 입금·출금으로 자동 반영해요. 손실 난 달은 다음 이익에서 먼저 메운 뒤 남는 이익의 50%만 제안하고, 제안은 진짜 누적 손익을 넘지 않아요. * = 잔고 기록이 그 달 중간부터 있어요.</div>';
  }
  if (c.exchange_note) h += '<div class="small mut">' + esc(c.exchange_note) + "</div>";
  h += '<div class="ctl"><h3>기록 추가 <span class="mut small">(직접 적은 값은 그대로 두고, 바이낸스 이체와 같은 달·같은 금액이면 한 번만 계산해요. 봇·거래소에는 아무 영향 없어요)</span></h3><div class="fields">' +
    '<label><span class="small mut">구분</span><select data-cf="type"><option value="w"' + (CF.type === "w" ? " selected" : "") + '>출금</option><option value="d"' + (CF.type === "d" ? " selected" : "") + ">추가 입금</option></select></label>" +
    '<label><span class="small mut">날짜 (KST)</span><input data-cf="date" type="date" max="' + esc(c.today) + '" value="' + esc(CF.date || c.today) + '"></label>' +
    '<label><span class="small mut">금액 (USD)</span><input data-cf="amount" type="number" inputmode="decimal" step="any" min="0.01" value="' + esc(CF.amount) + '"></label>' +
    (CF.type === "w" ? '<label><span class="small mut">출금 종류</span><select data-cf="kind">' + Object.keys(c.kinds || {}).map(function (k) { return '<option value="' + esc(k) + '"' + (CF.kind === k ? " selected" : "") + ">" + esc(c.kinds[k]) + "</option>"; }).join("") + "</select></label>" : "") +
    '<label><span class="small mut">메모</span><input data-cf="memo" type="text" maxlength="60" value="' + esc(CF.memo) + '" placeholder="예: 11월분 반"></label></div>';
  h += '<div class="small" data-capnote></div><div class="row"><button class="btn" data-act="cap-add"' + (CAPBUSY ? " disabled" : "") + ">" + (CAPBUSY ? "기록 중…" : "기록") + "</button></div>";
  if (CAPMSG) h += '<div class="' + (CAPMSG.ok ? "okbox" : "err") + '">' + esc(CAPMSG.text) + "</div>";
  h += "</div>";
  var rec = [].concat((c.withdrawals || []).map(function (e) { return ["출금", e]; }), (c.deposit_list || []).map(function (e) { return ["입금", e]; }))
    .sort(function (a, b) { return b[1].time_ms - a[1].time_ms; });
  if (rec.length) h += "<h3>기록</h3>" + table(["날짜", "구분", "금액", "메모", ""], rec.slice(0, 40).map(function (r) {
    var e = r[1];
    return [esc(e.date), r[0] + (r[0] === "출금" && c.kinds && c.kinds[e.kind] ? " · " + esc(c.kinds[e.kind]) : ""), usd(e.amount), esc(e.memo || ""),
      {h: '<button class="btn danger sm" data-act="cap-del" data-kind="' + (r[0] === "출금" ? "withdrawal" : "deposit") + '" data-id="' + esc(e.id) + '">삭제</button>', c: ""}];
  }), [0, 1, 3]);
  else h += '<div class="small mut">아직 기록한 출금이 없어요.</div>';
  h += '<div class="row small"><label class="small mut">시작 자본 수정 <input data-cf="start" type="number" step="any" min="1" style="width:110px" value="' + esc(CF.start) + '" placeholder="' + esc(c.start) + '"></label>' +
    '<button class="btn ghost sm" data-act="cap-start"' + (CAPBUSY ? " disabled" : "") + ">저장</button></div>";
  if (num(c.exchange_transfers)) h += '<div class="small mut">참고: 스냅샷에 쌓인 이체 순합계 ' + usd(c.exchange_transfers, true) + " (" + esc((c.exchange_since || "").slice(0, 10)) + "~). 월 표에는 이미 반영돼 있어요. 직접 적은 출금−입금 " + usd((c.withdrawn_total || 0) - (c.deposits_total || 0), true) + ".</div>";
  h += '<div class="small mut">진짜 누적 손익 = 현재 잔고 + 총 출금 − 시작 자본 − 추가 입금. 달력·기간별 손익은 거래 기록으로 계산해서 출금과 상관없어요. 목표(2배)는 (시작 자본 + 추가 입금) × 2 를 잔고 + 총 출금으로 판단해요.</div>';
  return h + "</div>";
}
function capNote() {
  var el = document.querySelector("[data-capnote]"), c = CAPD;
  if (!el || !c) return;
  var amt = parseFloat(CF.amount), sw = c.safe;
  if (CF.type !== "w" || !(amt > 0) || !sw) { el.innerHTML = ""; return; }
  el.innerHTML = amt > sw.safe + 1e-9 ? '<span class="warn">⚠️ 안전 출금 한도 ' + usd(sw.safe) + " 보다 커요. 이대로 빼면 단타가 1회 $" + sw.per_trade + " × 동시 " + sw.max_open + "건을 다 못 열 수 있어요 (이미 뺀 돈을 적는 거면 그대로 기록해도 돼요).</span>"
    : '<span class="pos">안전 한도 ' + usd(sw.safe) + " 이내예요.</span>";
}
function capOnInput(e) {
  var f = e.target.getAttribute && e.target.getAttribute("data-cf");
  if (!f) return false;
  CF[f] = e.target.value; CFD = !!(CF.amount || CF.memo || CF.start); CAPMSG = null;
  if (f === "type" && e.type === "change") rerender(); else capNote();
  return true;
}
function capPost(body, done) {
  if (CAPBUSY) return;
  CAPBUSY = true; rerender();
  post("/api/capital", Object.assign({csrf: CSRF}, body), function (r) {
    CAPBUSY = false; CAPMSG = {ok: !!r.ok, text: r.message || (r.ok ? "저장했어요." : "실패")};
    if (r.ok) { done && done(); load(); } else rerender();
  });
}
function capClick(act, el) {
  if (act === "cap-add") {
    var amt = Number(CF.amount);
    if (!(amt > 0)) { CAPMSG = {ok: false, text: "금액을 넣어 주세요."}; return rerender(); }
    var w = CF.type === "w", c = CAPD || {};
    if (!window.confirm((w ? "출금" : "입금") + " 기록: " + (CF.date || c.today) + " $" + amt.toFixed(2) + (CF.memo ? " (" + CF.memo + ")" : "") + "\n봇·거래소에는 영향 없고, 손익 계산에서 자금 이동으로만 빼요. 기록할까요?")) return;
    capPost({action: w ? "add_withdrawal" : "add_deposit", date: CF.date || c.today, amount: amt, memo: CF.memo, kind: w ? CF.kind : "other"},
      function () { CF.amount = ""; CF.memo = ""; CFD = !!CF.start; });
  } else if (act === "cap-del") {
    if (!window.confirm("이 기록을 지울까요? (잔고 + 출금 계산이 바뀌어요)")) return;
    capPost({action: "delete", kind: el.getAttribute("data-kind"), id: el.getAttribute("data-id")});
  } else if (act === "cap-start") {
    var x = Number(CF.start);
    if (!(x >= 1)) { CAPMSG = {ok: false, text: "시작 자본 금액을 넣어 주세요."}; return rerender(); }
    if (!window.confirm("시작 자본을 $" + x.toFixed(2) + " 로 바꿀까요? (진짜 누적 손익 기준이 바뀌어요)")) return;
    capPost({action: "set_start", start_capital: x}, function () { CF.start = ""; CFD = !!(CF.amount || CF.memo); });
  }
}

// ---------- (2.2) exchange-side P&L from the income ledger: realized (before fees) + commission + funding = net
var OWN = {s7f: "스윙(종료)", scalpf: "단타", other: "기타(앱 수동 등)", overlap: "⚠️ 겹침", all: "합계"};
function incomeCard(inc) {
  var h = '<div class="card"><h2>거래소 기준 손익 <span class="mut small">실현+펀딩, 수수료 별도 → 순손익 = 실현 + 펀딩 − 수수료 (바이낸스 income 기록)</span></h2>';
  if (!inc || !inc.available) {
    return h + '<div class="small mut">' + (inc && inc.error ? esc(inc.error) + " · " : "") + "아직 income 기록이 없어요. 단타봇F 1.3 의 tick 이 15분 안에 최근 30일치를 받아와요 (서버에서 바로: <code>cd ~/scalpbot_futures && .venv/bin/python scalpbot_futures.py income</code>).</div>" + mismatchBox(inc) + "</div>";
  }
  var P = inc.periods, owners = ["s7f", "scalpf", "other", "overlap"].filter(function (o) { return P.total[o] && P.total[o].n; });
  if (owners.length > 1) owners.push("all");
  h += table(["구분", "오늘", "7일", "30일", "누적 실현(수수료 전)", "누적 수수료", "누적 펀딩", "누적 순손익"], owners.map(function (o) {
    var t = P.total[o];
    return ["<b>" + esc(OWN[o]) + "</b>", money(P.today[o].net), money(P.d7[o].net), money(P.d30[o].net), money(t.realized), money(t.commission), money(t.funding),
      "<b>" + money(t.net) + "</b>" + (t.etc ? ' <span class="mut small">(기타 ' + usd(t.etc, true) + ")</span>" : "")];
  }));
  var sy = inc.sync || {}, s1 = sy.scalpf || sy.s7f || {};
  h += '<div class="small mut">오늘·7일·30일·누적 = 순손익. 오늘은 09시(KST) 시작 · 기록 시작 ' + esc(inc.first_kst || "-") + " · 마지막 동기화 " + esc(s1.time || "-") + " (15분마다)" +
    " · 스윙=스윙 코인, 단타=단타 거래 시간대(주문~종료+15분), 기타=그 밖의 코인. 입금·이체는 손익에서 빼요.</div>";
  ["scalpf", "s7f"].forEach(function (k) { if (sy[k] && sy[k].error) h += '<div class="small mut">' + esc(OWN[k]) + " 동기화 오류: " + esc(sy[k].error) + " (이전 기록 표시)</div>"; });
  h += mismatchBox(inc);
  if (inc.overlap) h += '<div class="warnbox">스윙 코인인데 단타 거래 시간대에도 잡힌 기록이 있어요 (겹침). 어느 봇 몫인지 확인이 필요해요.</div>';
  return h + "</div>";
}
function mismatchBox(inc, only) {
  var m = ((inc && inc.mismatch) || []).filter(function (x) { return !only || (x.bot || "scalpf") === only; });
  if (!m.length) return "";
  var CMD = {scalpf: "cd ~/scalpbot_futures && .venv/bin/python scalpbot_futures.py repair-journal", s7f: "cd ~/s7bot_futures && .venv/bin/python s7bot_futures.py repair-journal"};
  var bots = [];
  m.forEach(function (x) { var k = x.bot || "scalpf"; if (bots.indexOf(k) < 0) bots.push(k); });
  return '<div class="warnbox">⚠️ 일지 손익이 거래소 기록과 안 맞는 거래 ' + m.length + "건: " + m.slice(0, 6).map(function (x) {
    return '<span class="mut small">' + ((x.bot || "scalpf") === "s7f" ? "스윙" : "단타") + "</span> <b>" + esc(x.coin) + "</b> " + esc(x.exit_kst || "") + " 일지 " + usd(x.journal, true) + (num(x.exchange) ? " / 거래소 " + usd(x.exchange, true) : "") + " (" + esc(x.why) + ")";
  }).join(" · ") + (m.length > 6 ? " …" : "") + "<br>서버에서 " + bots.map(function (k) { return "<code>" + CMD[k] + "</code>"; }).join(" / ") + " (미리보기) → 맞으면 <code>--apply</code></div>";
}
function incomeLine(inc, kind) {
  if (!inc || !inc.available) return "";
  var t = inc.periods.total[kind], w = inc.periods.d7[kind];
  if (!t || !t.n) return '<div class="small mut">거래소 기준(income 기록): 아직 이 봇 몫의 기록이 없어요.</div>';
  return '<div class="row small"><span><b>거래소 기준 누적</b> 실현(수수료 전) ' + money(t.realized) + "</span><span>수수료 " + money(t.commission) + "</span><span>펀딩 " + money(t.funding) +
    "</span><span><b>순손익 " + money(t.net) + "</b></span><span class=\"mut\">7일 순손익 " + money(w.net) + " · " + esc(inc.first_kst || "") + "~</span></div>";
}

// ---------- (2.3.0) settings card + close buttons
var FIELDS = {
  s7f: [{k: "leverage", t: "추후 배율", kind: "lev"}, {k: "max_order_usdt", t: "1회 한도 (USDT)"}, {k: "capital_usdt", t: "자본 (USDT)"}, {k: "budget_cap_usdt", t: "총 한도 (USDT)"}],
  scalpf: [{k: "per_trade_usdt", t: "1회 금액 (USDT)"}, {k: "daily_budget_usdt", t: "하루 한도 (USDT)"}, {k: "total_cap_usdt", t: "총 한도 (USDT)"}, {k: "max_open_trades", t: "동시 건수", kind: "int"}]
};
function fval(bot, k) {
  var f = FORM[bot];
  if (f && Object.prototype.hasOwnProperty.call(f, k)) return f[k];
  var v = ((CTL[bot] || {}).values || {})[k];
  return v == null ? "" : String(v);
}
function capHint(bot) {
  var g = function (k) { return parseFloat(fval(bot, k)); };
  if (bot === "s7f") {
    var m = g("max_order_usdt"), c = g("capital_usdt"), b = g("budget_cap_usdt"), out = [];
    if (m > c) out.push("1회 한도 $" + m + " 가 자본 $" + c + " 보다 커요 → 자본도 같이 올려 주세요.");
    if (m > b) out.push("1회 한도 $" + m + " 가 총 한도 $" + b + " 보다 커요 → 총 한도도 같이 올려 주세요.");
    return out.join(" ");
  }
  var p = g("per_trade_usdt"), t = g("total_cap_usdt"), d = g("daily_budget_usdt"), o = [];
  var n = g("max_open_trades");
  if (p > t) o.push("1회 금액 $" + p + " 가 총 한도 $" + t + " 보다 커요 → 총 한도도 같이 올려 주세요.");
  if (num(p) && num(n) && num(t) && t > p * n + 1e-9) o.push("총 한도 $" + t + " 가 1회 × 동시 = $" + r2(p * n) + " 보다 커요 → $" + r2(p * n) + " 이하로 넣어 주세요.");
  if (p > d) o.push("1회 금액 $" + p + " 가 하루 한도 $" + d + " 보다 커요 → 하루 한도도 같이 올려 주세요.");
  return o.join(" ");
}
function r2(x) { return Math.round(x * 100) / 100; }
function fmtUsd(x) { return "$" + r2(x).toLocaleString("en-US", {maximumFractionDigits: 2}); }
// (2.7.0) 1회 금액·동시 건수를 바꾸면 총 한도 = 1회 × 동시, 하루 한도 = 1회 × (지금 하루 건수) 로 자동 (직접 고친 칸은 그대로)
function autoFill(bot, f, box) {
  if (bot !== "scalpf" || (f !== "per_trade_usdt" && f !== "max_open_trades")) return;
  var cur = (CTL[bot] || {}).values || {}, man = MANUAL[bot] || {};
  var p = parseFloat(fval(bot, "per_trade_usdt")), n = parseInt(fval(bot, "max_open_trades"), 10);
  if (!(p > 0) || !(n > 0)) return;
  var set = function (k, v) {
    FORM[bot] = FORM[bot] || {};
    if (parseFloat(cur[k]) === v) delete FORM[bot][k]; else FORM[bot][k] = String(v);
    if (!Object.keys(FORM[bot]).length) delete FORM[bot];
    var el = box && box.querySelector('[data-f="' + k + '"]');
    if (el) { el.value = String(v); var lab = el.closest("label"); if (lab) lab.className = FORM[bot] && Object.prototype.hasOwnProperty.call(FORM[bot], k) ? "dirty auto" : ""; }
  };
  if (!man.total_cap_usdt) set("total_cap_usdt", r2(p * n));
  if (f === "per_trade_usdt" && !man.daily_budget_usdt) {
    var cp = parseFloat(cur.per_trade_usdt), cd = parseFloat(cur.daily_budget_usdt);
    if (cp > 0 && cd > 0) set("daily_budget_usdt", r2(p * Math.max(1, Math.round(cd / cp))));
  }
}
function sizingBox(bot) {
  var c = CTL[bot] || {}, buf = c.buffer || 1.01, so = c.scalp_open || {usdt: 0, n: 0};
  var p = parseFloat(fval(bot, "per_trade_usdt")), n = parseInt(fval(bot, "max_open_trades"), 10);
  if (!(p > 0) || !(n > 0)) return "";
  var tot = r2(p * n), req = r2(p * n * buf), h = '<div class="sizing small">';
  h += "<div>총 한도(자동) = 1회 " + fmtUsd(p) + " × 동시 " + n + "건 = <b>" + fmtUsd(tot) + "</b> · 필요 증거금(1배, 수수료 여유 1%) <b>" + fmtUsd(req) + "</b></div>";
  var a = ACC;
  if (a && a.available && num(a.available_balance)) {
    var usable = r2(a.available_balance + (so.usdt || 0)), over = req > usable + 1e-9;
    h += '<div class="' + (over ? "neg" : "pos") + '">지금 보유금 <b>' + fmtUsd(usable) + "</b> = 사용 가능 " + fmtUsd(a.available_balance) + " + 단타 진행 중 " + (so.n || 0) + "건 " + fmtUsd(so.usdt || 0) +
      (over ? " → 필요 증거금보다 적어요. 저장하면 막혀요." : " → 여유 " + fmtUsd(usable - req)) + '</div><div class="mut">지갑 총자산 ' + fmtUsd(a.equity || 0) + " (스윙F와 공용) · " + esc(a.age_min != null ? a.age_min + "분 전 스냅샷" : "스냅샷") +
      " · 저장할 때 바이낸스에서 다시 확인해요 (금액을 늘릴 때만, 확인 실패 시 저장 안 함).</div>";
  } else {
    h += '<div class="warn">계좌 스냅샷이 없어서 보유금을 못 보여 줘요. 저장할 때 바이낸스에서 직접 확인해요 (확인 실패 시 저장 안 함).</div>';
  }
  return h + "</div>";
}
function settingsCard(b) {
  var c = b.controls;
  if (!c) return "";
  CTL[b.kind] = c;
  var bot = b.kind, h = '<div class="ctl" data-bot="' + bot + '"><h3>설정 <span class="mut small">(봇 config.json 의 금액·배율 항목만 바꿔요)</span></h3>';
  if (!c.available) return h + '<div class="small mut">config.json 이 없어서 여기서 바꿀 수 없어요.</div></div>';
  h += '<div class="fields">';
  FIELDS[bot].forEach(function (f) {
    var v = fval(bot, f.k), dirty = FORM[bot] && Object.prototype.hasOwnProperty.call(FORM[bot], f.k);
    h += '<label class="' + (dirty ? "dirty" : "") + '"><span class="small mut">' + esc(f.t) + "</span>";
    if (f.kind === "lev") h += '<select data-f="' + f.k + '">' + (c.leverage_choices || [1, 2]).map(function (x) { return '<option value="' + x + '"' + (String(x) === v ? " selected" : "") + ">" + x + "배</option>"; }).join("") + "</select>";
    else h += '<input data-f="' + f.k + '" type="number" inputmode="' + (f.kind === "int" ? "numeric" : "decimal") + '" step="' + (f.kind === "int" ? "1" : "any") + '" min="' + (f.kind === "int" ? 1 : c.usdt_min) + '" max="' + (f.kind === "int" ? 20 : c.usdt_max) + '" value="' + esc(v) + '">';
    h += "</label>";
  });
  if (bot === "scalpf") h += '<label><span class="small mut">배율</span><span class="fixed">1배 고정</span></label>';
  h += "</div>";
  h += '<div class="small mut">이미 열린 포지션의 배율과 크기는 그대로이고, 다음 신규 진입에만 적용돼요.</div>';
  if (bot === "s7f") {
    var sc = c.sleeve_cash || {}, ks = Object.keys(sc);
    h += '<div class="small mut">참고: 스윙 1회 증거금 = min(코인별 장부 현금 × 0.995, 1회 한도)' + (ks.length ? " · 지금 코인별 장부 현금 " + ks.map(function (k) { return esc(k) + " " + usd(sc[k]); }).join(" · ") : "") +
      ". 자본은 상태 파일을 처음 만들 때만 코인별 금액으로 나눠져요 (이미 있는 상태 파일의 현금은 안 바뀌어요). 2배는 같은 증거금으로 명목이 2배예요.</div>";
  } else {
    h += '<div data-sizing>' + sizingBox(bot) + "</div>";
    h += '<div class="small mut">하루 한도 = 하루 동안 새로 들어가는 금액 합계, 총 한도 = 동시에 들어가 있는 금액 합계, 동시 건수 = 미체결 진입 포함 진행 중 거래 수. 1회 금액·동시 건수를 바꾸면 총 한도와 하루 한도가 자동으로 따라가요 (직접 고친 칸은 그대로).</div>';
  }
  var hint = capHint(bot);
  h += '<div class="hint neg small" data-hint>' + esc(hint) + "</div>";
  var m = MSG[bot];
  h += '<div class="row"><button class="btn" data-act="save" data-bot="' + bot + '"' + (BUSY || hint || !FORM[bot] ? " disabled" : "") + ">" + (BUSY === bot ? "저장 중…" : "저장") + "</button>" +
    '<button class="btn ghost" data-act="reset" data-bot="' + bot + '"' + (FORM[bot] ? "" : " hidden") + '>되돌리기</button><span class="small warn" data-dirty' + (FORM[bot] ? "" : " hidden") + ">저장 안 된 변경 · 자동 새로고침 멈춤</span>" +
    (m ? '<span data-res class="small ' + (m.ok ? "pos" : "neg") + '">' + esc(m.text) + "</span>" : "") + "</div>";
  return h + "</div>";
}
function closeBtn(bot, p, i) {
  if (bot === "s7f" && p.closing) return '<span class="small warn">정리 중</span>';
  if (bot === "s7f" && p.pending_entry) return '<span class="small warn">확인 중</span>';
  if (bot === "scalpf" && (p.status === "sending" || p.status === "closing")) return '<span class="small warn">' + (p.status === "sending" ? "주문 중" : "정리 중") + "</span>";
  return '<button class="btn danger sm" data-act="close" data-bot="' + bot + '" data-i="' + i + '">' + (bot === "scalpf" && p.status === "buy_open" ? "취소" : "종료") + "</button>";
}
function onInput(e) {
  if (allocOnInput(e)) return;
  if (capOnInput(e)) return;
  var el = e.target, f = el.getAttribute && el.getAttribute("data-f");
  if (!f) return;
  var box = el.closest(".ctl"), bot = box && box.getAttribute("data-bot");
  if (!bot) return;
  var cur = ((CTL[bot] || {}).values || {})[f], v = el.value;
  FORM[bot] = FORM[bot] || {};
  if (String(cur) === v || (v !== "" && parseFloat(v) === parseFloat(cur))) delete FORM[bot][f]; else FORM[bot][f] = v;
  if (bot === "scalpf" && (f === "total_cap_usdt" || f === "daily_budget_usdt")) { MANUAL[bot] = MANUAL[bot] || {}; MANUAL[bot][f] = true; }
  if (!Object.keys(FORM[bot]).length) delete FORM[bot];
  delete MSG[bot];
  var lab = el.closest("label"); if (lab) lab.className = FORM[bot] && Object.prototype.hasOwnProperty.call(FORM[bot], f) ? "dirty" : "";
  autoFill(bot, f, box);
  var sz = box.querySelector("[data-sizing]"); if (sz) sz.innerHTML = sizingBox(bot);
  var hint = capHint(bot), hb = box.querySelector("[data-hint]"); if (hb) hb.textContent = hint;
  var sb = box.querySelector('[data-act="save"]'); if (sb) sb.disabled = !!(BUSY || hint || !FORM[bot]);
  var rb = box.querySelector('[data-act="reset"]'), dn = box.querySelector("[data-dirty]");
  if (rb) rb.hidden = !FORM[bot]; if (dn) dn.hidden = !FORM[bot];
  var mb = box.querySelector("[data-res]"); if (mb) mb.hidden = true;
  if (e.type === "change") rerender();
}
var LAST = null;
function rerender() { if (LAST) { var y = window.scrollY; render(LAST); window.scrollTo(0, y); } }
function post(path, body, cb) {
  var x = new XMLHttpRequest();
  x.open("POST", path, true);
  x.setRequestHeader("Content-Type", "application/json");
  x.setRequestHeader("X-CSRF-Token", CSRF);
  x.timeout = 150000;
  x.onload = function () {
    if (x.status === 401) { location.href = "/login"; return; }
    var r; try { r = JSON.parse(x.responseText); } catch (e) { r = {ok: false, message: "응답을 읽을 수 없어요 (HTTP " + x.status + ")"}; }
    cb(r, x.status);
  };
  x.onerror = function () { cb({ok: false, message: "서버에 연결 안 됨 (터널/네트워크 확인)"}, 0); };
  x.ontimeout = function () { cb({ok: false, message: "응답 시간 초과. 봇이 아직 처리 중일 수 있어요. 잠시 뒤 새로고침해서 확인해 주세요."}, 0); };
  x.send(JSON.stringify(body));
}
function save(bot) {
  if (BUSY || !FORM[bot]) return;
  var fields = {};
  Object.keys(FORM[bot]).forEach(function (k) { var v = FORM[bot][k]; fields[k] = v !== "" && isFinite(Number(v)) ? Number(v) : v; });
  BUSY = bot; rerender();
  post("/api/settings", {bot: bot, fields: fields, csrf: CSRF}, function (r) {
    BUSY = false;
    MSG[bot] = {ok: !!r.ok, text: r.message || (r.ok ? "저장했어요." : "저장 실패")};
    if (r.ok) { delete FORM[bot]; delete MANUAL[bot]; load(); } else rerender();
  });
}
function modalEl() {
  var m = document.getElementById("modal");
  if (!m) {
    m = document.createElement("div"); m.id = "modal"; m.className = "modal"; m.hidden = true;
    m.innerHTML = '<div class="box" role="dialog" aria-modal="true"><div class="mbody"></div><div class="mbtn"></div></div>';
    document.body.appendChild(m);
    m.addEventListener("click", onModalClick);
    m.addEventListener("input", function (e) { if (e.target.getAttribute && e.target.getAttribute("data-om")) omLive(); });
  }
  return m;
}
var PEND = null;
function openClose(bot, i) {
  var p = (POS[bot] || [])[i];
  if (!p || MODAL || BUSY) return;
  PEND = {bot: bot, coin: p.coin, pid: p.pid};
  var unfilled = bot === "scalpf" && p.status === "buy_open";
  var rows = [["봇", bot === "s7f" ? "스윙 선물" : "단타 선물"], ["코인", "<b>" + esc(p.coin) + "</b>" + (p.pid ? ' <span class="mut small">' + esc(p.pid) + "</span>" : "")],
    ["수량", qty(p.qty)], [bot === "s7f" ? "증거금" : "금액", bot === "s7f" ? usd(p.margin) + " ×" + esc(p.leverage) : usd(p.usdt)],
    ["진입가", px(p.entry) + (bot === "scalpf" && !p.filled ? " (미체결 지정가)" : "")], ["현재가", px(p.price)],
    ["미실현 손익", num(p.upnl) ? money(p.upnl) + " " + pct(p.upnl_pct) : "-"]];
  var h = "<h2>" + (unfilled ? "진입 주문 취소 확인" : "포지션 종료 확인") + "</h2><table>" + rows.map(function (r) { return '<tr><td class="l mut">' + r[0] + '</td><td class="l">' + r[1] + "</td></tr>"; }).join("") + "</table>";
  h += unfilled ? '<p class="warnbig">미체결 진입 주문을 취소합니다.</p><p class="small mut">그사이 일부라도 체결됐으면 그 수량은 시장가로 바로 정리해요.</p>'
    : '<p class="warnbig">시장가로 전량 종료합니다.</p><p class="small mut">봇이 걸어 둔 ' + (bot === "s7f" ? "비상손절" : "손절·익절") + " 주문을 먼저 취소하고, 봇이 산 수량만 reduceOnly 시장가로 팔아요. 앱에서 따로 산 수량은 그대로예요. 배율은 건드리지 않아요." + (p.mode === "dry" || p.stop_state === "dry" ? " (지금은 모의 모드라 실제 주문은 안 나가요.)" : "") + "</p>";
  var m = modalEl();
  m.querySelector(".mbody").innerHTML = h;
  m.querySelector(".mbtn").innerHTML = '<button class="btn ghost" data-m="cancel">취소</button><button class="btn danger" data-m="ok">' + (unfilled ? "주문 취소" : "종료") + "</button>";
  m.hidden = false; MODAL = true;
}
function closeModal() { var m = modalEl(); m.hidden = true; MODAL = false; PEND = null; }
function onModalClick(e) {
  var a = e.target.getAttribute && e.target.getAttribute("data-m");
  if (e.target.id === "modal" && !BUSY) return closeModal();
  if (!a) return;
  if (a === "cancel" || a === "done") { if (BUSY) return; closeModal(); if (a === "done") load(); return; }
  if (onOmClick(a, e.target)) return;
  if (a === "ok" && PEND && PEND.kind !== "om" && !BUSY) {
    var m = modalEl(), job = PEND;
    BUSY = "close";
    m.querySelector(".mbtn").innerHTML = '<span class="small mut">봇에 종료 명령을 보내는 중… (보통 몇 초, 길면 1~2분)</span>';
    var body = {bot: job.bot, coin: job.coin, csrf: CSRF};
    if (job.bot === "scalpf" && job.pid) body.pid = job.pid;
    post("/api/close", body, function (r) {
      BUSY = false;
      m.querySelector(".mbody").innerHTML += '<div class="' + (r.ok ? "okbox" : "err") + '"><b>' + (r.ok ? "✅ 완료" : "⚠️ 실패") + "</b><br>" + esc(r.message || "") + "</div>";
      m.querySelector(".mbtn").innerHTML = '<button class="btn" data-m="done">닫기</button>';
      if (r.ok) load();
    });
  }
}
function onClick(e) {
  var el = e.target.closest ? e.target.closest("[data-act]") : null;
  if (!el) return;
  var act = el.getAttribute("data-act"), bot = el.getAttribute("data-bot");
  if (act.indexOf("cap-") === 0) capClick(act, el);
  else if (act === "alloc-save") saveAllocation();
  else if (act === "save") save(bot);
  else if (act === "reset") { delete FORM[bot]; delete MSG[bot]; delete MANUAL[bot]; rerender(); }
  else if (act === "close") openClose(bot, parseInt(el.getAttribute("data-i"), 10));
  else if (act === "manage") { if (!MODAL && !BUSY) omMain(parseInt(el.getAttribute("data-i"), 10)); }
  else if (act === "ptab") { PV.tab = el.getAttribute("data-tab"); rerender(); }
  else if (act === "cal") {
    var ym = el.getAttribute("data-ym");
    if (ym) { CAL.ym = ym; rerender(); }
  } else if (act === "caltip") {
    var was = el.classList.contains("on");
    (document.querySelectorAll(".cal-day.on") || []).forEach(function (x) { x.classList.remove("on"); });
    if (!was) el.classList.add("on");
  }
}
// ---------- (2.5.0) 주문 관리: 행마다 작은 '관리' 버튼 → 창(모달). 메인 표는 그대로, 불일치는 ⚠️ 하나만 (있을 때만)
var OMS = ["buy_open", "protected", "unprotected"];
function manageBtn(p, i) {
  if (OMS.indexOf(p.status) < 0 || !p.pid) return "";
  return ' <button class="btn ghost sm" data-act="manage" data-i="' + i + '" title="주문 관리 (익절·손절 수정/취소, 진입 취소)">관리</button>';
}
function syncMark(p) {
  return p.mismatch && p.mismatch.length ? ' <span class="syncw" title="' + esc("바이낸스 주문과 봇 기록이 달라요: " + p.mismatch.join(" / ")) + '">⚠️</span>' : "";
}
function rOf(e, sl, tp) { return num(e) && num(sl) && num(tp) && e > sl ? (tp - e) / (e - sl) : null; }
function pctFrom(x, e) { return num(x) && num(e) && e ? (x / e - 1) * 100 : null; }
function omBasis(p) { return num(p.fill_px) ? p.fill_px : p.entry; }
function omCalc(p, tp, sl) {
  var e = omBasis(p), filled = p.status !== "buy_open", ref = filled ? p.price : e, refn = filled ? "현재가" : "진입가", w = [], bad = [];
  if (num(sl) && num(ref) && sl >= ref) bad.push("롱 전용: 손절가는 " + refn + " " + px(ref) + " 보다 낮아야 해요.");
  if (num(tp) && num(ref) && tp <= ref) bad.push("롱 전용: 익절가는 " + refn + " " + px(ref) + " 보다 높아야 해요.");
  var r = rOf(e, sl, tp);
  if (num(r) && r < 1.3) w.push("익절이 " + r.toFixed(2) + "R 이에요 (규칙 A 1.3R 미만).");
  if (num(sl) && sl >= e) w.push("손절가가 진입가 이상 (이익 보전 손절).");
  if (!num(sl)) w.push("손절 없음: 가격이 내려가도 거래소가 자동 정리하지 않아요.");
  return {e: e, r: r, tpp: pctFrom(tp, e), slp: pctFrom(sl, e), warn: w, bad: bad};
}
function lvl(x, p0, r) { return num(x) ? px(x) + " " + pct(p0) + (num(r) ? ' <span class="mut">' + r.toFixed(2) + "R</span>" : "") : '<span class="neg">꺼짐</span>'; }
function omRows(rows) { return "<table>" + rows.map(function (r) { return '<tr><td class="l mut">' + r[0] + '</td><td class="l">' + r[1] + "</td></tr>"; }).join("") + "</table>"; }
function omMain(i, note) {
  var p = (POS.scalpf || [])[i];
  if (!p) return closeModal();
  PEND = {kind: "om", i: i, pid: p.pid, coin: p.coin};
  var c = omCalc(p, p.tp, p.stop), unf = p.status === "buy_open";
  var h = "<h2>주문 관리 · " + esc(p.coin) + ' <span class="mut small">' + esc(p.pid) + "</span></h2>";
  if (p.mismatch && p.mismatch.length) h += '<div class="warnbox">⚠️ 바이낸스 주문과 봇 기록이 달라요 (' + esc(p.mismatch_kst || "") + " KST 확인)<br>" + p.mismatch.map(esc).join("<br>") +
    '<br><span class="small">앱에서 바꾼 거라면: 원하는 값을 여기서 저장하면 봇이 거래소 주문을 그 값으로 다시 걸어요 (같은 값도 가능).</span></div>';
  h += omRows([["상태", esc(TST[p.status] || p.status) + (p.mode === "dry" ? " (모의)" : "")],
    ["진입가", px(c.e) + (unf ? " (미체결 지정가)" : " (체결)")], ["현재가", px(p.price)],
    ["지금 손절", lvl(p.stop, c.slp)], ["지금 익절", lvl(p.tp, c.tpp, c.r)]]
    .concat((num(p.orig_tp) && p.orig_tp !== p.tp) || (num(p.orig_stop) && p.orig_stop !== p.stop) ? [["제안 원래 값", '<span class="small mut">손절 ' + px(p.orig_stop) + " · 익절 " + px(p.orig_tp) + " (가상 A 계산은 원래 값 유지)</span>"]] : []));
  h += '<div class="fields om"><label>익절가<input data-om="tp" inputmode="decimal" value="' + (num(p.tp) ? esc(p.tp) : "") + '"></label>' +
    '<label>손절가<input data-om="sl" inputmode="decimal" value="' + (num(p.stop) ? esc(p.stop) : "") + '"></label></div>' +
    '<div class="small" data-omcalc></div>';
  if (note) h += '<div class="err">' + esc(note) + "</div>";
  if (p.edits && p.edits.length) h += '<details class="small"><summary>수정 기록 ' + p.edits.length + "건</summary>" + p.edits.map(function (e) { return '<div class="mut">' + esc(e.kst) + " · " + esc(e.what) + " (" + esc(e.src) + ")</div>"; }).join("") + "</details>";
  var m = modalEl();
  m.querySelector(".mbody").innerHTML = h;
  m.querySelector(".mbtn").innerHTML = '<button class="btn" data-m="om-preview">변경 확인…</button>' +
    '<button class="btn ghost" data-m="om-13r" title="익절 = 진입가 + 1.3 × (진입가 − 손절가)">1.3R 익절</button>' +
    (num(p.tp) ? '<button class="btn ghost" data-m="om-ask" data-a="cancel-tp">익절만 취소</button>' : "") +
    (num(p.stop) ? '<button class="btn ghost" data-m="om-ask" data-a="cancel-sl">손절만 취소</button>' : "") +
    (unf ? '<button class="btn danger" data-m="om-ask" data-a="cancel-entry">진입 주문 취소</button>' : "") +
    '<button class="btn ghost" data-m="cancel">닫기</button>';
  m.hidden = false; MODAL = true;
  omLive();
}
function omVal(k) { var el = modalEl().querySelector('[data-om="' + k + '"]'); if (!el) return null; var v = el.value.trim(); return v === "" ? null : Number(v); }
function omLive() {
  var p = (POS.scalpf || [])[PEND && PEND.i], box = modalEl().querySelector("[data-omcalc]");
  if (!p || !box) return;
  var tp = omVal("tp"), sl = omVal("sl");
  if ((tp !== null && !(tp > 0)) || (sl !== null && !(sl > 0))) { box.innerHTML = '<span class="neg">숫자를 넣어 주세요.</span>'; return; }
  var c = omCalc(p, tp, sl);
  box.innerHTML = "익절 " + (tp === null ? "-" : pct(c.tpp)) + " · 손절 " + (sl === null ? "-" : pct(c.slp)) + (num(c.r) ? " · <b>" + c.r.toFixed(2) + "R</b>" : "") + ' <span class="mut">(진입가 기준, 호가 단위 맞춤은 확인 단계에서)</span>' +
    c.bad.map(function (x) { return '<div class="neg">' + esc(x) + "</div>"; }).join("") + c.warn.map(function (x) { return '<div class="warn">' + esc(x) + "</div>"; }).join("");
}
function omBusy(text) { modalEl().querySelector(".mbtn").innerHTML = '<span class="small mut">' + esc(text) + "</span>"; }
function omResult(r) {
  var m = modalEl();
  m.querySelector(".mbody").innerHTML += '<div class="' + (r.ok ? "okbox" : "err") + '"><b>' + (r.ok ? "✅ 완료" : "⚠️ 실패") + "</b><br>" + esc(r.message || "") + "</div>";
  m.querySelector(".mbtn").innerHTML = '<button class="btn" data-m="done">닫기</button>';
}
function omPreview() {
  var p = (POS.scalpf || [])[PEND.i], tp = omVal("tp"), sl = omVal("sl");
  if (!p) return;
  var body = {bot: "scalpf", pid: p.pid, action: "preview", csrf: CSRF};
  if (tp !== null && tp !== p.tp) body.tp = tp;
  if (sl !== null && sl !== p.stop) body.sl = sl;
  if (body.tp === undefined && body.sl === undefined && p.status !== "buy_open" && p.mode !== "dry") {   // 같은 값: 거래소 주문을 봇 값으로 다시 걸기 (앱 수정 되돌리기)
    if (tp !== null) body.tp = tp;
    if (sl !== null) body.sl = sl;
  }
  if (body.tp === undefined && body.sl === undefined) return omMain(PEND.i, "바꿀 값을 넣어 주세요. (끄려면 '익절만/손절만 취소')");
  var c = omCalc(p, body.tp !== undefined ? body.tp : p.tp, body.sl !== undefined ? body.sl : p.stop);
  if (c.bad.length) return omMain(PEND.i, c.bad.join(" "));
  BUSY = "om"; omBusy("봇에 확인하는 중… (아직 아무것도 안 바꿔요)");
  post("/api/order", body, function (r) {
    BUSY = false;
    if (!r.ok || !r.plan) return omMain(PEND.i, r.message || "확인 실패");
    var pl = r.plan, ch = pl.changes || {};
    PEND.job = {bot: "scalpf", pid: p.pid, action: "set"};
    if (ch.tp || body.tp !== undefined) PEND.job.tp = pl.tp;
    if (ch.sl || body.sl !== undefined) PEND.job.sl = pl.sl;
    var same = !Object.keys(ch).length;
    var h = "<h2>" + (same ? "거래소 주문 다시 걸기 확인" : "익절·손절 수정 확인") + " · " + esc(p.coin) + "</h2>" + omRows([
      ["손절", (PEND.job.sl !== undefined ? (num(pl.old_sl) ? px(pl.old_sl) : "꺼짐") + " → <b>" + px(pl.sl) + "</b> " : px(pl.sl) + " (그대로) ") + pct(pl.sl_pct)],
      ["익절", (PEND.job.tp !== undefined ? (num(pl.old_tp) ? px(pl.old_tp) : "꺼짐") + " → <b>" + px(pl.tp) + "</b> " : (num(pl.tp) ? px(pl.tp) + " (그대로) " : "꺼짐 ")) + pct(pl.tp_pct)],
      ["R 배수", num(pl.r_mult) ? "<b>" + pl.r_mult + "R</b>" : "-"], ["진입가 / 현재가", px(pl.entry) + " / " + px(pl.mark)]]);
    h += (pl.warnings || []).map(function (w) { return '<div class="warn small">⚠️ ' + esc(w) + "</div>"; }).join("");
    h += '<p class="small mut">' + (p.status === "buy_open" ? "아직 미체결이라 봇 기록만 바꾸고, 체결되면 이 값으로 걸어요." :
      p.mode === "dry" ? "모의 모드라 실제 주문은 안 나가요." : "손절은 새로 건 뒤 옛것을 취소하고, 익절은 옛것을 취소한 뒤 새로 걸어요 (봇 수량만 reduceOnly). 일지에 수정 기록(KST)이 남아요.") + "</p>";
    var m = modalEl(); m.querySelector(".mbody").innerHTML = h;
    m.querySelector(".mbtn").innerHTML = '<button class="btn ghost" data-m="om-back">뒤로</button><button class="btn" data-m="om-go">적용</button>';
  });
}
var OMQ = {"cancel-tp": ["익절만 취소", "걸린 익절 주문을 취소해요. 손절은 그대로이고, 봇은 익절을 다시 걸지 않아요 (나중에 익절가를 넣어 저장하면 다시 걸려요)."],
  "cancel-sl": ["손절만 취소", "⚠️ 거래소 손절 주문을 취소해요. 이후 가격이 내려가도 자동으로 정리되지 않아요. 익절은 그대로예요."],
  "cancel-entry": ["진입 주문 취소", "미체결 진입 지정가 주문을 취소해요. 그사이 일부 체결됐으면 그 수량은 시장가로 바로 정리해요."]};
function omAsk(a) {
  var p = (POS.scalpf || [])[PEND.i];
  if (!p || !OMQ[a]) return;
  PEND.job = {bot: "scalpf", pid: p.pid, action: a};
  var m = modalEl();
  m.querySelector(".mbody").innerHTML = "<h2>" + OMQ[a][0] + " 확인 · " + esc(p.coin) + "</h2>" + omRows([["진입가", px(omBasis(p))], ["현재가", px(p.price)], ["손절", lvl(p.stop, pctFrom(p.stop, omBasis(p)))], ["익절", lvl(p.tp, pctFrom(p.tp, omBasis(p)))]]) +
    '<p class="' + (a === "cancel-sl" ? "warnbig" : "small") + '">' + esc(OMQ[a][1]) + "</p>";
  m.querySelector(".mbtn").innerHTML = '<button class="btn ghost" data-m="om-back">뒤로</button><button class="btn danger" data-m="om-go">' + OMQ[a][0] + "</button>";
}
function omGo() {
  var job = PEND && PEND.job;
  if (!job || BUSY) return;
  BUSY = "om"; omBusy("봇에 보내는 중… (보통 몇 초, 길면 1~2분)");
  post("/api/order", Object.assign({csrf: CSRF}, job), function (r) { BUSY = false; omResult(r); if (r.ok) load(); });
}
function om13() {
  var p = (POS.scalpf || [])[PEND.i], sl = omVal("sl"), e = p && omBasis(p);
  if (!p || !num(sl) || !(e > sl)) return;
  var el = modalEl().querySelector('[data-om="tp"]'); el.value = String(+(e + 1.3 * (e - sl)).toPrecision(8)); omLive();
}
function onOmClick(a, el) {
  if (!PEND || PEND.kind !== "om" || BUSY) return false;
  if (a === "om-preview") omPreview();
  else if (a === "om-13r") om13();
  else if (a === "om-ask") omAsk(el.getAttribute("data-a"));
  else if (a === "om-back") omMain(PEND.i);
  else if (a === "om-go") omGo();
  else return false;
  return true;
}
function paused() { return MODAL || !!BUSY || CAPBUSY || CFD || ALD || Object.keys(FORM).length > 0; }

// ---------- (2.4.0) 이번 주 요약 · 경제 흐름 · 기간별 손익 (주간/월별/연간)
var PV = {tab: "week", w: 0, m: 0, y: 0};
var CAL = {ym: ""};  // 2.6.0 visible month, "" = current
var GL = {scalpf_real: "단타 실제", scalpf_hypo: "단타 가상", s7f_real: "스윙 실제 (종료)"};
function glabel(g, mode) {
  var m = mode && mode[g.split("_")[0]];
  return GL[g] + (g.slice(-4) === "real" ? (m && m !== "실전" ? " (" + esc(m) + ")" : "") : "");
}
function statLine(s) {
  if (!s || !s.n) return '<span class="mut">0건</span>';
  return s.n + "건 " + s.win + "승 " + s.loss + "패 · 승률 " + (num(s.winrate) ? s.winrate.toFixed(1) + "%" : "-") + " · " + pct(s.pct_sum) + " · " + money(s.usd);
}
function statRows(stats, groups, mode) {
  return groups.map(function (g) { return '<div class="pl"><span class="mut">' + glabel(g, mode) + "</span><span>" + statLine((stats || {})[g]) + "</span></div>"; }).join("");
}
var REG = {down: "neg", up: "pos", side: ""};

// ---------- (2.6.0) 단타 월간 거래 손익 달력 (바이낸스 자산 리포트 스타일, 호버/탭 시 당일 승률)
function shiftYm(ym, dir) {
  var p = (ym || "").split("-"), y = +p[0], m = +p[1] + dir;
  if (!y || !m) return ym;
  if (m < 1) { m = 12; y -= 1; }
  if (m > 12) { m = 1; y += 1; }
  return y + "-" + (m < 10 ? "0" : "") + m;
}
function monthKeys(ym) {
  var p = ym.split("-"), y = +p[0], m = +p[1], last = new Date(Date.UTC(y, m, 0)).getUTCDate(), keys = [];
  for (var d = 1; d <= last; d++) keys.push(ym + "-" + (d < 10 ? "0" : "") + d);
  return keys;
}
function calUsd(x) {
  if (!num(x)) return "";
  var a = Math.abs(x).toFixed(2);
  return x > 0 ? "+" + a : (x < 0 ? "\u2212" + a : a);
}
function calMonth(cal) {
  return CAL.ym || (cal && cal.now ? cal.now.slice(0, 7) : "");
}
function calCard(cal, compact) {
  if (!cal || cal.error) return compact ? "" : '<div class="card" id="scalp-cal"><h2>단타 월간 손익</h2><div class="mut small">달력 데이터를 아직 못 만들었어요.' + (cal && cal.error ? " " + esc(cal.error) : "") + "</div></div>";
  var ym = calMonth(cal) || (cal.now || "").slice(0, 7);
  if (!ym) return "";
  var days = cal.days || {}, keys = monthKeys(ym), p = ym.split("-"), y = +p[0], mo = +p[1];
  var firstWd = new Date(Date.UTC(y, mo - 1, 1)).getUTCDay(); // 0=Sun, civil date weekday
  var monthSum = {closed: 0, win: 0, pnl: 0, net: 0, days_traded: 0};
  keys.forEach(function (k) {
    var d = days[k]; if (!d) return;
    monthSum.days_traded += 1; monthSum.closed += d.closed || 0; monthSum.win += d.win || 0;
    monthSum.pnl += d.pnl || 0; monthSum.net += d.net || 0;
  });
  monthSum.pnl = Math.round(monthSum.pnl * 100) / 100;
  var wr = monthSum.closed ? (monthSum.win / monthSum.closed * 100) : null;
  var nowYm = (cal.now || "").slice(0, 7);
  var allKeys = Object.keys(days).sort();
  var minYm = allKeys.length ? allKeys[0].slice(0, 7) : nowYm;
  var maxYm = nowYm || (allKeys.length ? allKeys[allKeys.length - 1].slice(0, 7) : ym);
  var prev = shiftYm(ym, -1), next = shiftYm(ym, 1);
  var prevOff = prev < minYm, nextOff = next > maxYm;
  var d7 = cal.d7 || {};
  var WD = ["일", "월", "화", "수", "목", "금", "토"];
  var h = compact ? '<div class="card cal-wrap" id="top-cal"><h2>단타 월간 손익</h2>' : "";
  if (!compact) h += '<h3>월간 거래 손익</h3>';
  h += '<div class="cal' + (compact ? " compact" : "") + '">';
  h += '<div class="cal-head"><button class="cal-nav" data-act="cal" data-ym="' + prev + '"' + (prevOff ? " disabled" : "") + ">\u25c0</button>";
  h += "<h3>" + esc(ym) + "</h3>";
  h += '<button class="cal-nav" data-act="cal" data-ym="' + next + '"' + (nextOff ? " disabled" : "") + ">\u25b6</button></div>";
  h += '<div class="cal-sum"><span><span class="lab">' + mo + "월 거래 손익</span> " + (monthSum.closed ? monthSum.closed + "회 " : (monthSum.days_traded ? monthSum.days_traded + "일 " : "기록 없음 ")) + money(monthSum.pnl) +
    (num(wr) ? ' <span class="mut small">승률 ' + wr.toFixed(1) + "%</span>" : "") + "</span>";
  if (d7 && (d7.closed || d7.days_traded)) {
    h += '<span><span class="lab">7일 거래 손익</span> ' + (d7.closed || 0) + "회 " + money(d7.pnl) +
      (num(d7.winrate) ? ' <span class="mut small">승률 ' + d7.winrate + "%</span>" : "") + "</span>";
  }
  h += "</div>";
  h += '<div class="cal-src">' + esc(cal.source_label || "") + "</div>";
  h += '<div class="cal-grid">' + WD.map(function (w) { return '<div class="cal-wd">' + w + "</div>"; }).join("");
  for (var i = 0; i < firstWd; i++) h += '<div class="cal-day out"></div>';
  keys.forEach(function (k) {
    var d = days[k], dayn = +k.slice(8), today = k === cal.now;
    var cls = "cal-day" + (today ? " today" : "");
    if (d) {
      cls += " has " + (d.pnl > 0 ? "pos" : d.pnl < 0 ? "neg" : "flat");
      var tip = "<b>" + esc(k) + " (" + WD[new Date(Date.UTC(y, mo - 1, dayn)).getUTCDay()] + ")</b>";
      if (d.closed) tip += "승률 " + (num(d.winrate) ? d.winrate + "%" : "—") + " (" + d.win + "승/" + d.closed + "건)<br>";
      else tip += '<span class="mut">일지 종료 건 없음</span><br>';
      tip += "손익 " + (num(d.pnl) ? usd(d.pnl, true) : "—");
      if (cal.source === "income" && num(d.net) && Math.abs(d.net - d.pnl) >= 0.01) tip += "<br>순손익(수수료·펀딩) " + usd(d.net, true);
      h += '<div class="' + cls + '" tabindex="0" data-act="caltip">' +
        '<span class="dn">' + dayn + '</span><span class="dv">' + calUsd(d.pnl) + "</span>" +
        '<div class="cal-tip">' + tip + "</div></div>";
    } else {
      h += '<div class="' + cls + '"><span class="dn">' + dayn + "</span></div>";
    }
  });
  h += "</div></div>";
  if (compact) h += "</div>";
  return h;
}

function weeklyCard(w, groups) {
  if (!w) return "";
  if (w.error) return '<div class="card"><h2>이번 주 요약</h2><div class="err">' + esc(w.error) + "</div></div>";
  var h = '<div class="card wk"><h2>이번 주 요약 <span class="mut small">최근 7일 · ' + esc((w.from || "").slice(5)) + " ~ " + esc((w.to || "").slice(5)) + "</span></h2>";
  h += statRows(w.stats, groups, w.mode);
  var o = w.open || {};
  h += '<div class="small mut">진행 중: 단타 ' + (o.scalpf || 0) + "건 · 스윙 봇은 종료" + (o.s7f ? " (상태 파일 보유 " + o.s7f + "개)" : "");
  var b = w.btc || {};
  if (b.available) h += ' · BTC 7일 ' + pct(b.chg7) + ' · <span class="' + (REG[b.regime] || "") + '">' + esc(b.label) + "</span> (일봉 종가 " + px(b.close) + ", EMA50 " + px(b.ema50) + ")";
  h += "</div>";
  return h + '<div class="small mut">실제 = 봇 기록 기준(수수료·펀딩 포함, 거래소 체결은 따로 확인) · 가상 = 일지 가상 결과(거절 제외, 제안별 당시 금액) · % 는 거래별 합계</div></div>';
}
function mktFmt(m) {
  if (m.kind === "yield") return num(m.price) ? m.price.toFixed(3) + "%" : "-";
  if (m.kind === "fx") return num(m.price) ? m.price.toLocaleString("en-US", {maximumFractionDigits: 2}) + "원" : "-";
  return num(m.price) ? (m.kind === "usd" ? "$" : "") + m.price.toLocaleString("en-US", {maximumFractionDigits: 2}) : "-";
}
function marketsBlock(k) {
  if (!k || k.disabled) return "";
  if (!k.available) return '<div class="small mut">실시간 지표: ' + esc(k.note || "불러오는 중") + "</div>";
  var h = '<div class="mkts">' + (k.items || []).map(function (m) {
    return '<div class="mkt"><span class="mut small">' + esc(m.name) + "</span><b>" + mktFmt(m) + "</b>" + (num(m.pct) ? " " + pct(m.pct) : "") + "</div>"; }).join("") + "</div>";
  return '<h3>실시간 지표 <span class="mut small">자동 갱신</span></h3>' + (k.stale ? '<div class="warnbox">시세가 ' + esc(k.age_min) + "분 전 값이에요 (갱신 실패 중일 수 있어요).</div>" : "") + h +
    '<div class="small mut">' + esc(k.asof) + " 기준 · " + esc(k.note || "") + (k.error ? " · 최근 갱신 오류: " + esc(k.error) : "") + "</div>";
}
function econCard(e) {
  if (!e) return "";
  var h = '<div class="card econ"><h2>경제 흐름' + (e.period ? ' <span class="mut small">' + esc(e.period) + "</span>" : "") + "</h2>";
  h += marketsBlock(e.markets);
  if (!e.available) return h + '<div class="small mut">' + esc(e.note || "") + "</div></div>";
  if (e.stale) h += '<div class="warnbox">주간 요약 글이 ' + (num(e.age_days) ? e.age_days + "일째" : "10일 넘게") + " 업데이트 안 됐어요 (" + esc(e.updated) + "). 글은 weekly_econ.json 을 새로 올려야 바뀌어요. 아래 일정과 위 지표 숫자는 자동이에요.</div>";
  h += "<ul>" + (e.lines || []).map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul>";
  if (e.next && e.next.length) h += '<div class="small"><b>' + esc(e.next_label || "다음 주") + "</b><ul>" + e.next.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul></div>";
  if (e.schedule_note) h += '<div class="small mut">' + esc(e.schedule_note) + "</div>";
  return h + '<div class="small mut">' + (e.updated ? "요약 글 " + esc(e.updated) : "") + (e.note ? " · " + esc(e.note) : "") + "</div></div>";
}
function pnlCard(P, mode) {
  if (!P) return "";
  var h = '<div class="card" id="pnl"><h2>기간별 손익</h2>';
  if (P.error) return h + '<div class="err">' + esc(P.error) + "</div></div>";
  var G = P.groups || [];
  h += '<div class="seg">' + [["week", "주간"], ["month", "월별"], ["year", "연간"]].map(function (t) {
    return '<button class="' + (PV.tab === t[0] ? "on" : "") + '" data-act="ptab" data-tab="' + t[0] + '">' + t[1] + "</button>"; }).join("") + "</div>";
  function sel(list, key) {
    var i = Math.min(PV[key], Math.max(0, list.length - 1)); PV[key] = i;
    return {i: i, html: '<select class="psel" data-p="' + key + '">' + list.map(function (x, k) {
      return '<option value="' + k + '"' + (k === i ? " selected" : "") + ">" + esc(x.label) + (x.current ? " (이번 주)" : "") + "</option>"; }).join("") + "</select>"};
  }
  function sub(items, head) {
    if (!items || !items.length) return "";
    return "<h3>" + head + "</h3>" + table(["기간", "구분", "건", "승/패", "승률", "% 합계", "$"], [].concat.apply([], items.map(function (x) {
      return G.filter(function (g) { return (x.stats[g] || {}).n; }).map(function (g, k) { var s = x.stats[g];
        return [k ? "" : esc(x.label), glabel(g, mode), s.n, s.win + "/" + s.loss, num(s.winrate) ? s.winrate.toFixed(1) + "%" : "-", pct(s.pct_sum), money(s.usd)]; });
    })), [0, 1]);
  }
  var list = PV.tab === "week" ? P.weeks : PV.tab === "month" ? P.months : P.years;
  if (!list || !list.length) return h + '<div class="mut small">아직 종료된 거래가 없어요.</div></div>';
  var s = sel(list, PV.tab === "week" ? "w" : PV.tab === "month" ? "m" : "y"), x = list[s.i];
  h += s.html + statRows(x.stats, G, mode);
  if (PV.tab === "month") h += sub(x.weeks, "주별 (월~일, 종료 시각 기준)");
  if (PV.tab === "year") h += sub(x.months, "월별");
  return h + '<div class="small mut">종료 시각(KST) 기준으로 묶어요 · 실제 = 봇 기록 기준(수수료·펀딩 포함) · 가상 = 일지 가상 결과 · 0원인 거래는 승/패에서 빠져요</div></div>';
}
function onPeriod(e) {
  var k = e.target && e.target.getAttribute && e.target.getAttribute("data-p");
  if (!k) return;
  PV[k] = parseInt(e.target.value, 10) || 0; rerender();
}

function guardCard(g) {
  if (!g) return "";
  var h = '<div class="guard"><h3>BTC 급락 휴식</h3>';
  if (!g.available) return h + '<div class="small mut">' + esc(g.note || "기록 없음") + "</div></div>";
  if (!g.enabled) return h + '<div class="small mut">설정에서 꺼져 있어요.</div></div>';
  h += g.latched ? '<span class="badge b-bad">래치됨 · 새 진입 쉼</span>' : '<span class="badge b-ok">래치 아님</span>';
  if (g.quote_stale) h += ' <span class="badge b-warn">시세가 오래됨</span>';
  h += '<div class="kvs">';
  h += '<div class="kv"><span class="mut small">crash_low</span><b>' + (num(g.crash_low) ? "$" + px(g.crash_low) : "—") + "</b></div>";
  h += '<div class="kv"><span class="mut small">지금 가격</span><b>' + (num(g.px) ? "$" + px(g.px) : "—") + "</b></div>";
  h += '<div class="kv"><span class="mut small">반등</span><b>' + (num(g.rebound_pct) ? (g.rebound_pct > 0 ? "+" : "") + g.rebound_pct.toFixed(2) + "%" : "—") + '</b><span class="mut small">필요 +' + (g.rebound_need || 3) + "%</span></div>";
  h += "</div>";
  if (!g.latched && g.limits) h += '<div class="small mut">발동 기준: 24시간 ' + g.limits.chg24 + "% 또는 1시간 " + g.limits.h1 + "% · 지금 24시간 " + (num(g.chg24) ? g.chg24 + "%" : "—") + " · 최근 1시간 최저 " + (num(g.worst1h) ? g.worst1h + "%" : "—") + "</div>";
  if (g.conditions && g.conditions.length) {
    h += g.conditions.map(function (c) {
      return '<div class="cond"><span>' + (c.ok ? "✅" : "⬜") + " " + esc(c.name) + '</span><span class="mut">' + esc(c.detail || "") + "</span></div>";
    }).join("");
    h += g.ready ? '<div class="small pos">해제 조건이 모두 맞아요.</div>' : '<div class="small">아직: ' + (g.missing || []).map(esc).join(" · ") + "</div>";
  }
  if (g.note) h += '<div class="small mut">' + esc(g.note) + "</div>";
  return h + "</div>";
}

function stockCard(s) {
  s = s || {};
  var lim = s.limits || {};
  var test = lim.test_krw || {};
  var h = '<div class="card" id="stock"><h2>주식봇 (토스) <span class="mut small">한국 · 미국</span></h2>';
  h += '<div class="small mut">하루 진입 ' + (lim.entries_per_day || 2) + "번 / 시장 · 시험 규모 한국 " + krw(test.kr || 500000) + " · 미국 " + krw(test.us || 300000) + "</div>";
  if (!s.connected) return h + '<div class="warnbox">' + esc(s.note || "아직 연결 안 됨") + "</div></div>";
  function side(x, name) {
    x = x || {};
    var p = (x.positions || []).map(function (r) { return esc(r.name || "") + (num(r.pnl_krw) ? " " + krw(r.pnl_krw) : ""); }).join(" · ");
    return '<div class="kv"><span class="mut small">' + name + "</span><b>" + (num(x.equity_krw) ? krw(x.equity_krw) : "—") + "</b>" +
      '<span class="small">오늘 진입 ' + (num(x.entries_today) ? x.entries_today : "—") + " / " + (lim.entries_per_day || 2) + (num(x.pnl_krw) ? " · 손익 " + krw(x.pnl_krw) : "") + "</span>" +
      (p ? '<span class="small mut">' + p + "</span>" : "") + "</div>";
  }
  h += '<div class="kvs">' + side(s.kr, "한국") + side(s.us, "미국") + "</div>";
  return h + '<div class="small mut">' + esc(s.file || "") + (s.updated ? " · " + esc(s.updated) : "") + (s.note ? " · " + esc(s.note) : "") + "</div></div>";
}

function allocOnInput(e) {
  var el = e.target, k = el.getAttribute && el.getAttribute("data-af");
  if (!k) return false;
  AL[k] = el.value; ALD = true; ALMSG = null;
  return true;
}
function saveAllocation() {
  if (BUSY) return;
  BUSY = "alloc";
  post("/api/allocation", {csrf: CSRF, realty_krw: AL.realty === "" ? 0 : AL.realty, stock_krw: AL.stock === "" ? 0 : AL.stock,
    realty_label: AL.label || "Realty Income", usdkrw: AL.usd === "" ? null : AL.usd}, function (r) {
    BUSY = false; ALD = false; ALMSG = r.message || (r.ok ? "저장했어요." : "실패");
    if (r.ok) load(); else rerender();
  });
}
function allocationCard(a) {
  a = a || {};
  if (a.error && !a.parts) return '<div class="card"><h2>자산 배분</h2><div class="err">' + esc(a.error) + "</div></div>";
  var parts = a.parts || [];
  var colors = {realty: "#d2a8ff", stock: "#58a6ff", coin: "#3fb950"};
  var src = a.toss_source || "manual";
  var toss = a.toss || {};
  if (!ALD) {
    var useManual = src === "toss";
    AL.realty = String((useManual ? a.manual_realty_krw : a.realty_krw) || 0);
    AL.stock = String((useManual ? a.manual_stock_krw : a.stock_krw) || 0);
    AL.usd = a.usdkrw_src === "manual" && num(a.usdkrw) ? String(a.usdkrw) : "";
    AL.label = a.realty_label || "Realty Income";
  }
  var badge = src === "toss" ? ' <span class="badge b-ok">토스 자동</span>' : (src === "stale" ? ' <span class="badge b-warn">오래됨</span>' : ' <span class="badge">직접 입력</span>');
  var h = '<div class="card alloc" id="alloc"><h2>자산 배분 <span class="mut small">원화 기준</span>' + badge + "</h2>";
  if (num(a.total_krw)) h += '<div class="big">' + krw(a.total_krw) + "</div>";
  parts.forEach(function (p) {
    var share = num(p.share) ? p.share : 0;
    h += '<div class="kv"><span class="mut small">' + esc(p.name) + (p.k === "coin" && num(p.usd) ? " · " + usd(p.usd) : "") + "</span><b>" + (num(p.krw) ? krw(p.krw) : "—") + "</b>" +
      (num(p.share) ? '<span class="small">' + p.share.toFixed(1) + "%</span>" : "") +
      '<div class="bar"><i style="width:' + Math.max(0, Math.min(100, share)) + "%;background:" + (colors[p.k] || "#8b949e") + '"></i></div></div>';
  });
  if (src === "toss" && toss.lines) {
    toss.lines.forEach(function (ln) {
      h += '<div class="small mut">' + esc(ln.text) + (num(ln.krw) ? " · " + krw(ln.krw) : "") + "</div>";
    });
    h += '<div class="small mut">스냅샷 ' + esc(a.toss_time || "") + (num(toss.usdkrw) ? " · 토스 환율 " + toss.usdkrw.toLocaleString("ko-KR") + "원" : "") + "</div>";
  }
  if (src === "stale" && a.toss_note) h += '<div class="warnbox">' + esc(a.toss_note) + "</div>";
  else if (src === "manual" && a.toss_note) h += '<div class="small mut">' + esc(a.toss_note) + "</div>";
  if (a.missing_rate) h += '<div class="warnbox">코인 잔고는 있는데 원/달러 환율이 없어요. 아래에 환율을 적거나, 경제 지표가 갱신되면 자동으로 계산해요.</div>';
  h += '<div class="small mut">코인 환율 ' + (num(a.usdkrw) ? a.usdkrw.toLocaleString("ko-KR") + "원" : "없음") + (a.usdkrw_src === "live" ? " (시세)" : a.usdkrw_src === "manual" ? " (직접 입력)" : "") + "</div>";
  if (ALMSG) h += '<div class="small">' + esc(ALMSG) + "</div>";
  var backup = src === "toss";
  h += '<div class="fields"><label><span class="small mut">부동산 이름</span><input data-af="label" value="' + esc(AL.label) + '"></label>' +
    '<label><span class="small mut">' + (backup ? "백업 부동산 (원)" : "부동산 (원)") + '</span><input data-af="realty" inputmode="numeric" value="' + esc(AL.realty) + '"></label>' +
    '<label><span class="small mut">' + (backup ? "백업 주식 (원)" : "주식봇 자본 (원)") + '</span><input data-af="stock" inputmode="numeric" value="' + esc(AL.stock) + '"></label>' +
    '<label><span class="small mut">원/달러 (비우면 시세)</span><input data-af="usd" inputmode="decimal" value="' + esc(AL.usd) + '" placeholder="자동"></label></div>';
  h += '<button class="btn" data-act="alloc-save"' + (BUSY ? " disabled" : "") + ">" + (backup ? "백업 저장" : "배분 저장") + "</button>";
  if (a.error) h += '<div class="err">' + esc(a.error) + "</div>";
  var foot = src === "toss"
    ? "막대는 토스 계좌예요 (15분마다, 부동산 = 리얼티인컴 O, 주식 = 그 외 종목과 현금). 아래 칸은 스냅샷이 없거나 하루가 지나면 쓰는 백업이에요. 코인은 선물 지갑."
    : (src === "stale"
      ? "토스 스냅샷이 오래되어 백업 값을 보여요. 코인은 선물 지갑 잔고를 환율로 바꾼 값이에요."
      : "부동산·주식은 직접 입력(allocation.json)이에요. 토스 잔고 스냅샷이 생기면 자동으로 바뀌어요. 코인은 선물 지갑 잔고를 환율로 바꾼 값이에요.");
  return h + '<div class="small mut">' + foot + "</div></div>";
}

