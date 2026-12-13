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
THEAUDIODB_KEY = os.environ.get("THEAUDIODB_KEY", "123").strip() or "123"
CACHE = {}

AUDIO_EXTS = (".mp3", ".m4a", ".ogg", ".flac", ".wav", ".aac")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def http_get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def is_url(value):
    return value.startswith("http://") or value.startswith("https://")


def is_direct_audio_url(value):
    path = urllib.parse.urlparse(value).path.lower()
    return path.endswith(AUDIO_EXTS)


def parse_archive_url(value):
    """Extracts (identifier, optional_filename) from archive.org /details/ or /download/ links."""
    parsed = urllib.parse.urlparse(value)
    host = (parsed.netloc or "").lower()
    if "archive.org" not in host:
        return None, None
    parts = [urllib.parse.unquote(p) for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0] in ("details", "download", "embed", "stream"):
        identifier = parts[1]
        filename = "/".join(parts[2:]) if len(parts) > 2 else None
        return identifier, filename
    return None, None


def pick_archive_audio_file(files, requested_file=None, hint_text=""):
    audio_files = []
    for entry in files or []:
        name = (entry.get("name") or "").strip()
        if not name or not name.lower().endswith(AUDIO_EXTS):
            continue
        if name.lower().endswith("_vbr.mp3") and any(
            (other.get("name") or "").lower() == name.lower().replace("_vbr.mp3", ".mp3")
            for other in files
        ):
            continue
        audio_files.append(entry)

    if not audio_files:
        return None

    if requested_file:
        req_low = requested_file.lower()
        for entry in audio_files:
            name = (entry.get("name") or "").strip()
            if name.lower() == req_low or os.path.basename(name).lower() == os.path.basename(req_low):
                return entry

    def ext_rank(name):
        low = name.lower()
        if low.endswith(".mp3"):
            return 0
        if low.endswith(".m4a"):
            return 1
        if low.endswith(".ogg"):
            return 2
        if low.endswith(".flac"):
            return 3
        return 4

    if hint_text:
        hint_low = hint_text.lower()
        best = max(
            audio_files,
            key=lambda e: (
                difflib.SequenceMatcher(
                    None,
                    hint_low,
                    os.path.splitext(os.path.basename(e.get("name") or ""))[0].lower(),
                ).ratio(),
                -ext_rank(e.get("name") or ""),
            ),
        )
        return best

    audio_files.sort(key=lambda e: (ext_rank(e.get("name") or ""), (e.get("name") or "").lower()))
    return audio_files[0]


def pick_archive_cover(identifier, files):
    for entry in files or []:
        name = (entry.get("name") or "").strip()
        low = name.lower()
        if (
            low.endswith(IMAGE_EXTS)
            and "thumb" not in low
            and "__ia_thumb" not in low
            and "spectrogram" not in low
        ):
            return (
                "https://archive.org/download/"
                + urllib.parse.quote(identifier, safe="")
                + "/"
                + urllib.parse.quote(name, safe="/")
            )
    return "https://archive.org/services/img/" + urllib.parse.quote(identifier, safe="")


def clean_lookup_text(value):
    text = str(value or "").strip()
    text = re.sub(r"^\d+[\s._-]+", "", text)
    text = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", text)
    text = text.replace("_", " ")
    text = re.sub(r"\s+", " ", text).strip(" -|")
    return text


def split_artist_candidates(artist_raw):
    cleaned = clean_lookup_text(artist_raw)
    if not cleaned:
        return []
    out = [cleaned]
    for part in re.split(r"\s*(?:,|&|/|\band\b|\bfeat\.?\b|\bft\.?\b)\s*", cleaned, flags=re.IGNORECASE):
        part = part.strip()
        if part and part.lower() not in [x.lower() for x in out]:
            out.append(part)
    return out


