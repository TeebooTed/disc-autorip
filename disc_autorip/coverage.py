"""Which episodes of each season are in the library, and which are missing (--coverage, the Seasons panel)."""
import json, os, re
from . import config, detect, library, tmdb

EP_IN_NAME = re.compile(r"(?i)\bS(\d{1,2})E(\d{1,3})(?:-?E(\d{1,3}))?")

def scan_tv(tv_dir):
    """{show folder: {season: {episode numbers}}} from file names like 'Show - S01E05.mkv' or 'S01E05-E06'."""
    out = {}
    if not tv_dir or not os.path.isdir(tv_dir): return out
    for show in sorted(os.listdir(tv_dir)):
        sdir = os.path.join(tv_dir, show)
        if show.startswith((".", "_")) or not os.path.isdir(sdir): continue
        for root, dirs, files in os.walk(sdir):
            dirs[:] = [x for x in dirs if not x.startswith((".", "_"))]
            for f in files:
                if os.path.splitext(f)[1].lower() not in detect.VIDEO_EXT or f.endswith(".partial"): continue
                m = EP_IN_NAME.search(f)
                if not m: continue
                season, a = int(m.group(1)), int(m.group(2))
                b = int(m.group(3)) if m.group(3) else a
                out.setdefault(show, {}).setdefault(season, set()).update(range(a, max(a, b) + 1))
    return out

def linked_shows():
    """{show folder name: TMDB id} from disc names saved with a TMDB link."""
    out = {}
    for v in detect.load_overrides().values():
        po = detect.parse_override(v)
        if po.get("kind") == "tv" and po.get("tmdb"):
            out[detect.safe_fs(po["show"])] = po["tmdb"]
    return out

def coverage():
    """[{show, season, have: [..], expected: n or None, missing: [..], source: 'tmdb'|'gaps'}] per season."""
    if not (library.mount_nas() and library.nas_ready(library.lib_root(), alert=False)):
        raise RuntimeError(f"the {library.lib_word()} isn't reachable")
    tv = library.nas_tv_dir()
    found, links, rows = scan_tv(tv), linked_shows(), []
    for show, seasons in found.items():
        for season, have in sorted(seasons.items()):
            expected, source = None, "gaps"
            if tmdb.tmdb_enabled() and show in links:
                try:
                    titles = tmdb.tmdb_season(links[show], season)
                    if titles: expected, source = sorted(titles), "tmdb"
                except Exception as e:
                    config.log(f"coverage: TMDB lookup for {show} S{season:02d} failed: {e}")
            want = set(expected) if expected else set(range(1, max(have) + 1))
            rows.append({"show": show, "season": season, "have": sorted(have),
                         "expected": len(expected) if expected else None,
                         "missing": sorted(want - have), "source": source})
    return rows

def compact(nums):
    """[1,2,3,5,7,8] -> '1-3, 5, 7-8'."""
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1: j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}"); i = j + 1
    return ", ".join(out)

def run(as_json=False):
    try:
        rows = coverage()
    except Exception as e:
        print(json.dumps({"error": str(e)}) if as_json else f"Couldn't check: {e}"); return 1
    if as_json:
        print(json.dumps({"seasons": rows})); return 0
    if not rows: print("No TV episodes found in the library yet."); return 0
    for r in rows:
        total = f" of {r['expected']}" if r["expected"] else ""
        miss = f"; missing {compact(r['missing'])}" if r["missing"] else "; complete" if r["expected"] else ""
        print(f"{r['show']} S{r['season']:02d}: {len(r['have'])}{total} episodes{miss}")
    return 0
