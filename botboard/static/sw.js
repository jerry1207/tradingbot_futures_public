// 봇보드 서비스 워커 (2.9.0): 홈 화면 앱 설치용 최소 버전.
// 아무것도 캐시하지 않아요. 화면 이동(navigate)만 네트워크로 그대로 보내고, 서버에 닿지 않을 때만 안내 문구를 보여 줘요.
// /api/* · 정적 파일은 손대지 않아요 (브라우저 기본 동작, 서버가 Cache-Control: no-store).
var OFFLINE = '<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
  '<meta name="theme-color" content="#0d1117"><title>봇보드 · 연결 안 됨</title></head>' +
  '<body style="margin:0;background:#0d1117;color:#e6edf3;font:15px/1.5 system-ui,sans-serif;padding:24px">' +
  '<h2>📊 봇보드에 연결할 수 없어요</h2><p>폰의 Tailscale 이 켜져 있는지 확인한 뒤 다시 열어 주세요.</p>' +
  '<p style="color:#8b949e">이 화면은 저장된 데이터가 아니라 안내 문구예요. 봇은 서버에서 그대로 돌고 있어요.</p>' +
  '<button onclick="location.reload()" style="font-size:15px;padding:8px 16px">다시 시도</button></body></html>';
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener("fetch", function (e) {
  if (e.request.mode !== "navigate") return;
  e.respondWith(fetch(e.request).catch(function () {
    return new Response(OFFLINE, {status: 503, headers: {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}});
  }));
});
