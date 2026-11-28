# /// script
# requires-python = ">=3.9"
# dependencies = ["markdown>=3.5"]
# ///
"""Render a lyric-analyst Markdown report + JSON sidecar into a dark HTML artist profile.

Usage:
    uv run .claude/lyric-analyst/render_profile.py analyses/<slug>.md [--lookup]

Reads  analyses/<slug>.md and analyses/<slug>.json
Writes analyses/<slug>.html (self-contained: the artist photo is embedded as base64)

--lookup fills gaps in the JSON before rendering and writes the JSON back:
  * image  -> Wikipedia lead image (with Commons author/licence), else Spotify artist photo
  * songs[].youtube -> first YouTube search result (title saved as youtube_title for checking)
  * songs[].spotify -> left alone if set; otherwise a Spotify search URL (spotify_kind="search")
"""
import argparse
import base64
import html
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import markdown

sys.path.insert(0, str(Path(__file__).resolve().parent))
from render_index import thesis_of, first_sentences  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Macintosh) lyric-analyst-profile/1.0", "Accept-Language": "en"}


# ---------------------------------------------------------------- network helpers
def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(), r.headers.get_content_type()


def fetch_json(url):
    data, _ = fetch(url)
    return json.loads(data.decode("utf-8"))


def strip_tags(s):
    return re.sub(r"<[^>]+>", "", s or "").strip()


def wikipedia_image(title):
    t = urllib.parse.quote(title.replace(" ", "_"))
    d = fetch_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{t}")
    src = (d.get("originalimage") or d.get("thumbnail") or {}).get("source")
    if not src:
        return None
    src = src.split("?")[0]
    img = {"url": src, "source": "Wikimedia Commons",
           "source_url": d.get("content_urls", {}).get("desktop", {}).get("page")}
    fname = urllib.parse.unquote(src.rsplit("/", 1)[-1])
    try:
        q = urllib.parse.urlencode({"action": "query", "titles": f"File:{fname}", "prop": "imageinfo",
                                    "iiprop": "extmetadata|url", "format": "json"})
        meta = fetch_json(f"https://commons.wikimedia.org/w/api.php?{q}")
        page = next(iter(meta["query"]["pages"].values()))
        info = page["imageinfo"][0]
        ext = info.get("extmetadata", {})
        img["author"] = strip_tags(ext.get("Artist", {}).get("value"))
        img["license"] = strip_tags(ext.get("LicenseShortName", {}).get("value"))
        img["source_url"] = info.get("descriptionurl", img["source_url"])
    except Exception as e:  # credit is nice-to-have
        print(f"  (commons metadata unavailable: {e})", file=sys.stderr)
    return img


def spotify_artist_image(url):
    data, _ = fetch(url)
    m = re.search(r'og:image" content="([^"]+)', data.decode("utf-8", "ignore"))
    return {"url": m.group(1), "source": "Spotify", "source_url": url} if m else None


def youtube_first(query):
    url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": query})
    page = fetch(url)[0].decode("utf-8", "ignore")
    m = re.search(r'"videoRenderer":\{"videoId":"([\w-]{11})".*?"title":\{"runs":\[\{"text":"(.*?)"\}', page)
    if not m:
        m2 = re.search(r'"videoId":"([\w-]{11})"', page)
        return (f"https://www.youtube.com/watch?v={m2.group(1)}", None) if m2 else (None, None)
    title = json.loads(f'"{m.group(2)}"')
    return f"https://www.youtube.com/watch?v={m.group(1)}", title


def lookup(data):
    artist = data.get("artist", "")
    if not (data.get("image") or {}).get("url"):
        img = None
        wiki = data.get("links", {}).get("wikipedia")
        title = urllib.parse.unquote(wiki.rsplit("/", 1)[-1]) if wiki else artist
        try:
            img = wikipedia_image(title)
        except Exception as e:
            print(f"  wikipedia image failed: {e}", file=sys.stderr)
        if not img and data.get("links", {}).get("spotify_artist"):
            try:
                img = spotify_artist_image(data["links"]["spotify_artist"])
            except Exception as e:
                print(f"  spotify image failed: {e}", file=sys.stderr)
        if img:
            data["image"] = {**(data.get("image") or {}), **img}
            print(f"  image: {img['url']}")
    for s in data.get("songs", []):
        credit = s.get("project") or artist
        if not s.get("youtube"):
            try:
                url, title = youtube_first(f"{credit} {s['title']}")
                if url:
                    s["youtube"], s["youtube_title"] = url, title
                    print(f"  youtube: {s['title']} -> {title}")
            except Exception as e:
                print(f"  youtube failed for {s['title']}: {e}", file=sys.stderr)
        if not s.get("spotify"):
            s["spotify"] = "https://open.spotify.com/search/" + urllib.parse.quote(f"{s['title']} {credit}")
            s["spotify_kind"] = "search"
    return data


IMG_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}


def image_data_uri(url, cache_base=None, prefer_cache=False):
    """Fetch the photo, embed it as a data URI and, if cache_base is given (analyses/img/<slug>),
    save a copy there for the main index page. prefer_cache reuses that copy instead of downloading."""
    if prefer_cache and cache_base is not None:
        for c in sorted(cache_base.parent.glob(cache_base.name + ".*")):
            ctype = {v: k for k, v in IMG_EXT.items()}.get(c.suffix[1:], "image/jpeg")
            return f"data:{ctype};base64,{base64.b64encode(c.read_bytes()).decode()}"
    try:
        raw, ctype = fetch(url)
        if not ctype.startswith("image/"):
            ctype = "image/jpeg"
        if cache_base is not None:
            cache_base.parent.mkdir(parents=True, exist_ok=True)
            for old in cache_base.parent.glob(cache_base.name + ".*"):
                old.unlink()
            cache_base.with_name(f"{cache_base.name}.{IMG_EXT.get(ctype, 'jpg')}").write_bytes(raw)
        return f"data:{ctype};base64,{base64.b64encode(raw).decode()}"
    except Exception as e:
        print(f"  could not embed image, linking instead: {e}", file=sys.stderr)
        return url


# ---------------------------------------------------------------- markdown handling
def split_report(md_text):
    """Return (title, meta_lines, thesis_md, body_md)."""
    lines = md_text.splitlines()
    title = ""
    if lines and lines[0].startswith("# "):
        title = lines.pop(0)[2:].strip()
    meta = []
    while lines and (not lines[0].strip() or lines[0].startswith("**")):
        if lines[0].strip():
            meta.append(lines[0].strip())
        lines.pop(0)
    body = "\n".join(lines)
    thesis = ""
    m = re.search(r"^## Thesis\s*\n(.*?)(?=^## |\Z)", body, flags=re.S | re.M)
    if m:
        thesis = m.group(1).strip()
        body = body[:m.start()] + body[m.end():]
    return title, meta, thesis, body


def md_to_html(text):
    return markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists", "toc", "attr_list"],
                             extension_configs={"toc": {"toc_depth": "2-3"}})


