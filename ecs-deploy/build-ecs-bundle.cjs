// Builds CDN/caching-optimized split web bundle for ECS (/nebula/) from standalone index.html
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

const ROOT = path.resolve(__dirname, '..');
const DIST = path.join(__dirname, 'dist');
const ASSETS = path.join(DIST, 'assets');

fs.rmSync(DIST, { recursive: true, force: true });
fs.mkdirSync(ASSETS, { recursive: true });

// 1. Copy immutable versioned Blender 3D WebP atlas
const atlasSrc = path.join(ROOT, 'blender-assets', 'skins_atlas.webp');
const atlasDst = path.join(ASSETS, 'skins_atlas.v5.webp');
fs.copyFileSync(atlasSrc, atlasDst);

// 2. Build stripped CDN-ready index.html (external immutable atlas + preload + PWA + SW)
let html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');

const headInject = [
  '  <meta name="theme-color" content="#0a0c12">',
  '  <meta name="apple-mobile-web-app-capable" content="yes">',
  '  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">',
  '  <link rel="manifest" href="./manifest.webmanifest">',
  '  <link rel="preload" as="image" type="image/webp" href="./assets/skins_atlas.v5.webp">',
  '  <script>window.__NEBULA_ATLAS_URL__ = "./assets/skins_atlas.v5.webp";</script>',
].join('\n');

html = html.replace('</head>', `${headInject}\n</head>`);

// Strip inline 102KB base64 atlas (served separately with 1-year immutable Cache-Control!)
const b64Regex = /const BLENDER_ATLAS_B64 = '[^']*';/;
if (!b64Regex.test(html)) {
  throw new Error('Could not locate BLENDER_ATLAS_B64 in index.html');
}
html = html.replace(b64Regex, "const BLENDER_ATLAS_B64 = '';");

// Register scoped Service Worker for instant repeat loads & offline resilience
const swReg = `<script>if('serviceWorker' in navigator && location.protocol==='https:'){window.addEventListener('load',function(){navigator.serviceWorker.register('./sw.js',{scope:'./'}).catch(function(){});});}</script>`;
html = html.replace('</body>', `${swReg}\n</body>`);

const htmlOut = path.join(DIST, 'index.html');
fs.writeFileSync(htmlOut, html, 'utf8');

// 3. Pre-compress index.html.gz for Nginx gzip_static (zero runtime CPU overhead!)
const gzBuf = zlib.gzipSync(Buffer.from(html, 'utf8'), { level: 9 });
fs.writeFileSync(path.join(DIST, 'index.html.gz'), gzBuf);

// 4. Scoped Service Worker (Cache-First assets, Stale-While-Revalidate HTML, bypass WS/health)
const swCode = `const CACHE_NAME = 'nebula-gel-v5.1';
const ASSETS = ['./', './index.html', './manifest.webmanifest', './assets/skins_atlas.v5.webp'];

self.addEventListener('install', (e) => {
  e.waitUntil(
    caches.open(CACHE_NAME).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET') return;
  if (url.pathname.endsWith('/ws') || url.pathname.endsWith('/health')) return;

  if (url.pathname.includes('/assets/')) {
    e.respondWith(
      caches.match(e.request).then((hit) => hit || fetch(e.request).then((res) => {
        const clone = res.clone();
        caches.open(CACHE_NAME).then((c) => c.put(e.request, clone));
        return res;
      }))
    );
    return;
  }

  e.respondWith(
    caches.match(e.request).then((cached) => {
      const network = fetch(e.request).then((res) => {
        if (res && res.status === 200) {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((c) => c.put(e.request, clone));
        }
        return res;
      }).catch(() => cached);
      return cached || network;
    })
  );
});
`;
fs.writeFileSync(path.join(DIST, 'sw.js'), swCode, 'utf8');

// 5. PWA Manifest
const manifest = {
  name: '星云捏捏 · Nebula Gel',
  short_name: '星云捏捏',
  description: 'Blender 3D 质感封蜡解压 H5 小游戏 · 闯关 / 动态教程 / 1v1 实时对战',
  start_url: './',
  scope: './',
  display: 'standalone',
  orientation: 'portrait',
  background_color: '#0a0c12',
  theme_color: '#0a0c12',
};
fs.writeFileSync(path.join(DIST, 'manifest.webmanifest'), JSON.stringify(manifest, null, 2), 'utf8');

console.log('ECS_DIST_BUILT:', {
  htmlBytes: Buffer.byteLength(html, 'utf8'),
  htmlGzBytes: gzBuf.length,
  atlasBytes: fs.statSync(atlasDst).size,
});
