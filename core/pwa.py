import struct
import zlib
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_safe

@require_safe
def manifest(request):
    return JsonResponse({"id": "/", "name": "Smart Property Manager", "short_name": "Property Manager", "start_url": "/", "scope": "/", "display": "standalone", "background_color": "#f5f7fa", "theme_color": "#10243e", "icons": [{"src": f"/app-icon-{size}.png", "sizes": f"{size}x{size}", "type": "image/png", "purpose": "any"} for size in (192, 512)]}, content_type="application/manifest+json")

@require_safe
def icon(request):
    return HttpResponse('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192"><rect width="192" height="192" rx="32" fill="#10243e"/><path fill="#fff" d="M42 150V58h58v92zm66 0V86h42v64z"/><path stroke="#10243e" stroke-width="8" d="M58 78h26m-26 20h26m-26 20h26m56-12h-18m18 20h-18"/></svg>', content_type="image/svg+xml")

@require_safe
def png_icon(request, size):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            a, b = x * 192 // size, y * 192 // size
            building = (42 <= a < 100 and 58 <= b < 150) or (108 <= a < 150 and 86 <= b < 150)
            window = (58 <= a < 84 and any(t <= b < t + 8 for t in (74, 94, 114))) or (122 <= a < 140 and any(t <= b < t + 8 for t in (102, 122)))
            row.extend((255, 255, 255) if building and not window else (16, 36, 62))
        rows.append(bytes(row))
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")
    return HttpResponse(data, content_type="image/png")

@require_safe
def offline(request):
    return HttpResponse("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Offline</title><style>body{font:16px system-ui;background:#f5f7fa;color:#10243e;margin:0;display:grid;place-items:center;min-height:100vh}main{max-width:420px;padding:24px}a{color:#1d4e89}</style><main><h1>You're offline</h1><p>Reconnect to access your rental workspace. No payment or account change has been confirmed.</p><a href="/">Return to workspace</a></main></html>""")

@require_safe
def worker(request):
    response = HttpResponse("""
const CACHE = 'spm-public-v2';
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(['/offline/'])));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith('spm-public-') && key !== CACHE).map(key => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener('message', event => { if (event.data === 'ACTIVATE_UPDATE') self.skipWaiting(); });
self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET' || event.request.mode !== 'navigate' || new URL(event.request.url).origin !== self.location.origin) return;
  event.respondWith(fetch(event.request).catch(() => caches.match('/offline/')));
});
""", content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    response["Service-Worker-Allowed"] = "/"
    return response
