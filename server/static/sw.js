/* AlphaNote service worker — 只服務消費者版 /app 的殼，其他一律不碰。
 *
 * 註冊時 scope 是整個 origin（腳本放在根目錄，scope 不能比腳本位置更窄），
 * 所以這裡必須自己守住邊界：`/`、`/console` 與所有 API 一律直接放行，
 * 不攔截也不快取。曾經有一版把根目錄的頁面快取起來，導致根目錄換回舊控制台後
 * 使用者還一直看到被快取的消費者版 —— v2 的 activate 會清掉那些舊快取。
 */
const CACHE = 'alphanote-v2';
const SHELL = ['/app'];

// 只有這些路徑歸這個 SW 管
function owns(pathname) {
  if (pathname === '/app' || pathname.startsWith('/app?')) return true;
  return /^\/(icon-\d+\.png|apple-touch-icon\.png|manifest\.webmanifest)$/.test(pathname);
}

self.addEventListener('install', e => {
  e.waitUntil(
    caches.open(CACHE)
      .then(c => c.addAll(SHELL))
      .catch(() => {})
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (url.pathname.startsWith('/api/')) return;   // 資料永遠即時
  if (!owns(url.pathname)) return;                // `/`、`/console`、其他資產都不歸我管

  e.respondWith(
    fetch(e.request)
      .then(res => {
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put(e.request, copy)).catch(() => {});
        return res;
      })
      .catch(() => caches.match(e.request).then(r => r || caches.match('/app')))
  );
});
