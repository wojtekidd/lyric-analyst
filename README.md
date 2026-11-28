# Lyric Analyst

Song lyrics read with the seriousness of canonical poetry. A Claude Code agent reverse-engineers *how* a lyricist writes (sound patterns, imagery, wordplay, rhetoric, persona and allusion) and pairs every device with a verified example from the literary tradition. Each analysis ends in a toolkit of craft moves you can reuse in your own writing.

**Browse the analyses:** https://wojtekidd.github.io/lyric-analyst/

## What's here

| Path | What it is |
|---|---|
| `index.html` | Main page: what the project does and every artist analysed. Generated; don't edit by hand. |
| `analyses/<slug>.md` | Full report (source of truth) |
| `analyses/<slug>.json` | Sidecar data for the HTML: photo, links, songs with Spotify / YouTube / Genius URLs |
| `analyses/<slug>.html` | Dark HTML artist profile rendered from the two files above |
| `analyses/img/` | Cached artist photos used by the main page |
| `.claude/agents/lyric-analyst.md` | The agent: method, analytical framework, output rules |
| `.claude/lyric-analyst/render_profile.py` | Renders a report into its HTML profile, then rebuilds `index.html` |
| `.claude/lyric-analyst/render_index.py` | Rebuilds `index.html` from every analysis |
| `mcp-servers/` | The two Genius MCP servers the agent uses (vendored, MIT; see below) |

## Running an analysis

In Claude Code, from this folder, ask for one, e.g. *"Use the lyric-analyst agent to profile Doseone"* or *"…analyse 'The Deadener'"*. The agent:

1. pulls lyrics, credits and annotations from Genius,
2. writes `analyses/<slug>.md` and `analyses/<slug>.json`,
3. runs `uv run .claude/lyric-analyst/render_profile.py analyses/<slug>.md --lookup`, which renders the HTML profile and rebuilds `index.html`,
4. commits and pushes, and GitHub Pages republishes the site.

To re-render by hand after editing a report:

```bash
uv run .claude/lyric-analyst/render_profile.py analyses/<slug>.md   # profile + index
python3 .claude/lyric-analyst/render_index.py                        # index only
```

## Setup

Requirements: [Claude Code](https://claude.com/claude-code), Python 3.9+, [uv](https://docs.astral.sh/uv/), and a [Genius API access token](https://genius.com/api-clients).

```bash
export GENIUS_ACCESS_TOKEN=...            # e.g. in your shell profile; never commit it

cd mcp-servers/genius-mcp && uv venv && uv pip install -r requirements.txt && cd -
cd mcp-servers/lyricsgenius-mcp-server && uv venv && uv pip install -r requirements.txt && cd -
```

`.mcp.json` registers both servers with absolute paths for the original machine. Adjust them if you clone the repo elsewhere.

### Vendored MCP servers

- `mcp-servers/genius-mcp`: from [federicogarciav/genius-mcp](https://github.com/federicogarciav/genius-mcp) (MIT). Metadata, credits, relationships and annotations.
- `mcp-servers/lyricsgenius-mcp-server`: from [WinstonFassett/lyricsgenius-mcp-server](https://github.com/WinstonFassett/lyricsgenius-mcp-server) (MIT), with small local changes to `server.py` and `requirements.txt`. Full lyric text.

## Content notes

Reports quote lyrics only a few words at a time and point to Genius for the full text. Artist photos come from Wikimedia Commons (credited and licensed as shown on each profile) or from Spotify.
