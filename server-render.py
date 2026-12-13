import http.server
import json
import os
import subprocess
import urllib.parse
import urllib.request

PORT = int(os.environ.get("PORT", "10000"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

YTDLP_BASE = [
    "yt-dlp",
    "--no-playlist",
    "--no-warnings",
    "--extractor-args",
    "youtube:player_client=android,ios,web",
]


def run_ytdlp_json(target):
    cmd = YTDLP_BASE + ["-f", "bestaudio[ext=m4a]/bestaudio/best", "-j", target]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "yt-dlp failed").strip()
        lines = [line.strip() for line in err.splitlines() if line.strip()]
        short_err = lines[-1] if lines else "yt-dlp returned exit status " + str(proc.returncode)
        raise RuntimeError(short_err)
    first_line = proc.stdout.strip().splitlines()[0]
    return json.loads(first_line)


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
                self.send_json(400, {"error": "Enter a song name or URL first"})
                return
            target = q if q.startswith(("http://", "https://")) else "ytsearch1:" + q
            try:
                info = run_ytdlp_json(target)
                title = info.get("track") or info.get("title") or q
                artist = info.get("artist") or info.get("uploader") or info.get("channel") or ""
                display = (artist + " - " + title) if artist and artist.lower() not in title.lower() else title
                encoded = urllib.parse.quote(target, safe="")
                self.send_json(200, {
                    "title": display,
                    "stream_url": "/stream?q=" + encoded,
                    "cover_url": "/cover?q=" + encoded if info.get("thumbnail") else "",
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
                info = run_ytdlp_json(q)
                thumb = info.get("thumbnail")
                if not thumb:
                    self.send_bytes(404, "text/plain; charset=utf-8", b"No thumbnail")
                    return
                req = urllib.request.Request(thumb, headers={"User-Agent": "Mozilla/5.0"})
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
                info = run_ytdlp_json(q)
                media_url = info.get("url")
                ext = (info.get("ext") or "m4a").lower()
                ctype = "audio/mpeg" if ext == "mp3" else "audio/mp4"
                headers = {"User-Agent": "Mozilla/5.0"}
                for k, v in (info.get("http_headers") or {}).items():
                    headers[k] = v
                req = urllib.request.Request(media_url, headers=headers)
                with urllib.request.urlopen(req, timeout=30) as resp:
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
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