def lookup_theaudiodb_cover(artist="", album="", track=""):
    """Looks up album/track cover art on TheAudioDB using the free public key."""
    base = "https://www.theaudiodb.com/api/v1/json/" + urllib.parse.quote(THEAUDIODB_KEY, safe="")
    album_q = clean_lookup_text(album)
    track_q = clean_lookup_text(track)

    if not artist and " - " in track_q:
        parts = track_q.split(" - ", 1)
        artist = parts[0].strip()
        track_q = parts[1].strip()

    artist_candidates = split_artist_candidates(artist)

    def fetch_album_thumb(album_id):
        if not album_id:
            return ""
        try:
            alb_data = http_get_json(
                base + "/album.php?m=" + urllib.parse.quote(str(album_id), safe=""),
                timeout=10,
            )
            albums = alb_data.get("album") or []
            if albums and isinstance(albums, list):
                return (albums[0].get("strAlbumThumb") or "").strip()
        except Exception as exc:
            print("AUDIODB ALBUM ID SKIP:", exc, flush=True)
        return ""

    for artist_q in artist_candidates:
        if album_q:
            try:
                url = (
                    base
                    + "/searchalbum.php?s="
                    + urllib.parse.quote(artist_q)
                    + "&a="
                    + urllib.parse.quote(album_q)
                )
                data = http_get_json(url, timeout=10)
                albums = data.get("album") or []
                if albums and isinstance(albums, list):
                    thumb = (albums[0].get("strAlbumThumb") or "").strip()
                    if thumb:
                        return thumb
            except Exception as exc:
                print("AUDIODB SEARCHALBUM SKIP:", exc, flush=True)

        if track_q:
            try:
                url = (
                    base
                    + "/searchtrack.php?s="
                    + urllib.parse.quote(artist_q)
                    + "&t="
                    + urllib.parse.quote(track_q)
                )
                data = http_get_json(url, timeout=10)
                tracks = data.get("track") or []
                if tracks and isinstance(tracks, list):
                    first = tracks[0]
                    thumb = (first.get("strTrackThumb") or "").strip()
                    if thumb:
                        return thumb
                    thumb = fetch_album_thumb(first.get("idAlbum"))
                    if thumb:
                        return thumb
            except Exception as exc:
                print("AUDIODB SEARCHTRACK SKIP:", exc, flush=True)

        try:
            url = base + "/searchalbum.php?s=" + urllib.parse.quote(artist_q)
            data = http_get_json(url, timeout=10)
            albums = data.get("album") or []
            if isinstance(albums, list) and albums:
                target = (album_q or track_q).lower()
                if target:
                    best = max(
                        albums,
                        key=lambda a: difflib.SequenceMatcher(
                            None, target, (a.get("strAlbum") or "").lower()
                        ).ratio(),
                    )
                    score = difflib.SequenceMatcher(
                        None, target, (best.get("strAlbum") or "").lower()
                    ).ratio()
                    if score >= 0.45 and best.get("strAlbumThumb"):
                        return best["strAlbumThumb"].strip()
                for entry in albums:
                    thumb = (entry.get("strAlbumThumb") or "").strip()
                    if thumb:
                        return thumb
        except Exception as exc:
            print("AUDIODB ARTIST ALBUMS SKIP:", exc, flush=True)

    return ""


def lookup_itunes_artwork(artist="", album="", track=""):
    """Fallback metadata-only square album art lookup when TheAudioDB misses."""
    parts = []
    artist_list = split_artist_candidates(artist)
    if artist_list:
        parts.append(artist_list[0])
    if clean_lookup_text(track):
        parts.append(clean_lookup_text(track))
    elif clean_lookup_text(album):
        parts.append(clean_lookup_text(album))
    term = " ".join(parts).strip()
    if not term:
        return ""
    try:
        url = (
            "https://itunes.apple.com/search?media=music&entity=song&limit=5&term="
            + urllib.parse.quote(term)
        )
        data = http_get_json(url, timeout=10)
        results = data.get("results") or []
        if not results:
            return ""
        want = clean_lookup_text(track or album).lower()
        best = max(
            results,
            key=lambda r: difflib.SequenceMatcher(
                None, want, (r.get("trackName") or "").lower()
            ).ratio(),
        )
        score = difflib.SequenceMatcher(
            None, want, (best.get("trackName") or "").lower()
        ).ratio()
        if want and score < 0.45:
            return ""
        art = (best.get("artworkUrl100") or "").strip()
        if art:
            return art.replace("100x100bb", "300x300bb")
    except Exception as exc:
        print("ITUNES ART SKIP:", exc, flush=True)
    return ""


