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
ITEM_META_CACHE = {}
EMBEDDED_ART_CACHE = {}

AUDIO_EXTS = (".mp3", ".m4a", ".ogg", ".flac", ".wav", ".aac")
FORMAT_PRIORITY = (".flac", ".mp3", ".m4a", ".ogg", ".wav", ".aac")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def http_get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_get_range(url, start=0, end=2097151, timeout=15):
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


def get_audio_ext(filename):
    ext = os.path.splitext(str(filename or "").strip())[1].lower()
    return ext if ext in AUDIO_EXTS else ""


def is_direct_audio_url(value):
    path = urllib.parse.urlparse(value).path.lower()
    return path.endswith(AUDIO_EXTS)


def parse_flac_picture(head):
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
                p += 16
                data_len = struct.unpack(">I", blk[p : p + 4])[0]
                p += 4
                img_bytes = blk[p : p + data_len]
                if img_bytes:
                    if mime == "image/jpg":
                        mime = "image/jpeg"
                    if pic_type == 3:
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
    if audio_url in EMBEDDED_ART_CACHE:
        return EMBEDDED_ART_CACHE[audio_url]
    try:
        head = http_get_range(audio_url, start=0, end=2097151, timeout=15)
        art = parse_flac_picture(head) or parse_id3_apic(head)
        if art:
            EMBEDDED_ART_CACHE[audio_url] = art
            return art
    except Exception as exc:
        print("EMBEDDED ART SKIP:", exc, flush=True)
    EMBEDDED_ART_CACHE[audio_url] = None
    return None


def parse_archive_url(value):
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


def clean_lookup_text(value):
    text = str(value or "").strip()
    text = re.sub(r"^\d+[\s._-]+", "", text)
    text = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", text)
    text = text.replace("_", " ")
    text = re.sub(r"\s+", " ", text).strip(" -|")
    return text


def primary_artist_name(artist_raw):
    first_credit = str(artist_raw or "").split(",")[0]
    return clean_lookup_text(first_credit)


def extract_real_ia_cover(identifier, data):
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
                if (item.get("strArtist") or "").strip().lower() == want_artist:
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
                if (item.get("strArtist") or "").strip().lower() == want_artist:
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
            if (match.get("strArtist") or "").strip().lower() == want_artist:
                thumb = (match.get("strArtistThumb") or "").strip()
                if thumb:
                    return thumb
    except Exception as exc:
        print("AUDIODB ARTIST SKIP:", exc, flush=True)
    return ""


def get_ia_metadata(identifier):
    if identifier in ITEM_META_CACHE:
        return ITEM_META_CACHE[identifier]
    meta_url = "https://archive.org/metadata/" + urllib.parse.quote(identifier, safe="")
    data = http_get_json(meta_url, timeout=20)
    ITEM_META_CACHE[identifier] = data
    return data


def filter_single_format(files, requested_file=None):
    """Locks the playlist to one exact file extension (never mixing FLAC, MP3, M4A, etc.)."""
    raw_audio = []
    for entry in files or []:
        name = (entry.get("name") or "").strip()
        ext = get_audio_ext(name)
        if not name or not ext:
            continue
        raw_audio.append((entry, ext))

    if not raw_audio:
        return [], ""

    target_ext = get_audio_ext(requested_file) if requested_file else ""
    if not target_ext:
        present = {ext for _, ext in raw_audio}
        for ext in FORMAT_PRIORITY:
            if ext in present:
                target_ext = ext
                break

    filtered = [entry for entry, ext in raw_audio if ext == target_ext]
    if target_ext == ".mp3":
        names_low = {(e.get("name") or "").strip().lower() for e in filtered}
        deduped = [
            e
            for e in filtered
            if not (
                (e.get("name") or "").strip().lower().endswith("_vbr.mp3")
                and (e.get("name") or "").strip().lower().replace("_vbr.mp3", ".mp3") in names_low
            )
        ]
        if deduped:
            filtered = deduped

    filtered.sort(key=lambda e: (e.get("name") or "").lower())
    return filtered, target_ext.lstrip(".")


