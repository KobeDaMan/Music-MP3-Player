import base64
import difflib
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

# Self-hosted hifi-api configuration (set via Render Environment Variables):
#   HIFI_API_URL   -> e.g. "https://your-hifi-api.example.com" (no trailing slash)
#   HIFI_API_TOKEN -> optional Bearer token if your proxy requires auth
#   HIFI_QUALITY   -> defaults to "HIGH" (320 kbps AAC); also accepts "LOSSLESS" or "LOW"
HIFI_API_URL = os.environ.get("HIFI_API_URL", "").strip().rstrip("/")
HIFI_API_TOKEN = os.environ.get("HIFI_API_TOKEN", "").strip()
HIFI_QUALITY = os.environ.get("HIFI_QUALITY", "HIGH").strip().upper()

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


def hifi_headers():
    headers = {"User-Agent": UA}
    if HIFI_API_TOKEN:
        headers["Authorization"] = "Bearer " + HIFI_API_TOKEN
    return headers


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


def tidal_cover_url(cover_id, size="320x320"):
    if not cover_id:
        return ""
    if is_url(str(cover_id)):
        return str(cover_id)
    slug = str(cover_id).strip().replace("-", "/")
    return "https://resources.tidal.com/images/" + slug + "/" + size + ".jpg"


def unwrap_data(payload):
    if isinstance(payload, dict) and isinstance(payload.get("data"), (dict, list)):
        return payload["data"]
    return payload


def extract_search_items(payload):
    body = unwrap_data(payload)
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        if isinstance(body.get("items"), list):
            return body["items"]
        if isinstance(body.get("tracks"), dict) and isinstance(body["tracks"].get("items"), list):
            return body["tracks"]["items"]
        if isinstance(body.get("tracks"), list):
            return body["tracks"]
    return []


def extract_stream_url(track_payload):
    body = unwrap_data(track_payload)
    if isinstance(body, list):
        for entry in body:
            if isinstance(entry, dict) and entry.get("OriginalTrackUrl"):
                return entry["OriginalTrackUrl"]
        for entry in body:
            if isinstance(entry, dict) and entry.get("manifest"):
                decoded = decode_tidal_manifest(entry["manifest"])
                if decoded:
                    return decoded
        return ""
    if isinstance(body, dict):
        if body.get("OriginalTrackUrl"):
            return body["OriginalTrackUrl"]
        if body.get("streamUrl"):
            return body["streamUrl"]
        if body.get("url"):
            return body["url"]
        if body.get("manifest"):
            return decode_tidal_manifest(body["manifest"])
    return ""


def decode_tidal_manifest(manifest_b64):
    try:
        raw = base64.b64decode(manifest_b64).decode("utf-8", errors="ignore").strip()
        if raw.startswith("{"):
            parsed = json.loads(raw)
            urls = parsed.get("urls") or []
            if urls:
                return urls[0]
        match = re.search(r"https?://[^\s<>"]+", raw)
        if match:
            return match.group(0)
    except Exception as exc:
        print("MANIFEST DECODE SKIP:", exc, flush=True)
    return ""


def spellfix_via_itunes(query):
    """Uses Apple's public iTunes metadata search solely to fix voice-typing typos."""
    try:
        url = (
            "https://itunes.apple.com/search?media=music&entity=song&limit=3&term="
            + urllib.parse.quote(query)
        )
        data = http_get_json(url, timeout=10)
        results = data.get("results") or []
        if not results:
            return []
        suggestions = []
        for entry in results:
            artist = (entry.get("artistName") or "").strip()
            track = (entry.get("trackName") or "").strip()
            if track:
                combined = (artist + " " + track).strip()
                if combined not in suggestions:
                    suggestions.append(combined)
                if track not in suggestions:
                    suggestions.append(track)
        return suggestions
    except Exception as exc:
        print("SPELLFIX SKIP:", exc, flush=True)
        return []


def build_candidate_queries(query):
    candidates = []

    def add(value):
        cleaned = re.sub(r"\s+", " ", (value or "")).strip(" -|")
        if cleaned and cleaned.lower() not in [c.lower() for c in candidates]:
            candidates.append(cleaned)

    add(query)
    # Normalize common voice-dictation spelling variants (e.g., riding -> ridin').
    no_apostrophe = query.replace("'", "").replace("\u2019", "")
    add(no_apostrophe)
    ing_variant = re.sub(r"\b([a-zA-Z]{3,})ing\b", r"\1in", no_apostrophe)
    add(ing_variant)
    for suggestion in spellfix_via_itunes(query):
        add(suggestion)
    return candidates


def item_artist_name(item):
    if isinstance(item.get("artist"), dict):
        return (item["artist"].get("name") or "").strip()
    if isinstance(item.get("artists"), list) and item["artists"]:
        first_artist = item["artists"][0]
        if isinstance(first_artist, dict):
            return (first_artist.get("name") or "").strip()
        return str(first_artist).strip()
    return ""


def pick_best_item(items, target_query):
    target = target_query.lower()
    best_item = items[0]
    best_score = -1.0
    for item in items[:10]:
        if not item.get("id"):
            continue
        title = (item.get("title") or "").strip().lower()
        artist = item_artist_name(item).lower()
        combo = (artist + " " + title).strip()
        score = max(
            difflib.SequenceMatcher(None, target, title).ratio(),
            difflib.SequenceMatcher(None, target, combo).ratio(),
        )
        if score > best_score:
            best_score = score
            best_item = item
    return best_item


def search_hifi_api(query):
    if not HIFI_API_URL:
        raise RuntimeError("Set HIFI_API_URL in Render Environment Variables first")

    items = []
    matched_term = query
    for candidate in build_candidate_queries(query):
        search_url = (
            HIFI_API_URL
            + "/search/?s="
            + urllib.parse.quote(candidate)
        )
        search_data = http_get_json(search_url, timeout=20, extra_headers=hifi_headers())
        found = extract_search_items(search_data)
        if found:
            items = found
            matched_term = candidate
            break

    if not items:
        return None

    item = pick_best_item(items, matched_term)
    track_id = item.get("id")
    if not track_id:
        return None

    title = (item.get("title") or query).strip()
    artist = item_artist_name(item)

    cover_id = ""
    if isinstance(item.get("album"), dict):
        cover_id = item["album"].get("cover") or ""
    if not cover_id:
        cover_id = item.get("cover") or ""

    track_url = (
        HIFI_API_URL
        + "/track/?id="
        + urllib.parse.quote(str(track_id))
        + "&quality="
        + urllib.parse.quote(HIFI_QUALITY)
    )
    track_data = http_get_json(track_url, timeout=20, extra_headers=hifi_headers())
    stream_url = extract_stream_url(track_data)
    if not stream_url:
        raise RuntimeError("hifi-api returned no direct stream URL for track " + str(track_id))

    display = (artist + " - " + title) if artist and artist.lower() not in title.lower() else title
    return {
        "title": display,
        "cover": tidal_cover_url(cover_id, size="320x320"),
        "audio": stream_url,
    }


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

    match = search_hifi_api(search_term)
    if not match and fallback_title:
        match = search_hifi_api(fallback_title.replace(" - Topic", ""))
    if not match:
        raise RuntimeError("No hifi-api match found for: " + (fallback_title or search_term))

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
    print(
        "HoloWave listening on port",
        PORT,
        "hifi_configured:",
        bool(HIFI_API_URL),
        "quality:",
        HIFI_QUALITY,
        flush=True,
    )
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), HoloWaveHandler)
    server.serve_forever()