def resolve_archive_item(identifier, requested_file=None, hint_text=""):
    meta_url = "https://archive.org/metadata/" + urllib.parse.quote(identifier, safe="")
    data = http_get_json(meta_url, timeout=20)
    metadata = data.get("metadata") or {}
    files = data.get("files") or []

    chosen = pick_archive_audio_file(files, requested_file=requested_file, hint_text=hint_text)
    if not chosen:
        raise RuntimeError("No playable audio file inside archive item: " + identifier)

    fname = chosen["name"]
    audio_url = (
        "https://archive.org/download/"
        + urllib.parse.quote(identifier, safe="")
        + "/"
        + urllib.parse.quote(fname, safe="/")
    )

    creator = chosen.get("creator") or chosen.get("artist") or metadata.get("creator") or ""
    if isinstance(creator, list):
        creator = ", ".join(str(c) for c in creator if c)
    creator = str(creator).strip()

    track_title = (chosen.get("title") or "").strip()
    if not track_title:
        track_title = os.path.splitext(os.path.basename(fname))[0].replace("_", " ").strip()

    album_name = chosen.get("album") or metadata.get("title") or ""
    if isinstance(album_name, list):
        album_name = str(album_name[0])
    album_name = str(album_name).strip()

    if creator and creator.lower() not in track_title.lower():
        display = creator + " - " + track_title
    elif track_title:
        display = track_title
    else:
        display = album_name or identifier

    cover_url = lookup_theaudiodb_cover(
        artist=creator,
        album=album_name,
        track=track_title,
    )
    if not cover_url:
        cover_url = lookup_itunes_artwork(
            artist=creator,
            album=album_name,
            track=track_title,
        )
    if not cover_url:
        cover_url = pick_archive_cover(identifier, files)

    print("COVER SELECTED:", display, "->", cover_url, flush=True)
    return {
        "title": display,
        "cover": cover_url,
        "audio": audio_url,
    }


def search_archive(query):
    lucene = "mediatype:(audio OR etree) AND (" + query + ")"
    params = urllib.parse.urlencode(
        {
            "q": lucene,
            "fl[]": ["identifier", "title", "creator"],
            "sort[]": "downloads desc",
            "rows": 5,
            "output": "json",
        },
        doseq=True,
    )
    data = http_get_json("https://archive.org/advancedsearch.php?" + params, timeout=20)
    docs = (data.get("response") or {}).get("docs") or []
    for doc in docs:
        ident = doc.get("identifier")
        if not ident:
            continue
        try:
            return resolve_archive_item(ident, hint_text=query)
        except Exception as exc:
            print("ARCHIVE ITEM SKIP:", ident, exc, flush=True)
    return None


def resolve_track(raw_query):
    q = raw_query.strip()
    if q in CACHE:
        return CACHE[q]

    if is_url(q):
        ident, req_file = parse_archive_url(q)
        if ident:
            result = resolve_archive_item(ident, requested_file=req_file)
            CACHE[q] = result
            return result
        if is_direct_audio_url(q):
            name = os.path.splitext(os.path.basename(urllib.parse.urlparse(q).path))[0] or q
            clean_name = urllib.parse.unquote(name).replace("_", " ").strip()
            cover = lookup_theaudiodb_cover(track=clean_name) or lookup_itunes_artwork(track=clean_name)
            result = {
                "title": clean_name,
                "cover": cover,
                "audio": q,
            }
            CACHE[q] = result
            return result
        raise RuntimeError("Paste an archive.org link or song name")

    match = search_archive(q)
    if not match:
        raise RuntimeError("No Internet Archive audio found for: " + q)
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
                self.send_json(400, {"error": "Paste an archive.org link or song name"})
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
    print("HoloWave listening on port", PORT, "mode: archive-direct+theaudiodb+art", flush=True)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), HoloWaveHandler)
    server.serve_forever()
