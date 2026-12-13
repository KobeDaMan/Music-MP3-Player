import http.server
import json
import os
import socket
import socketserver
import subprocess
import urllib.parse
import urllib.request

PORT = int(os.environ.get("PORT", "8080"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_FILE = os.path.join(BASE_DIR, "index.html")


def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def resolve_track(raw_query):
    target = raw_query.strip()
    if not (target.startswith("http://") or target.startswith("https://")):
        target = "ytsearch1:" + target

    cmd = [
        "yt-dlp",
        "--no-playlist",
        "-f",
        "bestaudio[ext=m4a]/bestaudio/best",
        "-j",
        target,
    ]
    out = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=30)
    data = json.loads(out.decode("utf-8", errors="replace").strip().splitlines()[-1])

    artist = data.get("artist") or data.get("uploader") or data.get("channel") or "Unknown Artist"
    title = data.get("track") or data.get("title") or "Untitled"
    stream_url = data.get("url") or ""
    thumb_url = data.get("thumbnail") or ""
    return {
        "title": f"{artist} - {title}",
        "stream_url": stream_url,
        "thumb_url": thumb_url,
    }


class HoloWaveHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        print(f"[HoloWave] {format % args}")

    def send_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        if parsed.path in ("/", "/index.html"):
            with open(INDEX_FILE, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/resolve":
            q = (params.get("q") or [""])[0].strip()
            if not q:
                self.send_json({"error": "Enter a link or song name first"}, status=400)
                return
            try:
                info = resolve_track(q)
                if not info["stream_url"]:
                    self.send_json({"error": "No playable audio stream found"}, status=404)
                    return
                audio_proxy = "/stream?url=" + urllib.parse.quote(info["stream_url"], safe="")
                cover_proxy = (
                    "/cover?url=" + urllib.parse.quote(info["thumb_url"], safe="")
                    if info["thumb_url"]
                    else ""
                )
                self.send_json(
                    {
                        "title": info["title"],
                        "audioUrl": audio_proxy,
                        "coverUrl": cover_proxy,
                    }
                )
            except Exception as exc:
                self.send_json({"error": f"Lookup failed: {exc}"}, status=500)
            return

        if parsed.path in ("/stream", "/cover"):
            target_url = (params.get("url") or [""])[0]
            if not (target_url.startswith("http://") or target_url.startswith("https://")):
                self.send_response(400)
                self.end_headers()
                return
            headers = {"User-Agent": "Mozilla/5.0"}
            if "Range" in self.headers:
                headers["Range"] = self.headers["Range"]
            req = urllib.request.Request(target_url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    self.send_response(resp.status)
                    default_type = "audio/mp4" if parsed.path == "/stream" else "image/jpeg"
                    self.send_header("Content-Type", resp.headers.get("Content-Type", default_type))
                    for h in ("Content-Length", "Content-Range", "Accept-Ranges"):
                        val = resp.headers.get(h)
                        if val:
                            self.send_header(h, val)
                    self.end_headers()
                    while True:
                        chunk = resp.read(32768)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except BrokenPipeError:
                pass
            except Exception:
                try:
                    self.send_response(502)
                    self.end_headers()
                except Exception:
                    pass
            return

        self.send_response(404)
        self.end_headers()


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    ip = get_local_ip()
    print(f"HoloWave listening on port {PORT} (local IP {ip})")
    server = ThreadedServer(("0.0.0.0", PORT), HoloWaveHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