def _label_parts(sec):
    sec = re.sub(r"<p><strong>Evidence</strong></p>\s*<ul>", '<p class="label">Evidence</p>\n<ul class="evidence">', sec)
    sec = re.sub(r"<p><strong>How to do it</strong></p>\s*<ol>", '<p class="label">How to do it</p>\n<ol class="how">', sec)
    sec = sec.replace("<p><strong>The move.</strong>", '<p class="lead"><strong>The move.</strong>')
    sec = sec.replace("<p><strong>Canon.</strong>", '<p class="canon"><strong>Canon.</strong>')
    sec = sec.replace("<p><strong>Try it.</strong>", '<p class="try"><strong>Try it.</strong>')
    return sec


def _cells(row_html, tag):
    return [c.strip() for c in re.findall(rf"<{tag}[^>]*>(.*?)</{tag}>", row_html, flags=re.S)]


def style_toolkit(h):
    """Toolkit section (h2 id containing 'toolkit'): the overview table and the move cards below it are
    merged into one accordion. Each table row is a clickable <details> summary; opening it shows that
    move's full card (mechanism, quotes, steps, canon, exercise). Falls back to one collapsible card per
    move if there is no overview table, or its rows don't match the moves 1:1."""
    m = re.search(r'<h2 id="[^"]*toolkit[^"]*">.*?</h2>', h)
    if not m:
        return h
    end = h.find("<h2", m.end())
    end = len(h) if end == -1 else end
    sec = h[m.end():end]
    first_h3 = sec.find("<h3")
    if first_h3 == -1:
        return h
    intro, moves_html = sec[:first_h3], sec[first_h3:]
    moves = []
    for part in re.split(r"(?=<h3)", moves_html):
        mm = re.match(r"<h3[^>]*>(.*?)</h3>(.*)", part, flags=re.S)
        if mm:
            title = re.sub(r"^\s*\d+\.\s*", "", mm.group(1)).strip()
            moves.append((title, _label_parts(mm.group(2))))

    header, rows = [], []
    t = re.search(r'(?:<div class="table-wrap">)?\s*<table>(.*?)</table>\s*(?:</div>)?', intro, flags=re.S)
    if t:
        header = _cells(t.group(1), "th")
        rows = [_cells(r, "td") for r in re.findall(r"<tr>(.*?)</tr>", t.group(1), flags=re.S)]
        rows = [r for r in rows if r]
    use_table = bool(t) and len(rows) == len(moves) and len(header) >= 2
    if use_table:
        intro = intro[:t.start()] + intro[t.end():]
        mi = next((i for i, c in enumerate(header) if strip_tags(c).lower() == "move"), 1)
        extra = [i for i in range(len(header)) if i not in (0, mi)]
    else:
        header, extra, mi = ["#", "Move"], [], 1
        rows = [[str(i + 1), esc(title)] for i, (title, _) in enumerate(moves)]

    cols = " ".join(["2.6rem", "minmax(0, 1.5fr)"] + ["minmax(0, 1.6fr)" if j == 0 else "4.6rem" for j, _ in enumerate(extra)] + ["6.5rem"])
    head_cells = "".join(f'<span class="c{j}">{h_}</span>' for j, h_ in enumerate([header[0], header[mi]] + [header[i] for i in extra]))
    items = []
    for n, ((title, body), row) in enumerate(zip(moves, rows), 1):
        cells = [row[0] if row else str(n), row[mi] if len(row) > mi else esc(title)] + [row[i] if i < len(row) else "" for i in extra]
        spans = "".join(f'<span class="c{j}">{c}</span>' for j, c in enumerate(cells))
        items.append(f"""
      <details class="tk-row" id="move-{n}">
        <summary title="Click to open this move: how it works, quotes, steps, canon and an exercise">{spans}<span class="tk-more"><span class="tk-more-t">Details</span><i aria-hidden="true"></i></span></summary>
        <div class="move">{body}</div>
      </details>""")
    acc = f"""
    <div class="tk" style="--tk-cols: {cols}">
      <div class="tk-bar"><p class="tk-hint">Click any move to open it: how it works, the quotes that show it, steps, a canon parallel and an exercise.</p>
        <button type="button" class="tk-all" aria-expanded="false">Expand all</button></div>
      <div class="tk-head" aria-hidden="true">{head_cells}<span></span></div>{''.join(items)}
    </div>"""
    return h[:m.end()] + f'<div class="toolkit">{intro}{acc}</div>' + h[end:]


def wrap_tables(h):
    return re.sub(r"(<table>.*?</table>)", r'<div class="table-wrap">\1</div>', h, flags=re.S)


# ---------------------------------------------------------------- rendering
ICON = {
    "spotify": '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 1.5a10.5 10.5 0 1 0 0 21 10.5 10.5 0 0 0 0-21Zm4.8 15.2a.65.65 0 0 1-.9.2c-2.5-1.5-5.6-1.9-9.3-1a.65.65 0 1 1-.3-1.3c4-.9 7.5-.5 10.3 1.2.3.2.4.6.2.9Zm1.3-2.9a.8.8 0 0 1-1.1.3c-2.8-1.7-7.2-2.2-10.5-1.2a.8.8 0 1 1-.5-1.6c3.8-1.1 8.6-.6 11.8 1.4.4.3.5.8.3 1.1Zm.1-3c-3.4-2-9-2.2-12.2-1.2a1 1 0 1 1-.6-1.9c3.7-1.1 9.9-.9 13.8 1.4a1 1 0 0 1-1 1.7Z"/></svg>',
    "youtube": '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M23 7.2a3 3 0 0 0-2.1-2.1C19 4.6 12 4.6 12 4.6s-7 0-8.9.5A3 3 0 0 0 1 7.2 31 31 0 0 0 .5 12a31 31 0 0 0 .5 4.8 3 3 0 0 0 2.1 2.1c1.9.5 8.9.5 8.9.5s7 0 8.9-.5a3 3 0 0 0 2.1-2.1c.4-1.6.5-4.8.5-4.8s0-3.2-.5-4.8ZM9.8 15V9l5.7 3-5.7 3Z"/></svg>',
    "genius": '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M3 3h18v18H3V3Zm9.6 3.2c-.2 1.8-.9 3-2.3 3.6 1.5.4 2.6 1.5 2.8 3.4.9-.5 1.6-1.3 1.9-2.4 1.1 2.7-.3 6-3.6 6.5A4.6 4.6 0 0 1 6.8 13c0-2.5 2-4.6 4.6-4.6.3 0 .5 0 .7.1.3-.8.5-1.5.5-2.3Z"/></svg>',
    "link": '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg>',
}
LINK_LABELS = {"spotify_artist": ("Spotify", "spotify"), "youtube_channel": ("YouTube", "youtube"),
               "genius": ("Genius", "genius"), "wikipedia": ("Wikipedia", "link"),
               "bandcamp": ("Bandcamp", "link"), "website": ("Website", "link")}


def esc(s):
    return html.escape(str(s or ""), quote=True)


def btn(url, label, icon, cls, title=None):
    if not url:
        return f'<span class="btn {cls} off" aria-disabled="true">{ICON[icon]}{esc(label)}</span>'
    t = f' title="{esc(title)}"' if title else ""
    return f'<a class="btn {cls}" href="{esc(url)}" target="_blank" rel="noopener"{t}>{ICON[icon]}{esc(label)}</a>'