def build_track_payload(identifier, data, entry, fmt_label):
    metadata = data.get("metadata") or {}
    fname = entry["name"]
    audio_url = (
        "https://archive.org/download/"
        + urllib.parse.quote(identifier, safe="")
        + "/"
        + urllib.parse.quote(fname, safe="/")
    )
    raw_creator = entry.get("creator") or entry.get("artist") or metadata.get("creator") or ""
    if isinstance(raw_creator, list):
        raw_creator = raw_creator[0] if raw_creator else ""
    artist = primary_artist_name(raw_creator)

    track_title = (entry.get("title") or "").strip()
    if not track_title:
        track_title = os.path.splitext(os.path.basename(fname))[0].replace("_", " ").strip()

    display = (
        artist + " - " + track_title
        if artist and artist.lower() not in track_title.lower()
        else track_title
    )
    encoded_audio = urllib.parse.quote(audio_url, safe="")
    stream_path = "/stream?u=" + encoded_audio
    cover_path = "/cover?id=" + urllib.parse.quote(identifier, safe="") + "&u=" + encoded_audio
    return {
        "title": display,
        "display": display,
        "format": fmt_label,
        "stream": stream_path,
        "stream_url": stream_path,
        "audio": stream_path,
        "audio_url": stream_path,
        "url": stream_path,
        "cover": cover_path,
        "cover_url": cover_path,
        "artwork": cover_path,
        "thumbnail": cover_path,
    }


