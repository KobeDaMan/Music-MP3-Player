import http.server
import json
import os
import urllib.parse
import urllib.request

PORT = int(os.environ.get("PORT", "10000"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (compatible; HoloWave/1.0)"


def http_get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def search_itunes(query):
    url = (
        "https://itunes.apple.com/search?media=music&entity=song&limit=1&term="
        + urllib.parse.quote(query)
    )
    data = http_get_json(url)
    results = data.get("results") or []
    if not results:
        raise RuntimeError("No matching track found for: " + query)
    item = results[0]
    artist = item.get("artistName") or ""
    title = item.get("trackName") or query
    display = (artist + " - " + title) if artist else title
    cover = (item.get("artworkUrl100") or "").replace("100x100bb", "300x300bb")
    preview = item.get("previewUrl") or ""
    if not preview:
        raise RuntimeError("Track found, but no playable audio URL was returned")
    return {
        "title": display,
        "cover": cover,
        "audio": preview,
    }


class HoloWaveHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def send_bytes(self, code, content_type, data):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_bytes(code, "application/json; charset=utf-8", body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            index_path = os.path.join(BASE_DIR, "index.html")
            try:
                with open(index_path, "rb") as f:
                    self.send_bytes(200, "text/html; charset=utf-8", f.read())
            except Exception as exc:
                self.send_bytes(500, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
            return

        if path == "/resolve":
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                self.send_json(400, {"error": "Enter a song name first"})
                return
            try:
                info = search_itunes(q)
                encoded = urllib.parse.quote(q, safe="")
                self.send_json(200, {
                    "title": info["title"],
                    "stream_url": "/stream?q=" + encoded,
                    "cover_url": "/cover?q=" + encoded if info["cover"] else "",
                })
            except Exception as exc:
                print("RESOLVE ERROR:", exc, flush=True)
                self.send_json(500, {"error": str(exc)})
            return

        if path == "/cover":
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                self.send_bytes(400, "text/plain; charset=utf-8", b"Missing q")
                return
            try:
                info = search_itunes(q)
                if not info["cover"]:
                    self.send_bytes(404, "text/plain; charset=utf-8", b"No cover")
                    return
                req = urllib.request.Request(info["cover"], headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    ctype = resp.headers.get("Content-Type", "image/jpeg")
                    self.send_bytes(200, ctype, resp.read())
            except Exception as exc:
                print("COVER ERROR:", exc, flush=True)
                self.send_bytes(502, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
            return

        if path == "/stream":
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                self.send_bytes(400, "text/plain; charset=utf-8", b"Missing q")
                return
            try:
                info = search_itunes(q)
                req = urllib.request.Request(info["audio"], headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    self.send_response(200)
                    self.send_header("Content-Type", resp.headers.get("Content-Type", "audio/mp4"))
                    clen = resp.headers.get("Content-Length")
                    if clen:
                        self.send_header("Content-Length", clen)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if self.command != "HEAD":
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
            except Exception as exc:
                print("STREAM ERROR:", exc, flush=True)
                self.send_bytes(502, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
            return

        self.send_bytes(404, "text/plain; charset=utf-8", b"Not found")


if __name__ == "__main__":
    print("HoloWave listening on port", PORT, "files:", os.listdir(BASE_DIR), flush=True)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), HoloWaveHandler)
    server.serve_forever()