def video_id(url):
    m = re.search(r"(?:watch\?v=|youtu\.be/|/embed/)([\w-]{11})", url or "")
    return m.group(1) if m else None


def play_all_url(ids):
    """No-login YouTube link that opens all videos as one temporary playlist."""
    return "https://www.youtube.com/watch_videos?video_ids=" + ",".join(ids) if ids else ""


def play_label(n):
    return "Play the song" if n == 1 else f"Play all {n} songs"


PLAY_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M8 5.5v13l11-6.5-11-6.5Z"/></svg>'


def render_player(songs):
    """Embedded YouTube player + queue that plays every analysed song in order."""
    queue = [(i, s, video_id(s.get("youtube"))) for i, s in enumerate(songs)]
    queue = [(i, s, v) for i, s, v in queue if v]
    if not queue:
        return "", {}
    ids = [v for _, _, v in queue]
    qmap = {i: q for q, (i, _, _) in enumerate(queue)}
    items = "".join(
        f'<li><button type="button" data-play="{q}"><span class="qn">{i + 1:02d}</span>'
        f'<span class="qt">{esc(s["title"])}<small>{esc(" · ".join(x for x in [s.get("project"), str(s.get("year") or "")] if x))}</small></span>'
        f'<span class="eq" aria-hidden="true"><i></i><i></i><i></i></span></button></li>'
        for q, (i, s, _) in enumerate(queue))
    missing = len(songs) - len(queue)
    note = f" · {missing} song{'s' if missing != 1 else ''} without a video {'are' if missing != 1 else 'is'} left out" if missing else ""
    html_ = f"""
    <div class="player" id="player" data-ids='{esc(json.dumps(ids))}'>
      <div class="screen">
        <div id="yt-frame"></div>
        <a class="play-big" href="{esc(play_all_url(ids))}" target="_blank" rel="noopener" data-play="0">
          <span class="pb-icon">{PLAY_SVG}</span>
          <span class="pb-text">{play_label(len(ids))}<small>in order, right here</small></span>
        </a>
      </div>
      <div class="queue-wrap">
        <p class="queue-head">Queue</p>
        <ol class="queue">{items}</ol>
      </div>
      <p class="player-foot"><a href="{esc(play_all_url(ids))}" target="_blank" rel="noopener">{ICON['youtube']}Open as a YouTube playlist</a><span>Plays the YouTube links below{note}.</span></p>
    </div>"""
    return html_, qmap


def render_songs(songs):
    if not songs:
        return ""
    player_html, qmap = render_player(songs)
    cards = []
    for i, s in enumerate(songs, 1):
        sp_kind = s.get("spotify_kind", "track")
        sp_label = {"track": "Spotify", "album": "Spotify (album)", "search": "Find on Spotify"}.get(sp_kind, "Spotify")
        yt_label = "YouTube" if s.get("youtube") and "watch?v=" in s["youtube"] else "Find on YouTube"
        yt = s.get("youtube") or "https://www.youtube.com/results?" + urllib.parse.urlencode(
            {"search_query": f"{s.get('project', '')} {s['title']}"})
        sub = " · ".join(x for x in [s.get("project"), str(s.get("year") or "")] if x)
        part = f'<p class="part">{esc(s["part"])}</p>' if s.get("part") else ""
        note = f'<p class="note">{esc(s["note"])}</p>' if s.get("note") else ""
        q = qmap.get(i - 1)
        play = (f'<button type="button" class="btn pl" data-play="{q}">{PLAY_SVG}Play here</button>'
                if q is not None else "")
        dq = f' data-q="{q}"' if q is not None else ""
        cards.append(f"""
      <li class="song"{dq}>
        <span class="num">{i:02d}</span>
        <div class="song-main">
          <h3>{esc(s['title'])}</h3>
          <p class="sub">{esc(sub)}</p>{part}{note}
          <div class="btns">
            {play}
            {btn(s.get('spotify'), sp_label, 'spotify', 'sp')}
            {btn(yt, yt_label, 'youtube', 'yt', s.get('youtube_title'))}
            {btn(s.get('genius'), 'Lyrics & annotations', 'genius', 'gn')}
          </div>
        </div>
      </li>""")
    return f"""
  <section class="listen" id="listen">
    <h2>Listen: the songs analysed</h2>{player_html}
    <ol class="songs">{''.join(cards)}
    </ol>
  </section>"""


KIND_LABEL = {"artist": "Artist profile", "album": "Album", "song": "Song"}
KIND_ORDER = {"artist": 0, "album": 1, "song": 2}


def kind_of(data):
    k = (data.get("kind") or "").lower()
    if k in KIND_LABEL:
        return k
    scope = (data.get("scope") or "").lower()
    return "album" if scope.startswith("album") else "song" if scope.startswith("song") else "artist"


