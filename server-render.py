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

# Add your own full-length direct MP3/M4A links here (lowercase keyword -> details).
# Any search or pasted link matching a keyword plays your full track first,
# while still grabbing cover art automatically if "cover" is left blank.
CUSTOM_TRACKS = {
    # "life is a highway": {
    #     "title": "Rascal Flatts - Life Is a Highway",
    #     "audio": "https://example.com/music/life-is-a-highway.mp3",
    #     "cover": "",
    # },
}

BOOTLEG_WORDS = (
    "remix",
    "flip",
    "edit",
    "bootleg",
    "mashup",
    "cover",
    "karaoke",
    "instrumental",
    "tribute",
    "nightcore",
    "slowed",
    "reverb",
    "sped up",
    "8d",
    "parody",
    "live",
    "acoustic",
    "lo-fi",
    "lofi",
)


def http_get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def is_url(value):
    return value.startswith("http://") or value.startswith("https://")


def is_direct_audio_url(value):
    path = urllib.parse.urlparse(value).path.lower()
    return path.endswith((".mp3", ".m4a", ".aac", ".ogg", ".wav", ".flac"))


def norm_words(text):
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1]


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


def search_itunes(query):
    url = (
        "https://itunes.apple.com/search?media=music&entity=song&limit=1&term="
        + urllib.parse.quote(query)
    )
    data = http_get_json(url)
    results = data.get("results") or []
    if not results:
        return None
    item = results[0]
    artist = (item.get("artistName") or "").strip()
    title = (item.get("trackName") or query).strip()
    display = (artist + " - " + title) if artist else title
    cover = (item.get("artworkUrl100") or "").replace("100x100bb", "300x300bb")
    preview = item.get("previewUrl") or ""
    if not preview:
        return None
    return {
        "title": display,
        "artist": artist,
        "track": title,
        "cover": cover,
        "audio": preview,
    }


def search_audius(query, expected_artist="", expected_track=""):
    try:
        host_data = http_get_json("https://api.audius.co", timeout=10)
        hosts = host_data.get("data") or []
        if not hosts:
            return None
        api_host = hosts[0].rstrip("/")
        search_url = (
            api_host
            + "/v1/tracks/search?app_name=HoloWave&query="
            + urllib.parse.quote(query)
        )
        res = http_get_json(search_url, timeout=15)
        tracks = res.get("data") or []
        if not tracks:
            return None

        req_lower = (query + " " + expected_track).lower()
        artist_words = norm_words(expected_artist)
        title_words = norm_words(expected_track) if expected_track else norm_words(query)

        for track in tracks[:10]:
            if not track.get("is_streamable", True):
                continue
            title = (track.get("title") or "").strip()
            user = ((track.get("user") or {}).get("name") or "").strip()
            t_lower = title.lower()
            u_lower = user.lower()
            combined = u_lower + " " + t_lower

            # Reject remixes, covers, edits, slowed/reverb, and karaoke unless asked for.
            if any(bw in t_lower and bw not in req_lower for bw in BOOTLEG_WORDS):
                continue

            # When we know the official artist and title, require both to match.
            if artist_words and not all(w in combined for w in artist_words):
                continue
            if title_words and not all(w in combined for w in title_words):
                continue

            track_id = track.get("id")
            if not track_id:
                continue
            artwork = track.get("artwork") or {}
            cover = artwork.get("480x480") or artwork.get("150x150") or ""
            display = (user + " - " + title) if user and u_lower not in t_lower else title
            return {
                "title": display,
                "cover": cover,
                "audio": api_host + "/v1/tracks/" + urllib.parse.quote(str(track_id)) + "/stream?app_name=HoloWave",
            }
    except Exception as exc:
        print("AUDIUS SEARCH SKIP:", exc, flush=True)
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
            raise RuntimeError("Could not read link title: " + str(exc))

    itunes_match = search_itunes(search_term)
    if not itunes_match and fallback_title:
        itunes_match = search_itunes(fallback_title.replace(" - Topic", ""))

    custom = match_custom_track(search_term) or match_custom_track(fallback_title)
    if custom:
        cover = custom.get("cover") or (itunes_match["cover"] if itunes_match else fallback_cover)
        title = custom.get("title") or (itunes_match["title"] if itunes_match else (fallback_title or search_term))
        result = {
            "title": title,
            "cover": cover,
            "audio": custom["audio"],
        }
        CACHE[q] = result
        return result

    exp_artist = itunes_match["artist"] if itunes_match else ""
    exp_track = itunes_match["track"] if itunes_match else ""
    audius_match = search_audius(search_term, exp_artist, exp_track)
    if audius_match:
        if itunes_match and itunes_match.get("cover"):
            audius_match["cover"] = itunes_match["cover"]
            audius_match["title"] = itunes_match["title"]
        elif not audius_match.get("cover"):
            audius_match["cover"] = fallback_cover
        CACHE[q] = audius_match
        return audius_match

    if itunes_match:
        cover = itunes_match["cover"] or fallback_cover
        result = {
            "title": itunes_match["title"] + " (official 30s preview)",
            "cover": cover,
            "audio": itunes_match["audio"],
        }
        CACHE[q] = result
        return result

    raise RuntimeError("No catalog match found for: " + (fallback_title or search_term))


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
                    ctype = resp.headers.get("Content-Type", "audio/mp4")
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
    print("HoloWave listening on port", PORT, "files:", os.listdir(BASE_DIR), flush=True)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), HoloWaveHandler)
    server.serve_forever()
