import http.server
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

PORT = int(os.environ.get("PORT", "10000"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (compatible; HoloWave/1.0)"
CACHE = {}

# Optional direct full-length MP3/M4A overrides (lowercase keyword -> details).
CUSTOM_TRACKS = {
    # "life is a highway": {
    #     "title": "Rascal Flatts - Life Is a Highway",
    #     "audio": "https://example.com/music/life-is-a-highway.mp3",
    #     "cover": "",
    # },
}


def http_get_json(url, timeout=20, extra_headers=None):
    headers = {"User-Agent": UA}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def is_url(value):
    return value.startswith("http://") or value.startswith("https://")


def is_direct_audio_url(value):
    path = urllib.parse.urlparse(value).path.lower()
    return path.endswith((".mp3", ".m4a", ".aac", ".ogg", ".wav", ".flac"))


def lookup_youtube_oembed(url):
    oembed_url = (
        "https://www.youtube.com/oembed?format=json&url="
        + urllib.parse.quote(url, safe="")
    )
    data = http_get_json(oembed_url, timeout=15)
    raw_title = (data.get("title") or "").strip()
    author = (data.get("author_name") or "").strip()
    cleaned = re.sub(
        r"\s*[\(\[]?(official\s*(music\s*)?video|official\s*audio|lyrics?|lyric\s*video|hd|4k|remastered)[\)\]]?",
        "",
        raw_title,
        flags=re.IGNORECASE,
    ).strip(" -|")
    search_term = cleaned or raw_title
    if author and author.lower() not in search_term.lower():
        search_term = author.replace(" - Topic", "").strip() + " " + search_term
    return search_term, raw_title, author, (data.get("thumbnail_url") or "")


def pick_archive_audio_file(files, query):
    q_words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2]
    candidates = []
    for entry in files or []:
        name = (entry.get("name") or "").strip()
        if not name:
            continue
        lower = name.lower()
        fmt = (entry.get("format") or "").lower()
        if lower.endswith(".mp3") or "mp3" in fmt:
            score = 30
        elif lower.endswith((".m4a", ".ogg")):
            score = 15
        else:
            continue
        if "64kbps" in lower:
            score -= 5
        title_text = (entry.get("title") or "").lower()
        haystack = lower + " " + title_text
        for word in q_words:
            if word in haystack:
                score += 10
        candidates.append((score, name, entry.get("title") or ""))
    if not candidates:
        return "", ""
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1], candidates[0][2]


def search_internet_archive(query):
    lucene = "(" + query + ") AND mediatype:(audio OR etree)"
    params = urllib.parse.urlencode([
        ("q", lucene),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "creator"),
        ("sort[]", "downloads desc"),
        ("rows", "5"),
        ("page", "1"),
        ("output", "json"),
    ])
    search_url = "https://archive.org/advancedsearch.php?" + params
    data = http_get_json(search_url, timeout=20)
    docs = ((data.get("response") or {}).get("docs")) or []
    for doc in docs:
        identifier = (doc.get("identifier") or "").strip()
        if not identifier:
            continue
        meta = http_get_json(
            "https://archive.org/metadata/" + urllib.parse.quote(identifier, safe=""),
            timeout=20,
        )
        filename, track_title = pick_archive_audio_file(meta.get("files"), query)
        if not filename:
            continue
        md = meta.get("metadata") or {}
        creator = md.get("creator") or doc.get("creator") or ""
        if isinstance(creator, list):
            creator = creator[0] if creator else ""
        item_title = md.get("title") or doc.get("title") or identifier
        if isinstance(item_title, list):
            item_title = item_title[0] if item_title else identifier
        chosen_title = str(track_title or item_title).strip()
        creator = str(creator).strip()
        display = (
            (creator + " - " + chosen_title)
            if creator and creator.lower() not in chosen_title.lower()
            else chosen_title
        )
        audio_url = (
            "https://archive.org/download/"
            + urllib.parse.quote(identifier, safe="")
            + "/"
            + urllib.parse.quote(filename, safe="/")
        )
        cover_url = (
            "https://archive.org/services/img/"
            + urllib.parse.quote(identifier, safe="")
        )
        return {
            "title": display,
            "cover": cover_url,
            "audio": audio_url,
        }
    return None


def match_custom_track(text):
    lowered = (text or "").lower()
    for key, entry in CUSTOM_TRACKS.items():
        if key.lower() in lowered and entry.get("audio"):
            return entry
    return None


def resolve_track(raw_query):
    q = raw_query.strip()
    if q in CACHE:
        return CACHE[q]

    if is_url(q) and is_direct_audio_url(q):
        name = os.path.basename(urllib.parse.urlparse(q).path) or q
        result = {
            "title": urllib.parse.unquote(name),
            "cover": "",
            "audio": q,
        }
        CACHE[q] = result
        return result

    search_term = q
    fallback_title = ""
    fallback_cover = ""
    if is_url(q):
        try:
            search_term, yt_title, yt_author, yt_thumb = lookup_youtube_oembed(q)
            fallback_title = (yt_author + " - " + yt_title) if yt_author else yt_title
            fallback_cover = yt_thumb
        except Exception as exc:
            print("OEMBED SKIP:", exc, flush=True)

    custom = match_custom_track(search_term) or match_custom_track(fallback_title)
    if custom:
        result = {
            "title": custom.get("title") or fallback_title or search_term,
            "cover": custom.get("cover") or fallback_cover,
            "audio": custom["audio"],
        }
        CACHE[q] = result
        return result

    match = search_internet_archive(search_term)
    if not match and fallback_title:
        match = search_internet_archive(fallback_title.replace(" - Topic", ""))
    if not match:
        raise RuntimeError(
            "No Internet Archive audio match for: " + (fallback_title or search_term)
        )

    if not match.get("cover") and fallback_cover:
        match["cover"] = fallback_cover
    CACHE[q] = match
    return match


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
            try:
                info = resolve_track(q)
                encoded = urllib.parse.quote(q, safe="")
                stream_path = "/stream?q=" + encoded
                cover_path = "/cover?q=" + encoded if info["cover"] else ""
                self.send_json(200, {
                    "title": info["title"],
                    "display": info["title"],
                    "stream": stream_path,
                    "stream_url": stream_path,
                    "audio": stream_path,
                    "audio_url": stream_path,
                    "url": stream_path,
                    "cover": cover_path,
                    "cover_url": cover_path,
                    "artwork": cover_path,
                    "thumbnail": cover_path,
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
                info = resolve_track(q)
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
                info = resolve_track(q)
                headers = {"User-Agent": UA}
                req_range = self.headers.get("Range")
                if req_range:
                    headers["Range"] = req_range
                req = urllib.request.Request(info["audio"], headers=headers)
                try:
                    resp = urllib.request.urlopen(req, timeout=30)
                    status_code = resp.getcode()
                except urllib.error.HTTPError as http_err:
                    if http_err.code == 206:
                        resp = http_err
                        status_code = 206
                    else:
                        raise
                with resp:
                    ctype = resp.headers.get("Content-Type", "audio/mpeg")
                    self.send_response(status_code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    clen = resp.headers.get("Content-Length")
                    if clen:
                        self.send_header("Content-Length", clen)
                    crange = resp.headers.get("Content-Range")
                    if crange:
                        self.send_header("Content-Range", crange)
                    self.send_header("Access-Control-Allow-Origin", "*")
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
    print("HoloWave listening on port", PORT, "source: internet-archive", flush=True)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), HoloWaveHandler)
    server.serve_forever()
