import difflib
import http.server
import json
import os
import re
import struct
import urllib.error
import urllib.parse
import urllib.request

PORT = int(os.environ.get("PORT", "10000"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (compatible; HoloWave/1.0)"
THEAUDIODB_KEY = os.environ.get("THEAUDIODB_KEY", "123").strip() or "123"
CACHE = {}
EMBEDDED_ART_CACHE = {}

AUDIO_EXTS = (".mp3", ".m4a", ".ogg", ".flac", ".wav", ".aac")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def http_get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_get_range(url, start=0, end=1048575, timeout=15):
    headers = {
        "User-Agent": UA,
        "Range": "bytes=%d-%d" % (start, end),
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as http_err:
        if http_err.code == 206:
            return http_err.read()
        raise


def is_url(value):
    return value.startswith("http://") or value.startswith("https://")


def is_direct_audio_url(value):
    path = urllib.parse.urlparse(value).path.lower()
    return path.endswith(AUDIO_EXTS)


def parse_flac_picture(head):
    """Parses a FLAC METADATA_BLOCK_PICTURE (block type 6) from the file header bytes."""
    if len(head) < 8 or head[:4] != b"fLaC":
        return None
    pos = 4
    fallback = None
    while pos + 4 <= len(head):
        header_byte = head[pos]
        is_last = bool(header_byte & 0x80)
        block_type = header_byte & 0x7F
        block_len = int.from_bytes(head[pos + 1 : pos + 4], "big")
        pos += 4
        if pos + block_len > len(head):
            break
        if block_type == 6 and block_len >= 32:
            blk = head[pos : pos + block_len]
            try:
                p = 0
                pic_type = struct.unpack(">I", blk[p : p + 4])[0]
                p += 4
                mime_len = struct.unpack(">I", blk[p : p + 4])[0]
                p += 4
                mime = blk[p : p + mime_len].decode("ascii", errors="ignore").strip() or "image/jpeg"
                p += mime_len
                desc_len = struct.unpack(">I", blk[p : p + 4])[0]
                p += 4 + desc_len
                p += 16  # width, height, depth, indexed colors
                data_len = struct.unpack(">I", blk[p : p + 4])[0]
                p += 4
                img_bytes = blk[p : p + data_len]
                if img_bytes:
                    if mime == "image/jpg":
                        mime = "image/jpeg"
                    if pic_type == 3:  # Front cover
                        return mime, img_bytes
                    if fallback is None:
                        fallback = (mime, img_bytes)
            except Exception:
                pass
        pos += block_len
        if is_last:
            break
    return fallback


def _syncsafe_to_int(b):
    return ((b[0] & 0x7F) << 21) | ((b[1] & 0x7F) << 14) | ((b[2] & 0x7F) << 7) | (b[3] & 0x7F)


def parse_id3_apic(head):
    """Parses an ID3v2.3 / ID3v2.4 APIC frame from the start of an MP3 file."""
    if len(head) < 10 or head[:3] != b"ID3":
        return None
    ver_major = head[3]
    tag_size = _syncsafe_to_int(head[6:10])
    limit = min(len(head), 10 + tag_size)
    pos = 10
    fallback = None
    while pos + 10 <= limit:
        frame_id = head[pos : pos + 4]
        if frame_id == b"\x00\x00\x00\x00":
            break
        raw_size = head[pos + 4 : pos + 8]
        frame_size = _syncsafe_to_int(raw_size) if ver_major == 4 else struct.unpack(">I", raw_size)[0]
        pos += 10
        if frame_size <= 0 or pos + frame_size > limit:
            break
        if frame_id == b"APIC":
            frame = head[pos : pos + frame_size]
            try:
                enc = frame[0]
                mime_end = frame.index(b"\x00", 1)
                mime = frame[1:mime_end].decode("ascii", errors="ignore").strip() or "image/jpeg"
                pic_type = frame[mime_end + 1]
                desc_start = mime_end + 2
                if enc in (1, 2):
                    sep = frame.find(b"\x00\x00", desc_start)
                    img_start = sep + 2 if sep != -1 else desc_start
                else:
                    sep = frame.find(b"\x00", desc_start)
                    img_start = sep + 1 if sep != -1 else desc_start
                img_bytes = frame[img_start:]
                if img_bytes:
                    if mime == "image/jpg":
                        mime = "image/jpeg"
                    if pic_type == 3:
                        return mime, img_bytes
                    if fallback is None:
                        fallback = (mime, img_bytes)
            except Exception:
                pass
        pos += frame_size
    return fallback


def extract_embedded_cover(audio_url):
    """Reads only the header of a remote FLAC or MP3 file to extract embedded album art."""
    if audio_url in EMBEDDED_ART_CACHE:
        return EMBEDDED_ART_CACHE[audio_url]
    try:
        head = http_get_range(audio_url, start=0, end=1572863, timeout=15)
        art = parse_flac_picture(head) or parse_id3_apic(head)
        if art:
            EMBEDDED_ART_CACHE[audio_url] = art
            return art
    except Exception as exc:
        print("EMBEDDED ART SKIP:", exc, flush=True)
    EMBEDDED_ART_CACHE[audio_url] = None
    return None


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
        return max(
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

    audio_files.sort(key=lambda e: (ext_rank(e.get("name") or ""), (e.get("name") or "").lower()))
    return audio_files[0]


def clean_lookup_text(value):
    text = str(value or "").strip()
    text = re.sub(r"^\d+[\s._-]+", "", text)
    text = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", text)
    text = text.replace("_", " ")
    text = re.sub(r"\s+", " ", text).strip(" -|")
    return text


def primary_artist_name(artist_raw):
    """Keeps the full primary credit (e.g. 'Thomas & Friends') while dropping ', Mattel'."""
    first_credit = str(artist_raw or "").split(",")[0]
    return clean_lookup_text(first_credit)


def extract_real_ia_cover(identifier, data):
    """Uses IA's extracted item cover or non-waveform image file when present."""
    misc = data.get("misc") or {}
    misc_img = str(misc.get("image") or "").strip()
    if misc_img and "waveform" not in misc_img.lower() and "spectrogram" not in misc_img.lower():
        if misc_img.startswith("//"):
            return "https:" + misc_img
        if misc_img.startswith("/"):
            return "https://archive.org" + misc_img
        if is_url(misc_img):
            return misc_img

    for entry in data.get("files") or []:
        name = (entry.get("name") or "").strip()
        low = name.lower()
        if (
            low.endswith(IMAGE_EXTS)
            and "waveform" not in low
            and "spectrogram" not in low
            and "__ia_thumb" not in low
            and "thumb" not in low
        ):
            return (
                "https://archive.org/download/"
                + urllib.parse.quote(identifier, safe="")
                + "/"
                + urllib.parse.quote(name, safe="/")
            )
    return ""


def lookup_strict_theaudiodb_cover(artist, track="", album=""):
    """Strict exact-artist verification so 'Thomas & Friends' never matches 'Friends'."""
    if not artist:
        return ""
    want_artist = artist.lower().strip()
    base = "https://www.theaudiodb.com/api/v1/json/" + urllib.parse.quote(THEAUDIODB_KEY, safe="")

    if track:
        try:
            url = (
                base
                + "/searchtrack.php?s="
                + urllib.parse.quote(artist)
                + "&t="
                + urllib.parse.quote(track)
            )
            res = http_get_json(url, timeout=10)
            for item in res.get("track") or []:
                got_artist = (item.get("strArtist") or "").strip().lower()
                if got_artist == want_artist:
                    thumb = (item.get("strTrackThumb") or "").strip()
                    if thumb:
                        return thumb
        except Exception as exc:
            print("AUDIODB TRACK SKIP:", exc, flush=True)

    if album:
        try:
            url = (
                base
                + "/searchalbum.php?s="
                + urllib.parse.quote(artist)
                + "&a="
                + urllib.parse.quote(album)
            )
            res = http_get_json(url, timeout=10)
            for item in res.get("album") or []:
                got_artist = (item.get("strArtist") or "").strip().lower()
                if got_artist == want_artist:
                    thumb = (item.get("strAlbumThumb") or "").strip()
                    if thumb:
                        return thumb
        except Exception as exc:
            print("AUDIODB ALBUM SKIP:", exc, flush=True)

    try:
        url = base + "/search.php?s=" + urllib.parse.quote(artist)
        res = http_get_json(url, timeout=10)
        artists = res.get("artists") or []
        if artists:
            match = artists[0]
            got_artist = (match.get("strArtist") or "").strip().lower()
            thumb = (match.get("strArtistThumb") or "").strip()
            if got_artist == want_artist and thumb:
                return thumb
    except Exception as exc:
        print("AUDIODB ARTIST SKIP:", exc, flush=True)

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

    raw_creator = chosen.get("creator") or chosen.get("artist") or metadata.get("creator") or ""
    if isinstance(raw_creator, list):
        raw_creator = raw_creator[0] if raw_creator else ""
    artist = primary_artist_name(raw_creator)

    track_title = (chosen.get("title") or "").strip()
    if not track_title:
        track_title = os.path.splitext(os.path.basename(fname))[0].replace("_", " ").strip()

    album_name = chosen.get("album") or metadata.get("title") or ""
    if isinstance(album_name, list):
        album_name = str(album_name[0])
    album_name = clean_lookup_text(album_name)

    display = (
        artist + " - " + track_title
        if artist and artist.lower() not in track_title.lower()
        else track_title
    )

    # 1. Check embedded artwork directly inside the FLAC/MP3 file first
    embedded = extract_embedded_cover(audio_url)
    if embedded:
        cover_url = "embedded:" + audio_url
    else:
        # 2. Fall back to non-waveform IA image -> strict TheAudioDB -> IA default thumb
        cover_url = extract_real_ia_cover(identifier, data)
        if not cover_url:
            cover_url = lookup_strict_theaudiodb_cover(
                artist=artist,
                track=clean_lookup_text(track_title),
                album=album_name,
            )
        if not cover_url:
            cover_url = "https://archive.org/services/img/" + urllib.parse.quote(identifier, safe="")

    print("COVER SELECTED:", display, "->", cover_url[:90], flush=True)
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
            artist = ""
            track = clean_name
            if " - " in clean_name:
                artist, track = [p.strip() for p in clean_name.split(" - ", 1)]
                artist = primary_artist_name(artist)
            embedded = extract_embedded_cover(q)
            if embedded:
                cover = "embedded:" + q
            else:
                cover = lookup_strict_theaudiodb_cover(artist=artist, track=track)
            result = {
                "title": (artist + " - " + track) if artist else track,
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
                cover_ref = info["cover"]
                if not cover_ref:
                    self.send_bytes(404, "text/plain; charset=utf-8", b"No cover")
                    return
                if cover_ref.startswith("embedded:"):
                    audio_url = cover_ref[len("embedded:"):]
                    art = extract_embedded_cover(audio_url)
                    if art:
                        mime, img_bytes = art
                        self.send_bytes(200, mime, img_bytes)
                        return
                    self.send_bytes(404, "text/plain; charset=utf-8", b"Embedded cover missing")
                    return
                req = urllib.request.Request(cover_ref, headers={"User-Agent": UA})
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
    print("HoloWave listening on port", PORT, "mode: embedded-art+archive+theaudiodb", flush=True)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), HoloWaveHandler)
    server.serve_forever()
