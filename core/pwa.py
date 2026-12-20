import struct
import zlib

from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_safe


@require_safe
def manifest(request):
    return JsonResponse(
        {
            "id": "/",
            "name": "Smart Property Manager",
            "short_name": "Property Manager",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#f5f7fa",
            "theme_color": "#e8f0f8",
            "shortcuts": [{"name": "Notifications", "url": "/inbox/"}],
            "icons": [
                {
                    "src": f"/app-icon-{size}.png",
                    "sizes": f"{size}x{size}",
                    "type": "image/png",
                    "purpose": "any",
                }
                for size in (192, 512)
            ]
            + [
                {
                    "src": "/app-icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "maskable",
                }
            ],
        },
        content_type="application/manifest+json",
    )


@require_safe
def icon(request):
    return HttpResponse(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192"><rect width="192" height="192" rx="32" fill="#10243e"/><path fill="#fff" d="M42 150V58h58v92zm66 0V86h42v64z"/><path stroke="#10243e" stroke-width="8" d="M58 78h26m-26 20h26m-26 20h26m56-12h-18m18 20h-18"/></svg>',
        content_type="image/svg+xml",
    )


@require_safe
def png_icon(request, size):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            a, b = x * 192 // size, y * 192 // size
            building = (42 <= a < 100 and 58 <= b < 150) or (
                108 <= a < 150 and 86 <= b < 150
            )
            window = (58 <= a < 84 and any(t <= b < t + 8 for t in (74, 94, 114))) or (
                122 <= a < 140 and any(t <= b < t + 8 for t in (102, 122))
            )
            row.extend((255, 255, 255) if building and not window else (16, 36, 62))
        rows.append(bytes(row))
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + chunk(b"IEND", b"")
    )
    return HttpResponse(data, content_type="image/png")


@require_safe
def offline(request):
    return HttpResponse(
        """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Offline</title><style>body{font:16px system-ui;background:#f5f7fa;color:#10243e;margin:0;display:grid;place-items:center;min-height:100vh}main{max-width:420px;padding:24px}a{color:#1d4e89}</style><main><img src="/app-icon-192.png" width="60" height="60" style="border-radius:14px" alt="Smart Property Manager"><h1>You're offline</h1><p>Reconnect to access your rental workspace. Check the status of any interrupted payment before trying again.</p><button onclick="location.reload()" style="background:#1d4e89;color:white;border:0;padding:14px 20px;border-radius:12px;margin-right:14px;font:inherit">Try again</button><a href="/">Return home</a></main></html>"""
    )


@require_safe
def worker(request):
    response = HttpResponse(
        """
const CACHE = 'spm-public-v3';
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(['/offline/', '/app-icon-192.png', '/app-icon-512.png', '/manifest.webmanifest'].map(path => new Request(path, {credentials:'omit',redirect:'error',cache:'reload'})))));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith('spm-public-') && key !== CACHE).map(key => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener('message', event => { if (event.data === 'ACTIVATE_UPDATE') self.skipWaiting(); });
self.addEventListener('fetch', event => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin) return;
  if (req.mode === 'navigate') {
    event.respondWith(fetch(req,{cache:'no-store'}).catch(async () => (await caches.open(CACHE)).match('/offline/')));
  } else if (!url.search && ['/app-icon-192.png','/app-icon-512.png','/manifest.webmanifest'].includes(url.pathname)) {
    event.respondWith(caches.open(CACHE).then(async cache => (await cache.match(req)) || fetch(req)));
  }
});
""",
        content_type="application/javascript",
    )
    response["Cache-Control"] = "no-cache"
    response["Service-Worker-Allowed"] = "/"
    return response
