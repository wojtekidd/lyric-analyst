# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""Build the repo's main page (index.html) listing every analysed artist.

Usage:
    python3 .claude/lyric-analyst/render_index.py [--root .]

Scans analyses/*.json (the sidecars written for each report) and writes <root>/index.html.
Artist photos are cached in analyses/img/<slug>.<ext> (render_profile.py writes them; this
script downloads any that are missing). render_profile.py calls build_index() after every
render, so the page stays current automatically.
"""
import argparse
import html
import json
import re
import urllib.request
from pathlib import Path

UA = {"User-Agent": "Mozilla/5.0 (Macintosh) lyric-analyst-profile/1.0"}
EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}


def esc(s):
    return html.escape(str(s or ""), quote=True)


def cache_image(url, img_dir, slug):
    """Return path of the cached photo for slug, downloading it if needed (None on failure)."""
    found = sorted(img_dir.glob(f"{slug}.*"))
    if found:
        return found[0]
    if not url:
        return None
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=20) as r:
            raw, ctype = r.read(), r.headers.get_content_type()
        img_dir.mkdir(parents=True, exist_ok=True)
        p = img_dir / f"{slug}.{EXT.get(ctype, 'jpg')}"
        p.write_bytes(raw)
        return p
    except Exception as e:
        print(f"  index: no photo for {slug}: {e}")
        return None


def plain(md):
    md = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", md)
    return re.sub(r"[*_`]+", "", md).strip()


def thesis_of(data, md_path):
    if data.get("thesis"):
        return plain(data["thesis"])
    if md_path.exists():
        m = re.search(r"^## Thesis\s*\n+(.+?)(?:\n\n|\Z)", md_path.read_text(encoding="utf-8"), flags=re.S | re.M)
        if m:
            return plain(m.group(1))
    return ""


def first_sentences(text, limit=260):
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[:end + 1] if end > 80 else cut.rsplit(" ", 1)[0] + "…"


def collect(root):
    adir = root / "analyses"
    entries = []
    for jp in sorted(adir.glob("*.json")):
        try:
            data = json.loads(jp.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  index: skipping {jp.name}: {e}")
            continue
        slug = jp.stem
        md, page = adir / f"{slug}.md", adir / f"{slug}.html"
        if not (md.exists() or page.exists()):
            continue
        photo = cache_image((data.get("image") or {}).get("url"), adir / "img", slug)
        entries.append({
            "slug": slug, "data": data, "artist": data.get("artist") or slug,
            "md": md if md.exists() else None, "page": page if page.exists() else None,
            "photo": photo, "thesis": thesis_of(data, md), "date": data.get("date", ""),
        })
    # group analyses by artist; newest analysis first within and across artists
    groups = {}
    order = {"artist": 0, "album": 1, "song": 2}
    for e in sorted(entries, key=lambda e: e["date"], reverse=True):
        groups.setdefault(e["artist"].casefold(), []).append(e)
    for g in groups.values():  # within a card: artist profile, then albums, then songs (newest first in each)
        g.sort(key=lambda e: order[kind_of(e["data"])])
    return sorted(groups.values(), key=lambda g: max(e["date"] for e in g), reverse=True), len(entries)


def rel(p, root):
    return p.relative_to(root).as_posix() if p else ""


KIND_LABEL = {"artist": "Artist profile", "album": "Album", "song": "Song"}


def kind_of(d):
    k = (d.get("kind") or "").lower()
    if k in KIND_LABEL:
        return k
    sc = (d.get("scope") or "").lower()
    return "album" if sc.startswith("album") else "song" if sc.startswith("song") else "artist"


def card(group, root):
    # lead = the artist profile if there is one (its photo, thesis and link front the card), else the newest report
    lead = next((e for e in group if kind_of(e["data"]) == "artist"), group[0])
    d = lead["data"]
    photo_entry = lead if lead["photo"] else next((e for e in group if e["photo"]), None)
    initials = "".join(w[0] for w in lead["artist"].split()[:2]).upper()
    if photo_entry:
        img = (f'<img src="{esc(rel(photo_entry["photo"], root))}" alt="{esc(lead["artist"])}">')
    else:
        img = f'<span class="initials">{esc(initials)}</span>'
    href = rel(lead["page"] or lead["md"], root)
    tags = "".join(f'<span class="tag">{esc(t)}</span>' for t in d.get("tags", [])[:4])
    n_songs = len({s.get("title", "").casefold() for e in group for s in e["data"].get("songs", [])})
    analyses = []
    for e in group:
        links = []
        if e["page"]:
            links.append(f'<a href="{esc(rel(e["page"], root))}">Profile</a>')
        if e["md"]:
            links.append(f'<a class="dim" href="{esc(rel(e["md"], root))}">Markdown</a>')
        k = kind_of(e["data"])
        label = e["data"].get("scope", "Analysis")
        if k != "artist" and e["data"].get("subject"):
            label = f'{KIND_LABEL[k]} · {e["data"]["subject"]}' + (f' ({e["data"]["year"]})' if e["data"].get("year") else "")
        analyses.append(f'<li class="k-{k}"><span>{esc(label)}</span>'
                        f'<span class="when">{esc(e["date"])}</span>{" ".join(links)}</li>')
    search = " ".join([lead["artist"], d.get("real_name", ""), " ".join(d.get("tags", [])),
                       " ".join(s.get("project", "") + " " + s.get("title", "") for e in group for s in e["data"].get("songs", []))])
    return f"""
    <article class="artist" data-search="{esc(search.casefold())}">
      <a class="photo" href="{esc(href)}" aria-label="Open {esc(lead['artist'])} profile">{img}</a>
      <div class="body">
        <h3><a href="{esc(href)}">{esc(lead['artist'])}</a></h3>
        {f'<p class="real">{esc(d["real_name"])}</p>' if d.get("real_name") else ''}
        <p class="thesis">{esc(first_sentences(lead['thesis']))}</p>
        <div class="tags">{tags}</div>
        <p class="count">{n_songs} song{'s' if n_songs != 1 else ''} analysed · {len(group)} report{'s' if len(group) != 1 else ''}</p>
        <ul class="analyses">{''.join(analyses)}</ul>
      </div>
    </article>"""


def build_index(root="."):
    root = Path(root).resolve()
    groups, n_reports = collect(root)
    n_songs = len({(e["artist"].casefold(), s.get("title", "").casefold()) for g in groups for e in g for s in e["data"].get("songs", [])})
    cards = "".join(card(g, root) for g in groups) or \
        '<p class="empty">No analyses yet. Ask the lyric-analyst agent to profile an artist or a song.</p>'
    updated = max((e["date"] for g in groups for e in g if e["date"]), default="")
    out = root / "index.html"
    out.write_text(PAGE.format(cards=cards, n_artists=len(groups), n_reports=n_reports,
                               n_songs=n_songs, updated=esc(updated)), encoding="utf-8")
    print(f"wrote {out} ({len(groups)} artists, {n_reports} reports)")
    return out


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lyric Analyst</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,400;9..144,600;9..144,800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
:root {{
  --bg: #000; --surface: #0b0b0d; --surface-2: #121216; --line: #1f1f25; --line-2: #2a2a32;
  --text: #e9e6e1; --muted: #9b978f; --faint: #6b6860; --accent: #e3b45a;
  --serif: "Fraunces", Georgia, serif; --sans: "Inter", system-ui, -apple-system, sans-serif;
  --mono: "JetBrains Mono", ui-monospace, Menlo, monospace; color-scheme: dark;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--bg); color: var(--text); font: 16px/1.65 var(--sans); -webkit-font-smoothing: antialiased; }}
a {{ color: var(--accent); text-underline-offset: 3px; }}
.wrap {{ max-width: 1180px; margin: 0 auto; padding: 0 24px; }}

header {{ position: relative; border-bottom: 1px solid var(--line); overflow: hidden; }}
header::before {{ content: ""; position: absolute; inset: -50% -15% auto auto; width: 75vw; height: 75vw;
  background: radial-gradient(closest-side, rgba(227,180,90,.10), transparent 70%); pointer-events: none; }}
.hero {{ position: relative; padding-top: 88px; padding-bottom: 56px; }}
.eyebrow {{ font: 500 12px var(--mono); letter-spacing: .14em; text-transform: uppercase; color: var(--accent); margin: 0 0 16px; }}
h1 {{ font: 800 clamp(48px, 8vw, 104px)/.92 var(--serif); letter-spacing: -.025em; margin: 0; }}
.lede {{ font: 400 clamp(19px, 2.2vw, 23px)/1.55 var(--serif); color: #d9d5ce; max-width: 760px; margin: 28px 0 0; }}
.lede em {{ color: var(--text); }}
.stats {{ display: flex; flex-wrap: wrap; margin-top: 36px; border: 1px solid var(--line); border-radius: 6px; width: fit-content; max-width: 100%; }}
.stat {{ padding: 14px 24px; border-right: 1px solid var(--line); }}
.stat:last-child {{ border-right: 0; }}
.stat b {{ display: block; font: 600 28px var(--serif); }}
.stat span {{ font: 11px var(--mono); letter-spacing: .06em; text-transform: uppercase; color: var(--faint); }}

section {{ padding: 64px 0 0; }}
h2 {{ font: 600 clamp(28px, 3.4vw, 38px)/1.15 var(--serif); margin: 0 0 8px; }}
.sub {{ color: var(--muted); margin: 0 0 28px; max-width: 70ch; }}

.steps {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; counter-reset: s; list-style: none; padding: 0; margin: 0; }}
.steps li {{ background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 20px; counter-increment: s; }}
.steps li::before {{ content: "0" counter(s); font: 500 13px var(--mono); color: var(--accent); }}
.steps h3 {{ font: 600 18px/1.3 var(--serif); margin: 8px 0 6px; }}
.steps p {{ margin: 0; font-size: 14px; color: var(--muted); }}

.toolbar {{ display: flex; flex-wrap: wrap; gap: 16px; align-items: end; justify-content: space-between; margin-bottom: 24px; }}
.toolbar .sub {{ margin: 0; }}
input[type=search] {{ background: var(--surface); border: 1px solid var(--line-2); border-radius: 999px; color: var(--text);
  font: 14px var(--sans); padding: 9px 16px; width: 280px; max-width: 100%; outline: none; }}
input[type=search]:focus {{ border-color: var(--accent); }}

.artists {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 460px), 1fr)); gap: 16px; }}
.artist {{ display: grid; grid-template-columns: 150px 1fr; align-items: start; gap: 20px; background: var(--surface); border: 1px solid var(--line);
  border-radius: 10px; padding: 18px; transition: border-color .15s, transform .15s; }}
.artist:hover {{ border-color: var(--line-2); transform: translateY(-2px); }}
.artist[hidden] {{ display: none; }}
.photo {{ display: block; text-decoration: none; aspect-ratio: 4/5; border-radius: 6px; overflow: hidden; background: var(--surface-2);
  box-shadow: 0 0 0 1px var(--line-2), 0 20px 50px -20px rgba(227,180,90,.25); }}
.photo img {{ width: 100%; height: 100%; object-fit: cover; display: block; filter: grayscale(.25) contrast(1.05); transition: filter .2s; }}
.artist:hover .photo img {{ filter: none; }}
.initials {{ display: grid; place-items: center; height: 100%; font: 800 44px var(--serif); color: var(--accent); }}
.body {{ min-width: 0; }}
.artist h3 {{ font: 700 26px/1.1 var(--serif); margin: 2px 0 0; }}
.artist h3 a {{ color: var(--text); text-decoration: none; }}
.artist h3 a:hover {{ color: var(--accent); }}
.real {{ font: italic 15px var(--serif); color: var(--muted); margin: 4px 0 0; }}
.thesis {{ font-size: 14px; line-height: 1.55; color: #cfcac2; margin: 12px 0 0; }}
.tags {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }}
.tag {{ font: 11px var(--mono); color: var(--muted); border: 1px solid var(--line-2); border-radius: 999px; padding: 2px 9px; }}
.count {{ font: 11px var(--mono); letter-spacing: .05em; text-transform: uppercase; color: var(--faint); margin: 14px 0 6px; }}
.analyses {{ list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--line); }}
.analyses li {{ display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: baseline; padding: 8px 0; border-bottom: 1px solid var(--line); font-size: 13px; }}
.analyses li span:first-child {{ color: #d6d2cb; flex: 1 1 100%; }}
.analyses li.k-album span:first-child, .analyses li.k-song span:first-child {{ padding-left: 14px; position: relative; }}
.analyses li.k-album span:first-child::before, .analyses li.k-song span:first-child::before {{ content: "↳"; position: absolute; left: 0; color: var(--faint); }}
.analyses .when {{ font: 11px var(--mono); color: var(--faint); }}
.analyses a {{ font-weight: 500; text-decoration: none; }}
.analyses a:hover {{ text-decoration: underline; }}
.analyses a.dim {{ color: var(--muted); }}
.empty, .nomatch {{ color: var(--muted); font-style: italic; }}

footer {{ margin-top: 96px; border-top: 1px solid var(--line); color: var(--faint); font: 12px/1.6 var(--mono); text-align: center; padding: 28px 16px 40px; }}

@media (max-width: 900px) {{
  .steps {{ grid-template-columns: 1fr 1fr; }}
}}
@media (max-width: 560px) {{
  .wrap {{ padding: 0 16px; }}
  .hero {{ padding-top: 56px; padding-bottom: 40px; }}
  .steps {{ grid-template-columns: 1fr; }}
  .artists {{ grid-template-columns: 1fr; }}
  .artist {{ grid-template-columns: 96px 1fr; gap: 14px; padding: 14px; }}
  .stats {{ display: grid; grid-template-columns: 1fr 1fr; width: 100%; }}
  .stat {{ padding: 10px 14px; border-bottom: 1px solid var(--line); }}
  .stat:nth-child(2n) {{ border-right: 0; }}
  .stat:last-child {{ border-bottom: 0; }}
  input[type=search] {{ width: 100%; }}
}}
</style>
</head>
<body>
<header><div class="wrap hero">
  <p class="eyebrow">Close reading · poetics · intertext</p>
  <h1>Lyric Analyst</h1>
  <p class="lede">Song lyrics read with the seriousness of canonical poetry. Each analysis reverse-engineers
  <em>how</em> a lyricist writes (sound patterns, imagery, wordplay, rhetoric, persona and allusion) and ties
  every device to a precise parallel in the literary tradition, from Donne and Dickinson to the dozens and the
  Child ballads. The payoff is a toolkit: craft moves you can use in your own writing.</p>
  <div class="stats">
    <div class="stat"><b>{n_artists}</b><span>Artists</span></div>
    <div class="stat"><b>{n_reports}</b><span>Reports</span></div>
    <div class="stat"><b>{n_songs}</b><span>Songs read</span></div>
  </div>
</div></header>

<main class="wrap">
  <section>
    <h2>How each analysis is made</h2>
    <p class="sub">A Claude Code agent (<code>lyric-analyst</code>) runs the same method for a single song, an album or a whole career.</p>
    <ol class="steps">
      <li><h3>Gather the text</h3><p>Full lyrics, credits, samples and line-by-line annotations from Genius, weighted by trust: artist-verified, editor-accepted, then community.</p></li>
      <li><h3>Read for sense and sound</h3><p>Rhyme maps, prosody, imagery, wordplay, rhetoric, voice, form, and every allusion classified and graded by confidence.</p></li>
      <li><h3>Link to the canon</h3><p>Each significant device is paired with a verified example from classical poetry, scripture, drama or prose, plus a note on lineage.</p></li>
      <li><h3>Publish two ways</h3><p>A full Markdown report and an HTML profile with the artist's photo and Spotify, YouTube and Genius links for every song.</p></li>
    </ol>
  </section>

  <section>
    <div class="toolbar">
      <div><h2>Artists analysed</h2><p class="sub">Newest first. Open a profile for the full analysis and listening links.</p></div>
      <input type="search" id="q" placeholder="Filter by artist, group, song, theme…" aria-label="Filter artists">
    </div>
    <div class="artists" id="artists">{cards}
    </div>
    <p class="nomatch" id="nomatch" hidden>No artist matches that filter.</p>
  </section>
</main>

<footer>Updated {updated} · lyrics quoted in fragments only; full texts and annotations on Genius<br>
Generated by .claude/lyric-analyst/render_index.py and rebuilt after every analysis</footer>
<script>
(() => {{
  const q = document.getElementById('q'), cards = [...document.querySelectorAll('.artist')], none = document.getElementById('nomatch');
  q?.addEventListener('input', () => {{
    const t = q.value.trim().toLowerCase(); let shown = 0;
    cards.forEach(c => {{ const ok = !t || c.dataset.search.includes(t); c.hidden = !ok; shown += ok; }});
    none.hidden = shown > 0;
  }});
}})();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=".", help="repo root containing analyses/ (default: .)")
    build_index(ap.parse_args().root)