def resolve_bundle(raw_query):
    q = raw_query.strip()
    if q in CACHE:
        return CACHE[q]

    if is_url(q):
        ident, req_file = parse_archive_url(q)
        if ident:
            data = get_ia_metadata(ident)
            audio_entries, fmt_label = filter_single_format(
                data.get("files") or [], requested_file=req_file
            )
            if not audio_entries:
                raise RuntimeError("No playable audio files inside archive item: " + ident)
            start_idx = 0
            if req_file:
                req_low = req_file.lower()
                for i, entry in enumerate(audio_entries):
                    name = (entry.get("name") or "").strip().lower()
                    if name == req_low or os.path.basename(name) == os.path.basename(req_low):
                        start_idx = i
                        break
            track_list = [
                build_track_payload(ident, data, entry, fmt_label) for entry in audio_entries
            ]
            primary = dict(track_list[start_idx])
            primary["format"] = fmt_label
            primary["tracks"] = track_list
            primary["start_index"] = start_idx
            CACHE[q] = primary
            return primary

        if is_direct_audio_url(q):
            fmt_label = get_audio_ext(urllib.parse.urlparse(q).path).lstrip(".")
            name = os.path.splitext(os.path.basename(urllib.parse.urlparse(q).path))[0] or q
            clean_name = urllib.parse.unquote(name).replace("_", " ").strip()
            encoded = urllib.parse.quote(q, safe="")
            item = {
                "title": clean_name,
                "display": clean_name,
                "format": fmt_label,
                "stream": "/stream?u=" + encoded,
                "stream_url": "/stream?u=" + encoded,
                "audio": "/stream?u=" + encoded,
                "audio_url": "/stream?u=" + encoded,
                "url": "/stream?u=" + encoded,
                "cover": "/cover?u=" + encoded,
                "cover_url": "/cover?u=" + encoded,
                "artwork": "/cover?u=" + encoded,
                "thumbnail": "/cover?u=" + encoded,
            }
            item["tracks"] = [dict(item)]
            item["start_index"] = 0
            CACHE[q] = item
            return item

        raise RuntimeError("Paste an archive.org link or song name")

    lucene = "mediatype:(audio OR etree) AND (" + q + ")"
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
    search_data = http_get_json("https://archive.org/advancedsearch.php?" + params, timeout=20)
    docs = (search_data.get("response") or {}).get("docs") or []
    for doc in docs:
        ident = doc.get("identifier")
        if not ident:
            continue
        try:
            data = get_ia_metadata(ident)
            audio_entries, fmt_label = filter_single_format(data.get("files") or [])
            if not audio_entries:
                continue
            q_low = q.lower()
            best_idx = max(
                range(len(audio_entries)),
                key=lambda i: difflib.SequenceMatcher(
                    None,
                    q_low,
                    os.path.splitext(os.path.basename(audio_entries[i].get("name") or ""))[0].lower(),
                ).ratio(),
            )
            track_list = [
                build_track_payload(ident, data, entry, fmt_label) for entry in audio_entries
            ]
            primary = dict(track_list[best_idx])
            primary["format"] = fmt_label
            primary["tracks"] = track_list
            primary["start_index"] = best_idx
            CACHE[q] = primary
            return primary
        except Exception as exc:
            print("ARCHIVE SEARCH SKIP:", ident, exc, flush=True)
    raise RuntimeError("No Internet Archive audio found for: " + q)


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
                self.send_json(200, resolve_bundle(q))
            except Exception as exc:
                print("RESOLVE ERROR:", exc, flush=True)
                self.send_json(500, {"error": str(exc)})
            return

        if path == "/cover":
            ident = (qs.get("id") or [""])[0].strip()
            audio_url = (qs.get("u") or [""])[0].strip()
            q = (qs.get("q") or [""])[0].strip()
            try:
                if not audio_url and q:
                    bundle = resolve_bundle(q)
                    cover_ref = bundle.get("cover") or ""
                    cqs = urllib.parse.parse_qs(urllib.parse.urlparse(cover_ref).query)
                    ident = (cqs.get("id") or [ident])[0]
                    audio_url = (cqs.get("u") or [""])[0]

                if audio_url:
                    embedded = extract_embedded_cover(audio_url)
                    if embedded:
                        mime, img_bytes = embedded
                        self.send_bytes(200, mime, img_bytes)
                        return

                cover_url = ""
                if ident:
                    data = get_ia_metadata(ident)
                    cover_url = extract_real_ia_cover(ident, data)
                    if not cover_url:
                        metadata = data.get("metadata") or {}
                        raw_creator = metadata.get("creator") or ""
                        if isinstance(raw_creator, list):
                            raw_creator = raw_creator[0] if raw_creator else ""
                        artist = primary_artist_name(raw_creator)
                        album = clean_lookup_text(metadata.get("title") or "")
                        track_hint = (
                            clean_lookup_text(
                                os.path.splitext(os.path.basename(urllib.parse.urlparse(audio_url).path))[0]
                            )
                            if audio_url
                            else ""
                        )
                        cover_url = lookup_strict_theaudiodb_cover(
                            artist=artist, track=track_hint, album=album
                        )
                    if not cover_url:
                        cover_url = "https://archive.org/services/img/" + urllib.parse.quote(ident, safe="")

                if not cover_url:
                    self.send_bytes(404, "text/plain; charset=utf-8", b"No cover")
                    return

                req = urllib.request.Request(cover_url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    ctype = resp.headers.get("Content-Type", "image/jpeg")
                    self.send_bytes(200, ctype, resp.read())
            except Exception as exc:
                print("COVER ERROR:", exc, flush=True)
                self.send_bytes(502, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
            return

        if path == "/stream":
            audio_url = (qs.get("u") or [""])[0].strip()
            q = (qs.get("q") or [""])[0].strip()
            try:
                if not audio_url and q:
                    bundle = resolve_bundle(q)
                    stream_ref = bundle.get("stream") or ""
                    sqs = urllib.parse.parse_qs(urllib.parse.urlparse(stream_ref).query)
                    audio_url = (sqs.get("u") or [""])[0]
                if not audio_url:
                    self.send_bytes(400, "text/plain; charset=utf-8", b"Missing stream url")
                    return
                headers = {"User-Agent": UA}
                req_range = self.headers.get("Range")
                if req_range:
                    headers["Range"] = req_range
                req = urllib.request.Request(audio_url, headers=headers)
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
    print("HoloWave listening on port", PORT, "mode: format-locked+shuffle+repeat+list", flush=True)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), HoloWaveHandler)
    server.serve_forever()