def find_related(md_path, data):
    """Other reports in the same folder about the same artist (matched on the JSON 'artist' field)."""
    me = md_path.resolve()
    artist = (data.get("artist") or "").casefold()
    out = []
    for jp in sorted(md_path.parent.glob("*.json")):
        md = jp.with_suffix(".md")
        if md.resolve() == me or not md.exists():
            continue
        try:
            d = json.loads(jp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if (d.get("artist") or "").casefold() != artist or not artist:
            continue
        out.append({"slug": jp.stem, "data": d, "kind": kind_of(d), "md": md,
                    "thesis": first_sentences(thesis_of(d, md), 200)})
    out.sort(key=lambda r: (KIND_ORDER[r["kind"]], -int(r["data"].get("year") or 0), r["data"].get("date", "")))
    return out


def render_related(related, kind, artist):
    if not related:
        return ""
    cards = []
    for r in related:
        d = r["data"]
        title = d.get("subject") or (artist if r["kind"] == "artist" else d.get("scope", r["slug"]))
        year = f" · {d['year']}" if d.get("year") else ""
        cards.append(f"""
      <a class="rel {r['kind']}" href="{esc(r['slug'])}.html">
        <span class="rel-kind">{KIND_LABEL[r['kind']]}{esc(year)}</span>
        <span class="rel-title">{esc(title)}</span>
        <span class="rel-thesis">{esc(r['thesis'])}</span>
        <span class="rel-go">Read the analysis &rarr;</span>
      </a>""")
    head = (f"Deep dives: {artist}'s albums and songs" if kind == "artist"
            else f"More on {artist}")
    return f"""
  <section class="related" id="related">
    <h2>{esc(head)}</h2>
    <div class="rel-grid">{''.join(cards)}
    </div>
  </section>"""


def build_toc(body_html, has_songs, has_related=False):
    items = re.findall(r'<h2 id="([^"]+)">(.*?)</h2>', body_html)
    lis = []
    if has_related:
        lis.append('<li><a href="#related">Deep dives</a></li>' if has_related == "artist"
                   else '<li><a href="#related">More on this artist</a></li>')
    if has_songs:
        lis.append('<li><a href="#listen">Listen</a></li>')
    for anchor, label in items:
        lis.append(f'<li><a href="#{anchor}">{strip_tags(label)}</a></li>')
    return "\n".join(lis)


def render(data, md_text, img_cache=None, related=(), prefer_cache=False):
    title, meta, thesis_md, body_md = split_report(md_text)
    artist = data.get("artist") or title
    real = data.get("real_name")
    body_html = style_toolkit(wrap_tables(md_to_html(body_md)))
    thesis_html = md_to_html(data.get("thesis") or thesis_md)
    meta_html = "".join(f"<li>{markdown.markdown(m)[3:-4]}</li>" for m in meta)

    img = data.get("image") or {}
    if img.get("url"):
        src = image_data_uri(img["url"], img_cache, prefer_cache)
        credit_bits = [b for b in [img.get("author"), img.get("license"), img.get("source")] if b]
        credit = " · ".join(esc(b) for b in credit_bits)
        if img.get("source_url"):
            credit = f'<a href="{esc(img["source_url"])}" target="_blank" rel="noopener">{credit or "source"}</a>'
        is_cover = img.get("type") == "cover"
        alt = f"Cover art of {data.get('subject') or artist}" if is_cover else f"Portrait of {artist}"
        photo = f"""<figure class="portrait{' cover' if is_cover else ''}"><img src="{src}" alt="{esc(alt)}">
        <figcaption>{'Cover art' if is_cover else 'Photo'}: {credit}</figcaption></figure>"""
    else:
        initials = "".join(w[0] for w in artist.split()[:2]).upper()
        photo = f'<figure class="portrait empty"><span>{esc(initials)}</span></figure>'

    links = data.get("links", {})
    link_btns = " ".join(btn(links[k], LINK_LABELS[k][0], LINK_LABELS[k][1], "hero-btn " + LINK_LABELS[k][1])
                         for k in LINK_LABELS if links.get(k))
    ids = [v for v in (video_id(x.get("youtube")) for x in data.get("songs", [])) if v]
    if ids:
        link_btns = (f'<a class="btn play-all" href="{esc(play_all_url(ids))}" target="_blank" rel="noopener" '
                     f'data-play="0">{PLAY_SVG}{play_label(len(ids))}</a> ') + link_btns
    stats = "".join(f'<div class="stat"><b>{esc(s["value"])}</b><span>{esc(s["label"])}</span></div>'
                    for s in data.get("stats", []))
    tags = "".join(f"<span class=\"tag\">{esc(t)}</span>" for t in data.get("tags", []))
    songs_html = render_songs(data.get("songs", []))
    kind = kind_of(data)
    related_html = render_related(list(related), kind, artist)
    toc = build_toc(body_html, bool(data.get("songs")), kind if related else False)
    parent = next((r for r in related if r["kind"] == "artist"), None)
    parent_html = (f'<p class="parent">Part of the <a href="{esc(parent["slug"])}.html">{esc(artist)} artist profile</a>'
                   f'{f" · {len(related) - 1} more deep dive" + ("s" if len(related) != 2 else "") if len(related) > 1 else ""}</p>'
                   if parent and kind != "artist" else "")
    if kind == "artist" and related:
        n = len(related)
        link_btns += f' <a class="btn deep" href="#related">{n} deep dive{"s" if n != 1 else ""} &darr;</a>'
    heading = data.get("subject") if kind != "artist" and data.get("subject") else artist
    byline = f'<p class="real">by {esc(artist)}</p>' if heading != artist else (f'<p class="real">{esc(real)}</p>' if real else "")
    scope = data.get("scope", "Lyricist profile")
    generated = data.get("date", "")

    return TEMPLATE.format(
        page_title=esc(f"{heading} · {artist} · Lyric Analyst" if heading != artist else f"{artist} · Lyric Profile"),
        artist=esc(heading), real=byline, parent=parent_html, related=related_html,
        scope=esc(scope), tags=tags, thesis=thesis_html, photo=photo, link_btns=link_btns,
        stats=f'<div class="stats">{stats}</div>' if stats else "",
        meta=(f'<details class="meta" id="about"><summary><span class="about-title">About this analysis</span>'
              f'<span class="about-hint">Scope, songs and releases covered, sources, quoting policy</span></summary>'
              f'<ul>{meta_html}</ul></details>') if meta_html else "",
        songs=songs_html, body=body_html, player_css=PLAYER_CSS, player_js=PLAYER_JS + TOOLKIT_JS, toc=toc, generated=esc(generated))



PLAYER_CSS = """
/* player */
.btn.play-all { background: var(--accent); color: #000; border-color: var(--accent); font-weight: 600; }
.btn.play-all:hover { background: #f3cd82; color: #000; }
.btn.play-all svg { color: #000; }
.btn.pl { color: var(--accent); border-color: rgba(227,180,90,.35); cursor: pointer; }
.btn.pl svg { color: var(--accent); }
.btn.pl:hover { border-color: var(--accent); background: rgba(227,180,90,.08); }
.player { display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(240px, 1fr); gap: 0; margin: 0 0 20px;
  background: var(--surface); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; scroll-margin-top: 24px; }
.screen { position: relative; aspect-ratio: 16/9; background: #050506; border-right: 1px solid var(--line); }
.screen #yt-frame, .screen iframe { position: absolute; inset: 0; width: 100%; height: 100%; border: 0; }
.play-big { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; gap: 18px; text-decoration: none; color: var(--text);
  background: radial-gradient(closest-side, rgba(227,180,90,.14), transparent 75%); }
.player.on .play-big { display: none; }
.pb-icon { width: 76px; height: 76px; border-radius: 50%; background: var(--accent); color: #000; display: grid; place-items: center;
  box-shadow: 0 0 0 10px rgba(227,180,90,.12); transition: transform .15s, box-shadow .15s; }
.pb-icon svg { width: 34px; height: 34px; margin-left: 4px; }
.play-big:hover .pb-icon { transform: scale(1.06); box-shadow: 0 0 0 14px rgba(227,180,90,.16); }
.pb-text { font: 600 24px/1.2 var(--serif); }
.pb-text small { display: block; font: 12px var(--mono); color: var(--muted); letter-spacing: .04em; margin-top: 4px; }
.queue-wrap { display: flex; flex-direction: column; min-height: 0; contain: size; }  /* row height = video height */
.player .queue-head { margin: 0; padding: 12px 16px; font: 500 11px var(--mono); letter-spacing: .14em; text-transform: uppercase; color: var(--faint); border-bottom: 1px solid var(--line); }
.queue { list-style: none; margin: 0; padding: 4px 0; overflow-y: auto; flex: 1; max-width: none; }
.queue li { margin: 0; }
.queue button { all: unset; box-sizing: border-box; width: 100%; display: flex; gap: 12px; align-items: center; padding: 8px 16px; cursor: pointer; }
.queue button:hover { background: var(--surface-2); }
.queue button:focus-visible { outline: 1px solid var(--accent); outline-offset: -1px; }
.qn { font: 12px var(--mono); color: var(--faint); width: 20px; flex: none; }
.qt { flex: 1; min-width: 0; font-size: 14px; color: #d6d2cb; line-height: 1.3; }
.qt small { display: block; font: 11px var(--mono); color: var(--faint); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.queue button.now { background: rgba(227,180,90,.08); }
.queue button.now .qt { color: var(--accent); }
.queue button.now .qn { color: var(--accent); }
.eq { display: none; gap: 2px; align-items: flex-end; height: 14px; }
.queue button.now .eq { display: inline-flex; }
.eq i { width: 3px; background: var(--accent); animation: eq 1s ease-in-out infinite; }
.eq i:nth-child(2) { animation-delay: -.3s; } .eq i:nth-child(3) { animation-delay: -.6s; }
.player.paused .eq i { animation-play-state: paused; }
@keyframes eq { 0%,100% { height: 4px; } 50% { height: 14px; } }
.player-foot { grid-column: 1 / -1; margin: 0; padding: 10px 16px; border-top: 1px solid var(--line); display: flex; flex-wrap: wrap; gap: 6px 16px; align-items: center; font-size: 13px; color: var(--faint); max-width: none; }
.player-foot a { display: inline-flex; align-items: center; gap: 6px; text-decoration: none; font-weight: 500; }
.player-foot a svg { width: 16px; height: 16px; color: var(--yt); }
.song.now { border-color: var(--accent); }
@media (max-width: 900px) {
  .player { grid-template-columns: 1fr; }
  .screen { border-right: 0; border-bottom: 1px solid var(--line); }
  .queue-wrap { contain: none; }
  .queue { max-height: 260px; }
  .pb-icon { width: 60px; height: 60px; } .pb-icon svg { width: 26px; height: 26px; }
  .pb-text { font-size: 19px; }
}
@media (prefers-reduced-motion: reduce) { .eq i { animation: none; height: 10px; } }

/* "About this analysis" panel (collapsed by default) */
details.meta { padding: 0; overflow: hidden; }
details.meta > summary { list-style: none; cursor: pointer; display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 14px;
  padding: 14px 48px 14px 20px; position: relative; user-select: none; }
details.meta > summary::-webkit-details-marker { display: none; }
details.meta > summary::after { content: ""; position: absolute; right: 20px; top: 50%; width: 8px; height: 8px; margin-top: -6px;
  border-right: 1.5px solid var(--accent); border-bottom: 1.5px solid var(--accent); transform: rotate(45deg); transition: transform .2s; }
details.meta[open] > summary::after { transform: rotate(-135deg); margin-top: -2px; }
details.meta > summary:hover { background: var(--surface-2); }
details.meta > summary:focus-visible { outline: 1px solid var(--accent); outline-offset: -1px; }
.about-title { font: 600 15px var(--sans); color: var(--text); }
.about-hint { font: 12px var(--mono); color: var(--faint); }
details.meta[open] > summary { border-bottom: 1px solid var(--line); }
details.meta ul { list-style: none; margin: 0; padding: 14px 20px 16px; max-width: none; }
@media print { details.meta > ul { display: block; } }
details.meta + section > h2 { margin-top: 0; border-top: 0; padding-top: 0; }

/* related reports */
.parent { margin: 0 0 10px; font: 500 12px var(--mono); letter-spacing: .06em; color: var(--muted); }
.parent a { color: var(--accent); }
.btn.deep { border-color: rgba(227,180,90,.4); color: var(--accent); }
.btn.deep:hover { border-color: var(--accent); background: rgba(227,180,90,.08); color: var(--accent); }
.related { margin-bottom: 56px; }
.rel-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 280px), 1fr)); gap: 12px; }
.rel { display: flex; flex-direction: column; gap: 6px; padding: 18px 20px; text-decoration: none; color: var(--text);
  background: var(--surface); border: 1px solid var(--line); border-left: 3px solid var(--accent); border-radius: 8px; transition: border-color .15s, transform .15s; }
.rel:hover { border-color: var(--line-2); border-left-color: var(--accent); transform: translateY(-2px); color: var(--text); }
.rel.artist { border-left-color: #f3cd82; }
.rel.song { border-left-color: #9b8bd6; }
.rel-kind { font: 500 11px var(--mono); letter-spacing: .12em; text-transform: uppercase; color: var(--accent); }
.rel.song .rel-kind { color: #b3a6e6; }
.rel-title { font: 600 21px/1.2 var(--serif); }
.rel-thesis { font-size: 13.5px; line-height: 1.5; color: var(--muted); }
.rel-go { margin-top: auto; padding-top: 6px; font-size: 13px; font-weight: 500; color: var(--accent); }
.portrait.cover img { aspect-ratio: 1; filter: none; }

/* toolkit accordion: one row per move, opens to the full card */
.tk { border: 1px solid var(--line); border-radius: 10px; background: var(--surface); margin: 20px 0 28px; }
.tk-bar { display: flex; flex-wrap: wrap; gap: 10px 16px; align-items: center; justify-content: space-between; padding: 12px 16px; border-bottom: 1px solid var(--line); }
.toolkit .tk-hint { margin: 0; font-size: 13px; color: var(--muted); max-width: none; }
.tk-all { font: 500 12px var(--mono); letter-spacing: .04em; color: var(--accent); background: transparent; border: 1px solid rgba(227,180,90,.4);
  border-radius: 999px; padding: 5px 12px; cursor: pointer; }
.tk-all:hover { background: rgba(227,180,90,.08); border-color: var(--accent); }
.tk-head, .tk-row > summary { display: grid; grid-template-columns: var(--tk-cols); gap: 14px; align-items: center; padding: 11px 16px; }
.tk-head { position: sticky; top: 0; z-index: 2; background: var(--surface-2); border-bottom: 1px solid var(--line-2);
  font: 500 11px var(--mono); letter-spacing: .08em; text-transform: uppercase; color: var(--muted); }
.tk-row { border-bottom: 1px solid var(--line); }
.tk-row:last-child { border-bottom: 0; }
.tk-row > summary { list-style: none; cursor: pointer; position: relative; font-size: 14px; color: #d0ccc4; transition: background .12s; }
.tk-row > summary::-webkit-details-marker { display: none; }
.tk-row > summary::before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: transparent; transition: background .12s; }
.tk-row > summary:hover { background: #121218; }
.tk-row > summary:hover::before, .tk-row[open] > summary::before { background: var(--accent); }
.tk-row > summary:focus-visible { outline: 1px solid var(--accent); outline-offset: -1px; }
.tk-row > summary .c0 { font: 500 13px var(--mono); color: var(--accent); }
.tk-row > summary .c1 { font: 600 16.5px/1.3 var(--serif); color: var(--text); }
.tk-row > summary .c2 { font-size: 13px; color: var(--muted); line-height: 1.45; }
.tk-row > summary .c3 { font: 13px var(--mono); color: var(--muted); text-align: center; }
.tk-head .c3 { text-align: center; }
.tk-more { display: inline-flex; align-items: center; justify-content: flex-end; gap: 8px; font: 500 12px var(--sans); color: var(--faint); transition: color .12s; }
.tk-more i { width: 7px; height: 7px; border-right: 1.5px solid currentColor; border-bottom: 1.5px solid currentColor; transform: rotate(45deg); margin-top: -4px; transition: transform .2s; }
.tk-row > summary:hover .tk-more { color: var(--accent); }
.tk-row[open] > summary { background: #101014; }
.tk-row[open] .tk-more { color: var(--accent); }
.tk-row[open] .tk-more i { transform: rotate(-135deg); margin-top: 3px; }
.tk-row[open] .tk-more-t::after { content: " (close)"; }
.toolkit .tk .move { margin: 0; border: 0; border-top: 1px dashed var(--line-2); border-radius: 0; background: #08080a; padding: 22px 24px 24px 64px; }
@media (max-width: 900px) {
  .tk-head { display: none; }
  .tk-row > summary { grid-template-columns: 2rem 1fr auto; grid-template-areas: "n m more" "n w w"; row-gap: 4px; }
  .tk-row > summary .c0 { grid-area: n; align-self: start; padding-top: 2px; }
  .tk-row > summary .c1 { grid-area: m; }
  .tk-row > summary .c2 { grid-area: w; }
  .tk-row > summary .c3 { display: none; }
  .tk-row > summary .tk-more { grid-area: more; }
  .tk-more-t { display: none; }
  .toolkit .tk .move { padding: 18px 16px 20px; }
}
@media print { .tk-row > .move { display: block; } }

/* toolkit moves */
.toolkit .move { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 26px 28px 22px; margin: 18px 0; }
.toolkit .move h3 { margin: 0 0 14px; font-size: 24px; }
.toolkit .move p, .toolkit .move ul, .toolkit .move ol { max-width: none; }
.toolkit .lead { font-size: 16.5px; color: #e2ded7; }
.toolkit .label { font: 500 11px var(--mono); letter-spacing: .14em; text-transform: uppercase; color: var(--accent); margin: 22px 0 10px; }
.toolkit .evidence { list-style: none; padding: 0; margin: 0; display: grid; gap: 8px; }
.toolkit .evidence li { margin: 0; padding: 11px 16px; background: var(--surface-2); border-left: 2px solid var(--accent); border-radius: 0 6px 6px 0; font-size: 14.5px; line-height: 1.55; color: #c9c5bd; }
.toolkit .evidence li > em:first-child { display: block; font: italic 400 18px/1.4 var(--serif); color: #f3dca8; margin-bottom: 3px; }
.toolkit .evidence li strong { color: var(--text); font-weight: 600; }
.toolkit .how { padding-left: 1.4em; margin: 0; }
.toolkit .how li { margin: .35em 0; padding-left: .2em; }
.toolkit .how li::marker { color: var(--accent); font: 500 13px var(--mono); }
.toolkit .canon { margin: 20px 0 0; padding-top: 14px; border-top: 1px solid var(--line); font-size: 14.5px; color: var(--muted); }
.toolkit .canon strong { color: var(--text); }
.toolkit .try { margin: 14px 0 0; padding: 12px 16px; background: rgba(227,180,90,.08); border: 1px solid rgba(227,180,90,.22); border-radius: 8px; font-size: 14.5px; color: #e9dcc0; }
.toolkit .try strong { color: var(--accent); }
@media (max-width: 900px) {
  .toolkit .move { padding: 20px 18px 18px; }
  .toolkit .evidence li > em:first-child { font-size: 17px; }
}
"""

TOOLKIT_JS = """
(() => {
  document.querySelectorAll('.tk').forEach(tk => {
    const rows = [...tk.querySelectorAll('.tk-row')];
    const btn = tk.querySelector('.tk-all');
    const sync = () => { const all = rows.every(r => r.open); btn.textContent = all ? 'Collapse all' : 'Expand all'; btn.setAttribute('aria-expanded', all); };
    btn.addEventListener('click', () => { const open = !rows.every(r => r.open); rows.forEach(r => r.open = open); sync(); });
    rows.forEach(r => r.addEventListener('toggle', sync));
  });
  const openHash = () => { const el = location.hash && document.getElementById(location.hash.slice(1));
    if (el && el.classList.contains('tk-row')) { el.open = true; el.scrollIntoView({ block: 'start' }); } };
  addEventListener('hashchange', openHash); openHash();
})();
"""

PLAYER_JS = """
(() => {
  const box = document.getElementById('player');
  if (!box) return;
  const ids = JSON.parse(box.dataset.ids);
  const qBtns = [...box.querySelectorAll('.queue button')];
  const cards = [...document.querySelectorAll('.song[data-q]')];
  let player = null, ready = false, pending = 0;
  const mark = i => {
    qBtns.forEach((b, j) => b.classList.toggle('now', j === i));
    cards.forEach(c => c.classList.toggle('now', c.dataset.q === String(i)));
    const b = qBtns[i];
    if (b) { const q = b.closest('.queue'); const off = b.getBoundingClientRect().top - q.getBoundingClientRect().top + q.scrollTop; q.scrollTo({ top: off - q.clientHeight / 2 + b.clientHeight / 2, behavior: 'smooth' }); }
  };
  const make = () => {
    player = new YT.Player('yt-frame', {
      host: 'https://www.youtube-nocookie.com', width: '100%', height: '100%',
      playerVars: { rel: 0, playsinline: 1, autoplay: 1, modestbranding: 1 },
      events: {
        onReady: e => { ready = true; e.target.loadPlaylist(ids, pending); mark(pending); },
        onStateChange: e => {
          const k = e.target.getPlaylistIndex(); if (k >= 0) mark(k);
          box.classList.toggle('paused', e.data !== YT.PlayerState.PLAYING);
        },
        onError: e => setTimeout(() => e.target.nextVideo(), 800)   // unplayable/blocked video: skip it
      }
    });
  };
  const start = i => {
    pending = i;
    mark(i);
    if (ready) { player.playVideoAt(i); return; }
    if (player) return;
    box.classList.add('on');
    if (window.YT && window.YT.Player) return make();
    window.onYouTubeIframeAPIReady = make;
    const s = document.createElement('script');
    s.src = 'https://www.youtube.com/iframe_api';
    s.onerror = () => { window.open(box.querySelector('.play-big').href, '_blank'); box.classList.remove('on'); };
    document.head.appendChild(s);
  };
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-play]');
    if (!b) return;
    e.preventDefault();
    start(Number(b.dataset.play) || 0);
    const r = box.getBoundingClientRect();
    if (r.top < 0 || r.bottom > innerHeight) box.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
})();
"""

TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{page_title}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,400;9..144,600;9..144,800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
:root {{
  --bg: #000; --surface: #0b0b0d; --surface-2: #121216; --line: #1f1f25; --line-2: #2a2a32;
  --text: #e9e6e1; --muted: #9b978f; --faint: #6b6860;
  --accent: #e3b45a; --accent-soft: rgba(227,180,90,.12);
  --sp: #1ed760; --yt: #ff3d3d; --gn: #ffff64;
  --serif: "Fraunces", Georgia, "Times New Roman", serif;
  --sans: "Inter", system-ui, -apple-system, "Segoe UI", sans-serif;
  --mono: "JetBrains Mono", ui-monospace, Menlo, monospace;
  color-scheme: dark;
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{ margin: 0; background: var(--bg); color: var(--text); font: 16px/1.7 var(--sans); -webkit-font-smoothing: antialiased; }}
a {{ color: var(--accent); text-decoration-thickness: 1px; text-underline-offset: 3px; }}
a:hover {{ color: #f3cd82; }}
::selection {{ background: var(--accent); color: #000; }}

/* hero */
.home {{ position: absolute; top: 20px; left: max(24px, calc((100vw - 1180px) / 2 + 24px)); z-index: 1; font: 500 12px var(--mono); letter-spacing: .08em; text-transform: uppercase; color: var(--muted); text-decoration: none; }}
.home:hover {{ color: var(--accent); }}
.hero {{ position: relative; border-bottom: 1px solid var(--line); overflow: hidden; }}
.hero::before {{ content: ""; position: absolute; inset: -40% -10% auto auto; width: 70vw; height: 70vw;
  background: radial-gradient(closest-side, rgba(227,180,90,.10), transparent 70%); pointer-events: none; }}
.hero-inner {{ position: relative; max-width: 1180px; margin: 0 auto; padding: 64px 24px 48px;
  display: grid; grid-template-columns: 280px 1fr; gap: 48px; align-items: start; }}
.portrait {{ margin: 0; }}
.portrait img {{ width: 100%; aspect-ratio: 4/5; object-fit: cover; border-radius: 6px; display: block;
  filter: grayscale(.25) contrast(1.05); box-shadow: 0 0 0 1px var(--line-2), 0 30px 80px -20px rgba(227,180,90,.25); }}
.portrait.empty {{ aspect-ratio: 4/5; border-radius: 6px; background: var(--surface-2); display: grid; place-items: center;
  font: 800 72px var(--serif); color: var(--accent); border: 1px solid var(--line-2); }}
.portrait figcaption {{ margin-top: 10px; font: 11px/1.4 var(--mono); color: var(--faint); }}
.portrait figcaption a {{ color: var(--faint); }}
.eyebrow {{ font: 500 12px var(--mono); letter-spacing: .14em; text-transform: uppercase; color: var(--accent); margin: 4px 0 14px; }}
h1 {{ font: 800 clamp(44px, 7vw, 88px)/0.95 var(--serif); letter-spacing: -.02em; margin: 0; }}
.real {{ font: 400 20px var(--serif); font-style: italic; color: var(--muted); margin: 10px 0 0; }}
.tags {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 20px 0 0; }}
.tag {{ font: 12px var(--mono); color: var(--muted); border: 1px solid var(--line-2); border-radius: 999px; padding: 3px 10px; }}
.thesis {{ margin: 28px 0 0; padding-left: 20px; border-left: 2px solid var(--accent); max-width: 760px;
  font: 400 19px/1.6 var(--serif); color: #d9d5ce; }}
.thesis p {{ margin: 0 0 .8em; }}
.thesis strong {{ color: var(--text); font-weight: 600; }}
.hero-links {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 28px; }}
.stats {{ display: flex; flex-wrap: wrap; gap: 0; margin-top: 32px; border: 1px solid var(--line); border-radius: 6px; width: fit-content; max-width: 100%; }}
.stat {{ padding: 14px 22px; border-right: 1px solid var(--line); }}
.stat:last-child {{ border-right: 0; }}
.stat b {{ display: block; font: 600 26px var(--serif); color: var(--text); }}
.stat span {{ font: 11px var(--mono); letter-spacing: .06em; text-transform: uppercase; color: var(--faint); }}

/* buttons */
.btn {{ display: inline-flex; align-items: center; gap: 7px; font: 500 13px var(--sans); text-decoration: none;
  color: var(--text); background: var(--surface-2); border: 1px solid var(--line-2); border-radius: 999px; padding: 6px 13px 6px 10px;
  transition: border-color .15s, background .15s, color .15s; white-space: nowrap; }}
.btn svg {{ width: 16px; height: 16px; flex: none; }}
.btn:hover {{ color: #fff; background: #18181e; }}
.btn.sp svg, .btn.spotify svg {{ color: var(--sp); }} .btn.sp:hover, .btn.spotify:hover {{ border-color: var(--sp); }}
.btn.yt svg, .btn.youtube svg {{ color: var(--yt); }} .btn.yt:hover, .btn.youtube:hover {{ border-color: var(--yt); }}
.btn.gn svg, .btn.genius svg {{ color: var(--gn); }} .btn.gn:hover, .btn.genius:hover {{ border-color: var(--gn); }}
.btn.link svg {{ color: var(--accent); }} .btn.link:hover {{ border-color: var(--accent); }}
.btn.off {{ opacity: .35; pointer-events: none; }}

/* layout */
.layout {{ max-width: 1180px; margin: 0 auto; padding: 40px 24px 96px; display: grid; grid-template-columns: 220px minmax(0, 1fr); gap: 56px; }}
nav.toc {{ position: sticky; top: 24px; align-self: start; max-height: calc(100vh - 48px); overflow: auto; }}
nav.toc p {{ font: 500 11px var(--mono); letter-spacing: .14em; text-transform: uppercase; color: var(--faint); margin: 0 0 10px; }}
nav.toc ol {{ list-style: none; margin: 0; padding: 0; border-left: 1px solid var(--line); }}
nav.toc a {{ display: block; padding: 5px 0 5px 14px; margin-left: -1px; border-left: 1px solid transparent;
  color: var(--muted); text-decoration: none; font-size: 13.5px; line-height: 1.4; }}
nav.toc a:hover, nav.toc a.active {{ color: var(--text); border-left-color: var(--accent); }}
main {{ min-width: 0; }}
.meta {{ list-style: none; margin: 0 0 40px; padding: 16px 20px; background: var(--surface); border: 1px solid var(--line); border-radius: 6px; font-size: 14px; color: var(--muted); }}
.meta li + li {{ margin-top: 4px; }}
.meta strong {{ color: var(--text); }}

/* report typography */
main h2 {{ font: 600 clamp(28px, 3.4vw, 38px)/1.15 var(--serif); letter-spacing: -.01em; margin: 72px 0 20px; padding-top: 24px; border-top: 1px solid var(--line); scroll-margin-top: 16px; }}
main section:first-child h2, main .listen h2 {{ margin-top: 0; border-top: 0; padding-top: 0; }}
main h3 {{ font: 600 21px/1.3 var(--serif); margin: 40px 0 12px; color: #f1ede6; scroll-margin-top: 16px; }}
main h4 {{ font: 600 13px var(--mono); letter-spacing: .08em; text-transform: uppercase; color: var(--accent); margin: 28px 0 8px; }}
main p, main li {{ color: #d6d2cb; }}
main p {{ margin: 0 0 1.05em; max-width: 72ch; }}
main ul, main ol {{ padding-left: 1.3em; max-width: 72ch; }}
main li {{ margin: .3em 0; }}
main strong {{ color: var(--text); font-weight: 600; }}
main em {{ color: #efe3c8; }}
main blockquote {{ margin: 20px 0; padding: 4px 20px; border-left: 2px solid var(--accent); color: var(--muted); font-family: var(--serif); font-style: italic; }}
main code {{ font: 13px var(--mono); background: var(--surface-2); border: 1px solid var(--line); border-radius: 4px; padding: 1px 5px; }}
main hr {{ border: 0; border-top: 1px solid var(--line); margin: 40px 0; }}
/* Tables: header row is always sticky. Desktop: wrapper has no overflow, so the header sticks to the
   viewport while the page scrolls. Mobile: wrapper becomes its own scroll box (needed for wide tables),
   and the header sticks to the top of that box. */
.table-wrap {{ margin: 20px 0 28px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); }}
table {{ border-collapse: separate; border-spacing: 0; width: 100%; font-size: 14px; line-height: 1.5; }}
thead th {{ position: sticky; top: 0; z-index: 2; }}
th {{ text-align: left; font: 500 11px var(--mono); letter-spacing: .08em; text-transform: uppercase; color: var(--muted);
  background: var(--surface-2); padding: 11px 14px; border-bottom: 1px solid var(--line-2); white-space: nowrap;
  box-shadow: 0 6px 12px -8px rgba(0,0,0,.9); }}
th:first-child {{ border-top-left-radius: 5px; }} th:last-child {{ border-top-right-radius: 5px; }}
td {{ padding: 11px 14px; border-bottom: 1px solid var(--line); vertical-align: top; color: #d0ccc4; min-width: 110px; overflow-wrap: anywhere; }}
tr:last-child td {{ border-bottom: 0; }}
tbody tr:hover td {{ background: #0f0f13; }}

/* songs */
.listen {{ margin-bottom: 24px; }}
.songs {{ list-style: none; padding: 0; margin: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 12px; max-width: none; }}
.song {{ display: flex; gap: 16px; background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 18px; margin: 0; transition: border-color .15s; }}
.song:hover {{ border-color: var(--line-2); }}
.song .num {{ font: 500 13px var(--mono); color: var(--accent); padding-top: 4px; }}
.song-main {{ min-width: 0; flex: 1; }}
.song h3 {{ margin: 0; font: 600 19px/1.25 var(--serif); }}
.song .sub {{ margin: 3px 0 0; font: 12px var(--mono); color: var(--muted); }}
.song .part, .song .note {{ margin: 8px 0 0; font-size: 13px; color: var(--faint); line-height: 1.45; }}
.song .btns {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 14px; }}
.song .btn {{ font-size: 12px; padding: 4px 10px 4px 8px; }}
.song .btn svg {{ width: 14px; height: 14px; }}

{player_css}
footer {{ border-top: 1px solid var(--line); color: var(--faint); font: 12px var(--mono); text-align: center; padding: 28px 16px 40px; }}

@media (max-width: 900px) {{
  .hero-inner {{ grid-template-columns: 1fr; gap: 28px; padding: 40px 16px 36px; }}
  .portrait {{ max-width: 240px; }}
  .home {{ left: 16px; top: 14px; }}
  .layout {{ grid-template-columns: 1fr; gap: 0; padding: 28px 16px 72px; }}
  nav.toc {{ position: static; max-height: none; margin-bottom: 32px; }}
  nav.toc ol {{ display: flex; flex-wrap: wrap; gap: 6px; border: 0; }}
  nav.toc a {{ border: 1px solid var(--line-2); border-radius: 999px; padding: 3px 10px; margin: 0; font-size: 12px; }}
  .songs {{ grid-template-columns: 1fr; }}
  .table-wrap {{ overflow: auto; max-height: 70vh; overscroll-behavior-x: contain; }}
  th:first-child, th:last-child {{ border-radius: 0; }}
  td {{ overflow-wrap: normal; min-width: 140px; }}
  .stats {{ display: grid; grid-template-columns: 1fr 1fr; width: 100%; }}
  .stat {{ padding: 10px 14px; border-bottom: 1px solid var(--line); }}
  .stat:nth-child(2n) {{ border-right: 0; }}
  .stat:nth-last-child(-n+2):nth-child(odd), .stat:last-child {{ border-bottom: 0; }}
}}
@media print {{
  nav.toc {{ display: none; }} .layout {{ grid-template-columns: 1fr; }}
}}
</style>
</head>
<body>
<header class="hero">
  <a class="home" href="../index.html">&larr; All artists</a>
  <div class="hero-inner">
    {photo}
    <div>
      {parent}<p class="eyebrow">{scope}</p>
      <h1>{artist}</h1>
      {real}
      <div class="tags">{tags}</div>
      <div class="thesis">{thesis}</div>
      <div class="hero-links">{link_btns}</div>
      {stats}
    </div>
  </div>
</header>
<div class="layout">
  <nav class="toc" aria-label="Contents"><p>Contents</p><ol>
{toc}
  </ol></nav>
  <main>
    {meta}
    {related}
    {songs}
    <article class="report">
{body}
    </article>
  </main>
</div>
<footer>Lyric-analyst profile · {generated} · lyrics quoted in fragments only; full texts on Genius</footer>
<script>
(() => {{
  const links = [...document.querySelectorAll('nav.toc a')];
  const map = new Map(links.map(a => [a.getAttribute('href').slice(1), a]));
  const obs = new IntersectionObserver(es => es.forEach(e => {{
    if (e.isIntersecting) {{ links.forEach(l => l.classList.remove('active')); map.get(e.target.id)?.classList.add('active'); }}
  }}), {{ rootMargin: '0px 0px -75% 0px' }});
  map.forEach((_, id) => {{ const el = document.getElementById(id); if (el) obs.observe(el); }});
}})();
</script>
<script>{player_js}</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", help="path to analyses/<slug>.md")
    ap.add_argument("--data", help="JSON sidecar (default: same name, .json)")
    ap.add_argument("--out", help="output HTML (default: same name, .html)")
    ap.add_argument("--lookup", action="store_true", help="fill missing image / YouTube / Spotify links, save JSON")
    ap.add_argument("--no-index", action="store_true", help="don't rebuild the main index.html afterwards")
    ap.add_argument("--no-siblings", action="store_true", help="don't re-render the artist's other reports")
    a = ap.parse_args()

    md_path = Path(a.report)
    json_path = Path(a.data) if a.data else md_path.with_suffix(".json")
    out_path = Path(a.out) if a.out else md_path.with_suffix(".html")
    md_text = md_path.read_text(encoding="utf-8")
    data = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}

    if a.lookup:
        print("lookup:")
        data = lookup(data)
        json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"  saved {json_path}")

    img_cache = md_path.parent / "img" / md_path.stem
    related = find_related(md_path, data)
    out_path.write_text(render(data, md_text, img_cache, related), encoding="utf-8")
    print(f"wrote {out_path}")

    # Re-render the artist's other reports so their "Deep dives" / "More on" links include this one.
    if not a.no_siblings:
        for r in related:
            sib_md = r["md"]
            sib_related = find_related(sib_md, r["data"])
            sib_out = sib_md.with_suffix(".html")
            sib_out.write_text(render(r["data"], sib_md.read_text(encoding="utf-8"),
                                      sib_md.parent / "img" / sib_md.stem, sib_related, prefer_cache=True),
                               encoding="utf-8")
            print(f"wrote {sib_out} (linked)")

    if not a.no_index:  # keep the repo's main page (index.html) in sync with every analysis
        from render_index import build_index
        build_index(md_path.resolve().parent.parent)


if __name__ == "__main__":
    main()
