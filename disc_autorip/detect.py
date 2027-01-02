"""Reading MakeMKV's output, telling movies from TV, naming discs and checking the library."""
import csv, difflib, json, os, re
import urllib.parse, urllib.request
from . import config

# ---------------- MakeMKV robot-output parsing ----------------
def parse_robot(text):
    drives, disc, titles = [], {}, {}
    rdr = csv.reader(l.split(":", 1)[1] for l in text.splitlines() if ":" in l)
    kinds = [l.split(":", 1)[0] for l in text.splitlines() if ":" in l]
    for kind, row in zip(kinds, rdr):
        if kind == "DRV" and len(row) >= 7:
            drives.append({"index": int(row[0]), "state": int(row[1]), "flags": row[3],
                           "drive": row[4], "disc": row[5], "device": row[6]})
        elif kind == "CINFO" and len(row) >= 3:
            disc[int(row[0])] = row[2]
        elif kind == "TINFO" and len(row) >= 4:
            titles.setdefault(int(row[0]), {})[int(row[1])] = row[3]
        elif kind == "SINFO" and len(row) >= 5:
            # SINFO:title,stream,attribute,code,value  (attribute 1 = type, 3 = language code)
            titles.setdefault(int(row[0]), {}).setdefault("streams", {}).setdefault(int(row[1]), {})[int(row[2])] = row[4]
    return drives, disc, titles

def hms(s):
    try:
        h, m, sec = (int(x) for x in s.split(":")); return h*3600 + m*60 + sec
    except Exception:
        return 0

def video_info(t):
    """The first video stream of a title: {"w", "h", "codec"} from SINFO (19 = size like 1920x1080, 7/6 = codec).
    Empty when MakeMKV didn't say."""
    for _, st in sorted((t.get("streams") or {}).items()):
        if not (st.get(1) or "").lower().startswith("video"): continue
        m = re.match(r"\s*(\d+)\s*x\s*(\d+)", st.get(19) or "")
        return {"w": int(m.group(1)) if m else 0, "h": int(m.group(2)) if m else 0,
                "codec": st.get(7) or st.get(6) or st.get(5) or ""}
    return {}

# SINFO attributes kept for each stream, for disc reports: type, name, language code and name, codec (id, short,
# long), bit rate, channels, sample rate, size, flags (MakeMKV's: default, forced, ...), metadata language, channel
# layout. Enough to tell which of a short's localized playlists is the English one.
STREAM_KEEP = (1, 2, 3, 4, 5, 6, 7, 13, 14, 17, 19, 22, 28, 30, 40)

def stream_info(t):
    """The title's streams in disc order, each {attribute number (as text): value} of STREAM_KEEP."""
    return [{str(k): v for k, v in sorted(st.items()) if k in STREAM_KEEP}
            for _, st in sorted((t.get("streams") or {}).items())]

def title_info(t):
    """Every TINFO attribute MakeMKV gave for the title, {number (as text): value}."""
    return {str(k): v for k, v in sorted((k, v) for k, v in t.items() if isinstance(k, int))}

def summarize_titles(titles):
    out = []
    for tid, t in titles.items():
        out.append({"id": tid, "secs": hms(t.get(9, "0:0:0")), "bytes": int(t.get(11, "0") or 0),
                    "chapters": int(t.get(8, "0") or 0), "file": t.get(27, ""), "name": t.get(2, ""),
                    "segments": frozenset(int(x) for x in re.findall(r"\d+", t.get(26, ""))),
                    "seg_order": [int(x) for x in re.findall(r"\d+", t.get(26, ""))],
                    "audio_langs": frozenset((st.get(3) or "").lower() for st in t.get("streams", {}).values()
                                             if (st.get(1) or "").lower().startswith("audio") and st.get(3)),
                    "video": video_info(t), "tinfo": title_info(t), "stream_info": stream_info(t)})
    return sorted(out, key=lambda x: (x["secs"], x["bytes"]), reverse=True)

# A season in the label means TV. "Disc 2", "Vol. 1" and "Episode IV" are also on plenty of film discs (combo packs,
# Kill Bill, Star Wars), so they only tip the balance when the titles look like episodes too.
TV_LABEL_STRONG = re.compile(r"(\bS\d{1,2}\b|SEASON|\bS\d{1,2}D\d|\bSET\s*\d+)", re.I)
TV_LABEL_WEAK = re.compile(r"(\bDISCS?\s*\d+|\bVOL(UME)?\s*\d+|\bEPISODES?\b)", re.I)
TV_LABEL = re.compile(TV_LABEL_STRONG.pattern[:-1] + "|" + TV_LABEL_WEAK.pattern[1:], re.I)

def label_tv(text):
    """'strong' (a season), 'weak' (a disc, volume or episode number) or ''."""
    text = (text or "").replace("_", " ")
    return "strong" if TV_LABEL_STRONG.search(text) else "weak" if TV_LABEL_WEAK.search(text) else ""

def label_is_tv(text):
    return bool(label_tv(text))

def is_playall(t, group):
    """Duration heuristic: a 'play all' title is about as long as the sum of the episodes in group. When every title
    has a segment map, a title that doesn't hold the episodes' segments isn't one, whatever its length (a 70-minute
    film beside three featurettes that happen to add up to it)."""
    if len(group) < 2: return False
    if t.get("segments") and all(x.get("segments") for x in group) and \
            not all(x["segments"] <= t["segments"] for x in group):
        return False
    total = sum(x["secs"] for x in group)
    return total > 0 and abs(t["secs"] - total) / total <= 0.08

def segment_playalls(tlist):
    """True play-all titles by segment map: title P that is >= 2 episode-length titles played back to back.
    The contained titles must be episode length, must not share segments with each other, and must add up to
    about P's length (a seamless-branching film's shorter playlists reuse its segments, but aren't episodes and
    don't add up to it). Returns {playall_id: [contained title ids]}. Empty if no segment maps."""
    lo = int(config.c("general", "tv_episode_min_sec", "900"))
    hi = int(config.c("general", "tv_episode_max_sec", "4500"))
    out = {}
    with_segs = [t for t in tlist if t.get("segments")]
    for p in with_segs:
        inside = [q for q in with_segs if q is not p and q["segments"] < p["segments"] and q["secs"] < p["secs"]
                  and lo <= q["secs"] <= hi]
        parts, used = [], set()
        for q in sorted(inside, key=lambda q: (-q["secs"], q["id"])):     # whole episodes before pieces of them
            if used & q["segments"]: continue
            parts.append(q); used |= q["segments"]
        if len(parts) >= 2 and is_playall(p, parts):
            out[p["id"]] = sorted(q["id"] for q in parts)
    return out

def similar_lengths(titles):
    """True when every title is within tv_cluster_tolerance of the group's median length (episodes are)."""
    if not titles: return False
    tol = float(config.c("general", "tv_cluster_tolerance", "0.15"))
    med = sorted(t["secs"] for t in titles)[len(titles) // 2]
    return all(abs(t["secs"] - med) <= tol * med for t in titles)

def feature_branches(tlist, pa):
    """Play-all candidates that are really one film's branches: 2+ feature-length titles within a minute of each
    other (Disney discs carry the film once per language title card). Returns their ids."""
    minlen = int(config.c("general", "min_length_sec", "2700"))
    long = [t for t in tlist if t["id"] in pa and t["secs"] >= minlen]
    return {t["id"] for t in long if any(u is not t and abs(u["secs"] - t["secs"]) <= 60 for u in long)}

def episode_units(t):
    """How many episodes a TV title bundles: an 'episodes: N' override when one applies, else one per segment when
    the segment map is known."""
    if t.get("units"): return int(t["units"])
    return max(1, len(t.get("segments") or ()))

def apply_episode_count(eps, n):
    """The disc's saved name says it holds n episodes. Set e['units'] on the episode titles (in place) so they add
    up to n: titles already counted as single episodes stay single, and the rest is shared among the bundled titles
    (or, with none, the longest title) in proportion to their length. Returns a note for the log."""
    cur = sum(episode_units(e) for e in eps)
    if not n or n == cur: return f"disc has {cur} episodes, as the override says"
    if n < len(eps):
        return f"override says {n} episodes but the disc has {len(eps)} episode titles; ignoring it"
    targets = [e for e in eps if episode_units(e) > 1] or [max(eps, key=lambda e: (e["secs"], e["bytes"]))]
    left = n - sum(episode_units(e) for e in eps if e not in targets)
    if left < len(targets):               # the bundles were over-counted: re-share n over every title
        targets, left = list(eps), n
    total = sum(max(1, e["secs"]) for e in targets)
    raw = [left * max(1, e["secs"]) / total for e in targets]
    units = [max(1, int(r)) for r in raw]
    order = sorted(range(len(targets)), key=lambda i: raw[i] - int(raw[i]), reverse=True)
    while sum(units) < left:
        for i in order:
            if sum(units) < left: units[i] += 1
    while sum(units) > left:
        i = max((i for i in range(len(units)) if units[i] > 1), key=lambda i: units[i] - raw[i])
        units[i] -= 1
    for e, u in zip(targets, units, strict=True): e["units"] = u
    return f"override: disc has {n} episodes (autorip counted {cur}): " + ", ".join(
        f"title {e['id']} = {episode_units(e)}" for e in sorted(eps, key=lambda x: x["id"]))

def episode_cluster(tlist):
    """Pick episode titles by duration clustering.
    - keep titles between tv_episode_min_sec and tv_episode_max_sec (drops very short extras)
    - group titles whose lengths are within tv_cluster_tolerance of each other
    - drop 'play all' titles (length ~= sum of a group)
    - the episode group is the largest group with >= tv_episode_min_count titles
    Returns titles in disc (title-id) order, or [] if no episode group found."""
    lo = int(config.c("general", "tv_episode_min_sec", "900"))
    hi = int(config.c("general", "tv_episode_max_sec", "4500"))
    tol = float(config.c("general", "tv_cluster_tolerance", "0.15"))
    need = int(config.c("general", "tv_episode_min_count", "3"))
    pa = segment_playalls(tlist)
    cands = [t for t in tlist if lo <= t["secs"] <= hi and t["id"] not in pa]
    groups = []
    for t in sorted(cands, key=lambda x: x["secs"]):
        for g in groups:
            med = sorted(x["secs"] for x in g)[len(g)//2]
            if abs(t["secs"] - med) <= tol * med:
                g.append(t); break
        else:
            groups.append([t])
    groups = [[x for x in g if not is_playall(x, [y for y in g if y is not x])] for g in groups]
    groups = [g for g in groups if len(g) >= need]
    if not groups: return []
    best = max(groups, key=lambda g: (len(g), sum(x["bytes"] for x in g)))
    return sorted(best, key=lambda x: x["id"])

def is_dvd(disc_type, tlist):
    """A DVD: MakeMKV's disc type says so, or, when it says nothing, every feature-length title is DVD-sized
    (576 lines or fewer). Unsure means no: DVD-only rules then don't apply."""
    t = (disc_type or "").lower()
    if "dvd" in t: return True
    if t: return False
    minlen = int(config.c("general", "min_length_sec", "2700"))
    hs = [(x.get("video") or {}).get("h") for x in tlist if x["secs"] >= minlen]
    return bool(hs) and all(h and h <= 576 for h in hs)

def disjoint(a, b, dvd=False):
    """True when titles a and b are different content, by their segment maps: no segment in common, or only a
    small shared piece (a studio logo or warning clip, at most a fifth of the shorter list). False when either
    has no segment map, since then it can't be told."""
    sa, sb = a.get("segments") or frozenset(), b.get("segments") or frozenset()
    if not sa or not sb: return False
    if dvd and a.get("seg_order") and a.get("seg_order") == b.get("seg_order") and abs(a["secs"] - b["secs"]) > 5:
        # The same map, yet not the same content. On a DVD the numbers are cells, counted again from 1 in each
        # title set, so two films can both be "1-9" (Perry Mason double-feature DVDs, 2026-12-26). The same
        # cells in the same order play for the same time, whatever audio tracks come with them. Never on a
        # Blu-ray: there the numbers are clips shared by the whole disc, and a decoy playlist can use the same
        # clips in the same order, cut a few seconds differently.
        return True
    shared = len(sa & sb)
    return shared == 0 or shared / min(len(sa), len(sb)) <= 0.2 or (shared == 1 and min(len(sa), len(sb)) >= 2)

def made_of_others(t, pool):
    """True when title t is two or more titles of pool played back to back (a "play both films" or play-all
    title): their segments are all in t's, and together they're most of its length."""
    parts = [u for u in pool if u is not t and u.get("segments") and u["segments"] < (t.get("segments") or frozenset())]
    return len(parts) >= 2 and sum(u["secs"] for u in parts) >= 0.8 * t["secs"]

def distinct_features(tlist, disc_type=""):
    """Two or more different films on one disc (a double feature, a 2-movie collection): feature-length titles
    whose segments don't overlap, each at least 60% as long as the longest of them. Versions of one film
    (language title cards, editions, decoy playlists) share their segments, so they never count twice; a title
    that plays the films back to back doesn't count. Returns the films in title order, or [] for a one-film disc
    (or one without segment maps)."""
    minlen = int(config.c("general", "min_length_sec", "2700"))
    feats = [t for t in tlist if t["secs"] >= minlen and t.get("segments")]
    feats = [t for t in feats if not made_of_others(t, feats)]
    dvd = is_dvd(disc_type, tlist)
    out = []
    for t in sorted(feats, key=lambda x: (x["secs"], x["bytes"]), reverse=True):
        if out and t["secs"] < 0.6 * out[0]["secs"]: break
        if all(disjoint(t, u, dvd) for u in out): out.append(t)
    if len(out) < 2: return []
    # Each film's own decoys: of its look-alikes (sharing its segments, within 2% of its length), the one whose
    # segments play in order. Picking the longest could take a scrambled playlist.
    def best(t):
        alike = [u for u in feats if u is t or (not disjoint(t, u, dvd) and abs(u["secs"] - t["secs"]) <= 0.02 * t["secs"])]
        return min(alike, key=lambda u: (order_score(u), u is not t, u["id"]))
    return sorted((best(t) for t in out), key=lambda x: x["id"])

def distinct_episodes(tlist):
    """Episodes told apart by their segment maps when their lengths vary too much for episode_cluster (45 to 60
    minutes on one disc): at least tv_episode_min_count episode-length titles, none sharing segments with another,
    the shortest at least half the longest, and no longer title besides ones that play them back to back.
    Returns them in title order, or []."""
    lo = int(config.c("general", "tv_episode_min_sec", "900"))
    hi = int(config.c("general", "tv_episode_max_sec", "4500"))
    need = int(config.c("general", "tv_episode_min_count", "3"))
    eps = [t for t in tlist if lo <= t["secs"] <= hi]
    if len(eps) < need or not all(t.get("segments") for t in eps): return []
    if any(not disjoint(a, b) for i, a in enumerate(eps) for b in eps[i + 1:]): return []
    if min(t["secs"] for t in eps) < 0.5 * max(t["secs"] for t in eps): return []
    if any(t["secs"] > hi and not made_of_others(t, eps) for t in tlist): return []
    return sorted(eps, key=lambda x: x["id"])

def episodes_outweigh(eps, others):
    """A TV disc with one longer title besides its episodes (The Dark Crystal: Age of Resistance disc 2: four
    45-50 minute episodes and an 83-minute making-of), told from a film with featurettes, without a TV label: at
    least tv_episode_min_count episodes, none sharing segments with each other or a longer title, together at least
    twice the longest of those, and each at least half as long as it (a film's featurettes are a fraction of it)."""
    need = int(config.c("general", "tv_episode_min_count", "3"))
    if len(eps) < need or not all(t.get("segments") for t in eps + others): return False
    if any(not disjoint(a, b) for i, a in enumerate(eps) for b in eps[i + 1:] + others): return False
    longest = max(t["secs"] for t in others)
    return sum(t["secs"] for t in eps) >= 2 * longest and min(t["secs"] for t in eps) >= 0.5 * longest

def classify(tlist, label_says_tv=False, force_movie=False):
    """Return ('movie', main_title) or ('tv', [episode titles]) or ('none', None).
    Movies: main movie only = the longest title (extras are not ripped), or the plain version of it when the
    longest is the same film with an introduction added. TV: individual episodes only; true play-all titles are
    dropped. label_says_tv: True or 'strong' (a season label or a saved TV name), 'weak' (a disc, volume or episode
    number: TV only if the titles look like it, or there's no feature-length title), or False.
    force_movie: the disc's saved name is a film's, so it's a movie whatever its titles look like."""
    minlen = int(config.c("general", "min_length_sec", "2700"))
    lo = int(config.c("general", "tv_episode_min_sec", "900"))
    feature = [t for t in tlist if t["secs"] >= minlen]
    if force_movie:
        if not tlist: return "none", None
        return "movie", plain_version(feature, feature[0]) if feature else tlist[0]
    pa = segment_playalls(tlist)
    if label_says_tv not in (True, "strong"):
        branches = feature_branches(tlist, pa)
        if branches:                        # one film in several language versions, not play-alls
            pa = {k: v for k, v in pa.items() if k not in branches}
    eps = episode_cluster(tlist)
    de = distinct_episodes(tlist)
    if len(de) > len(eps): eps = de          # every episode, also when their lengths vary more than the cluster allows
    def episodes_besides(pa):
        return [t for t in tlist if t["id"] not in pa and t["secs"] >= lo]
    if label_says_tv == "weak":
        # a film with a "Disc 1" label: one or two long titles and extras, no episode group, no play-all
        # ("Episode IV" with three 20-minute featurettes is still a film: its extras don't outweigh it)
        others = [t for t in feature if t not in eps and not is_playall(t, eps) and t["id"] not in pa]
        outweigh = bool(eps) and (not others or sum(t["secs"] for t in eps) > max(t["secs"] for t in others))
        label_says_tv = bool(outweigh or not feature or (pa and similar_lengths(episodes_besides(pa))))
    if label_says_tv:
        if pa:
            # keep every non-play-all title that isn't a short extra, in disc order (incl. multi-episode bundles)
            keep = [t for t in tlist if t["id"] not in pa and t["secs"] >= lo]
            if keep: return "tv", sorted(keep, key=lambda x: x["id"])
        if eps: return "tv", eps
        # TV label, no play-all found: titles may be distinct episodes bundled into multi-episode files.
        # Keep all of them (never drop content); bundled ones are flagged for splitting.
        keep = [t for t in tlist if t["secs"] >= lo]
        if keep: return "tv", sorted(keep, key=lambda x: x["id"])
    if eps:
        others = [t for t in feature if t not in eps and not is_playall(t, eps) and t["id"] not in pa]
        if not others or episodes_outweigh(eps, others):
            return "tv", eps
    if pa and not label_says_tv:
        keep = episodes_besides(pa)
        # without a TV label, only titles of episode-like, similar lengths make a TV disc
        if len(keep) >= int(config.c("general", "tv_episode_min_count", "3")) and similar_lengths(keep):
            return "tv", sorted(keep, key=lambda x: x["id"])
    if not feature:
        main, _ = short_feature(tlist)
        return ("movie", main) if main else ("none", None)
    return "movie", plain_version(feature, feature[0])

def short_feature(tlist):
    """For a disc with no feature-length title and no episodes (a 22-minute special with a few extras): (main,
    candidates). main is the title that clearly is the main program, else None: at least short_feature_min_sec long,
    half again as long as every other title and twice its size, and not a play-all of other titles. Its copies
    (another playlist within a minute and 2%) don't count against it; pick_main chooses between them later.
    candidates: the titles long enough to be it, and any title that keeps it from being clear, longest first (at
    most 8), to ask about when main is None."""
    lo = int(config.c("general", "short_feature_min_sec", "900"))
    order = sorted(tlist, key=lambda t: (t["secs"], t["bytes"]), reverse=True)
    if not order or order[0]["secs"] < lo: return None, []
    top = order[0]
    copies = look_alikes(tlist, top)
    rest = [t for t in order if t is not top and t not in copies]
    def dwarfs(t):
        return top["secs"] >= 1.5 * t["secs"] and (not top["bytes"] or not t["bytes"] or top["bytes"] >= 2 * t["bytes"])
    inside = [t for t in rest if t.get("segments") and top.get("segments") and t["segments"] < top["segments"]]
    playall = len(inside) >= 2 and sum(t["secs"] for t in inside) >= 0.8 * top["secs"]
    cands = [t for t in order if t["secs"] >= lo or not dwarfs(t)][:8]
    return (top if all(dwarfs(t) for t in rest) and not playall else None), cands

def wraps(t, base):
    """True when title t is title base with something added before or after it (a host's introduction, a
    sing-along lead-in): every segment of base, in the same order and back to back, plus a few minutes more."""
    a, b = t.get("seg_order") or [], base.get("seg_order") or []
    if not a or not b or len(a) <= len(b) or not set(b) < set(a): return False
    if not 0 < t["secs"] - base["secs"] <= 20 * 60: return False
    return any(a[i:i + len(b)] == b for i in range(len(a) - len(b) + 1))

def plain_version(feature, main):
    """The film without an introduction: if main wraps another feature-length title, that one."""
    seen = set()
    while main["id"] not in seen:
        seen.add(main["id"])
        inner = [t for t in feature if t is not main and wraps(main, t)]
        if not inner: break
        main = max(inner, key=lambda t: (t["secs"], t["bytes"]))
    return main

# ---- movies: decoy titles and editions ----
def look_alikes(tlist, main):
    """Titles that could be the main feature on a disc padded with decoys: within a minute and 2% of its size."""
    return [t for t in tlist if abs(t["secs"] - main["secs"]) <= 60
            and (not main["bytes"] or abs(t["bytes"] - main["bytes"]) <= 0.02 * main["bytes"])]

def order_score(t):
    """How often the segment list steps backwards. The real film plays its segments in order; decoys jump around."""
    o = t.get("seg_order") or []
    return sum(1 for a, b in zip(o, o[1:]) if b < a)

LANG_NAMES = {"eng": "English", "fra": "French", "fre": "French", "spa": "Spanish", "deu": "German", "ger": "German",
              "ita": "Italian", "jpn": "Japanese", "por": "Portuguese", "nld": "Dutch", "dut": "Dutch", "zho": "Chinese",
              "chi": "Chinese", "kor": "Korean", "rus": "Russian", "pol": "Polish", "swe": "Swedish", "dan": "Danish",
              "nor": "Norwegian", "fin": "Finnish", "ces": "Czech", "cze": "Czech", "hun": "Hungarian", "tur": "Turkish",
              "tha": "Thai", "hin": "Hindi", "ara": "Arabic", "heb": "Hebrew", "ell": "Greek", "gre": "Greek"}

def length_text(secs):
    h, m = divmod(int(round((secs or 0) / 60)), 60)
    return f"{h}h {m:02d}m" if h else f"{m} min"

def candidate_info(t):
    """What tells look-alike titles apart, for the "which title is the movie?" question: playlist file, length,
    size, chapters, audio languages, and whether its segments play in order."""
    langs = sorted(t.get("audio_langs") or [])
    return {"id": t["id"], "minutes": round(t["secs"] / 60, 1), "length": length_text(t["secs"]),
            "order_score": order_score(t), "playlist": t.get("file") or "", "chapters": t.get("chapters") or 0,
            "gb": round((t.get("bytes") or 0) / 1e9, 1), "segments": len(t.get("seg_order") or []),
            "audio": [LANG_NAMES.get(x, x) for x in langs]}

def candidate_label(c):
    """One line for a candidate title: 'Title 11: 1h 56m, 00800.mpls, English, French, plays in order'."""
    bits = [c.get("length") or f"{c.get('minutes')} min"]
    if c.get("playlist"): bits.append(c["playlist"])
    if c.get("audio"): bits.append(", ".join(c["audio"][:3]) + (" +" if len(c["audio"]) > 3 else ""))
    if c.get("segments"):
        bits.append("plays in order" if not c.get("order_score") else f"jumps back {c['order_score']}×")
    return f"Title {c['id']}: " + ", ".join(bits)

def pick_main(tlist, main, wanted=None):
    """(title, candidates, sure). wanted: a title number saved with the disc's name.
    With 3+ look-alikes the one whose segments run in order wins; a tie means autorip can't tell."""
    if wanted is not None:
        hit = [t for t in tlist if t["id"] == wanted]
        return (hit[0], [], True) if hit else (main, [], False)
    cands = look_alikes(tlist, main)
    if len(cands) < 3: return main, [], True
    ranked = sorted(cands, key=lambda t: (order_score(t), t["id"]))
    if not ranked[0].get("seg_order"): return main, ranked, False
    sure = order_score(ranked[0]) < order_score(ranked[1])
    if not sure:
        tied = [t for t in ranked if order_score(t) == order_score(ranked[0])]
        if variants_of_one_film(tied):
            pick = main if any(t["id"] == main["id"] for t in tied) else ranked[0]
            config.log(f"titles {', '.join(str(t['id']) for t in tied)} are versions of the same film (they play "
                       f"its shared segments in the same order, with different short inserts); ripping title {pick['id']}")
            return pick, ranked, True
    return ranked[0], ranked, sure

def _shared_order(a, shared):
    seen, out = set(), []
    for x in a.get("seg_order") or []:
        if x in shared and x not in seen: seen.add(x); out.append(x)
    return out

def variants_of_one_film(ts):
    """Titles that are one film in several versions (seamless branching: language title cards, angles): nearly the
    same length (within 3%), sharing at least 3 segments, which every one plays in the same order. 2026-12-21:
    Toy Story's titles 19, 27 and 28 share segments 66, 401, 402, 403, 404 in that order, with a different short
    insert between each; all "jump back" the same 4 times, so autorip couldn't tell them apart and asked. Decoy
    playlists don't pass: they play the film's segments out of order."""
    if len(ts) < 2: return False
    longest = max(t["secs"] for t in ts)
    if min(t["secs"] for t in ts) < 0.97 * longest: return False
    shared = frozenset.intersection(*[frozenset(t.get("seg_order") or []) for t in ts])
    if len(shared) < 3: return False
    orders = [_shared_order(t, shared) for t in ts]
    return all(o == orders[0] for o in orders)

def editions(tlist, main):
    """Other versions of the same film: long enough to be a feature, 2+ minutes different, sharing most segments."""
    minlen = int(config.c("general", "min_length_sec", "2700"))
    out = []
    for t in tlist:
        if t["id"] == main["id"] or t["secs"] < minlen or abs(t["secs"] - main["secs"]) < 120: continue
        if wraps(t, main) or wraps(main, t): continue        # the same cut with an introduction: not an edition
        if not t["segments"] or not main["segments"]: continue
        shared = len(t["segments"] & main["segments"]) / min(len(t["segments"]), len(main["segments"]))
        if shared >= 0.6 and t["secs"] >= 0.6 * main["secs"]: out.append(t)
    return out

def edition_names(titles):
    """{title id: 'Theatrical' | 'Extended' | 'Extended 2'} ordered by length (shortest is the theatrical cut)."""
    ordered = sorted(titles, key=lambda t: t["secs"])
    names = {ordered[0]["id"]: "Theatrical"}
    for i, t in enumerate(ordered[1:], 1): names[t["id"]] = "Extended" if i == 1 else f"Extended {i}"
    return names

def edition_file(folder, edition):
    """'Title (Year) {edition-Extended}' (Plex style) or 'Title (Year) - Extended' (Jellyfin style)."""
    style = (config.c("movies", "edition_naming") or "plex").lower()
    return f"{folder} - {edition}" if style == "jellyfin" else f"{folder} {{edition-{edition}}}"

# ---------------- title naming / matching ----------------
GENERIC = re.compile(r"^(dvd(_?video)?|bdrom|bd_?rom|blu-?ray|logical_volume_id|volume_?\d*|disc\d*|untitled|no ?name|video_ts|movie|\d+)$", re.I)
JUNK = re.compile(r"\b(ws|fs|16x9|4x3|widescreen|fullscreen|bd|bluray|blu ray|dvd|uhd|4k|se|ce|ntsc|pal|r1|us|na|retail)\b", re.I)

def clean_name(raw):
    s = re.sub(r"[_\.]+", " ", raw or "").strip()
    s = JUNK.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -")
    return s.title() if s.isupper() or s.islower() else s

def norm(s):
    s = re.sub(r"\(\d{4}\)", "", s.lower())
    s = re.sub(r"^(the|a|an)\s+", "", s.strip())
    s = s.replace("&", "and")
    return re.sub(r"[^a-z0-9]+", "", s)

def candidate_names(disc, volume_label):
    names = []
    for raw in (disc.get(2, ""), disc.get(30, ""), volume_label or "", disc.get(32, "")):
        if raw and not GENERIC.match(raw.strip()):
            n = clean_name(raw)
            if n and n not in names: names.append(n)
    return names

TV_OVR = re.compile(r"^tv\s*:\s*(?P<rest>.+)$", re.I)

FILMS_OVR = re.compile(r"^FILMS\s*:\s*(?P<rest>.*)$", re.I)

def parse_override(v):
    """'Title (Year)' -> movie; 'SKIP' -> skip;
    'TV: Show | S01 | E05 | folder: Show Folder | episodes: 7 | tmdb=1234' -> tv. After the show name every part
    is optional, in any order:
      S01           season
      E05           first episode on this disc
      folder: X     the show's folder, when it differs from the name in file names
                    (TV Shows/Inuyasha/Season 02/Inuyasha (2000) - S02E14.mkv: show "Inuyasha (2000)", folder "Inuyasha")
      episodes: 7   how many episodes the disc holds, when autorip's count is wrong
      tmdb=1234     the show's TMDB id, when the name alone finds the wrong show"""
    v = v.strip()
    if v.upper() == "SKIP": return {"kind": "skip"}
    m = FILMS_OVR.match(v)
    if m:
        # 'FILMS: 0=The Emperor's New Groove (2000) | 1=Kronk's New Groove (2005)': a disc with several films,
        # each title filed as its own movie. A title not listed isn't ripped until it's named.
        films = {}
        for part in m.group("rest").split("|"):
            k, _, val = part.partition("=")
            if k.strip().isdigit() and val.strip(): films[int(k.strip())] = val.strip()
        return {"kind": "films", "films": films, "name": "", "title": None, "editions": None}
    m = TV_OVR.match(v)
    if m:
        parts = [p.strip() for p in m.group("rest").split("|")]
        out = {"kind": "tv", "show": parts[0], "season": None, "start": None, "folder": None, "episodes": None,
               "tmdb": None, "ignored": []}
        for p in parts[1:]:
            s, e = re.fullmatch(r"S(\d{1,2})", p, re.I), re.fullmatch(r"E(\d{1,3})", p, re.I)
            f = re.fullmatch(r"folder\s*[:=]\s*(.+)", p, re.I)
            n = re.fullmatch(r"(?:episodes|eps)\s*[:=]\s*(\d{1,3})", p, re.I)
            t = re.fullmatch(r"tmdb\s*[:=]\s*(\d+)", p, re.I)
            if s: out["season"] = int(s.group(1))
            elif e: out["start"] = int(e.group(1))
            elif f: out["folder"] = f.group(1).strip()
            elif n and int(n.group(1)) > 0: out["episodes"] = int(n.group(1))
            elif t: out["tmdb"] = int(t.group(1))
            elif p: out["ignored"].append(p)
        if out["show"]: return out
    # 'Title (Year) | title=7 | editions=both': options after the name
    parts = [p.strip() for p in v.split("|")]
    out = {"kind": "movie", "name": parts[0], "title": None, "editions": None}
    for p in parts[1:]:
        k, _, val = p.partition("=")
        k, val = k.strip().lower(), val.strip()
        if k == "title" and val.isdigit(): out["title"] = int(val)
        elif k == "editions" and val in ("longest", "both"): out["editions"] = val
    return out

def load_overrides():
    o = {}
    try:
        with open(config.path("general", "overrides_file"), encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or "\t" not in line: continue
                k, v = line.rstrip("\n").split("\t", 1); o[k.strip().lower()] = v.strip()
    except FileNotFoundError:
        pass
    return o

def disc_fingerprint(label, disc_name, tlist):
    """Identity of a disc, as stored in processed.json: label | MakeMKV name | titles | longest | total bytes.
    Two discs that share a generic label ("DVD_VIDEO") still get different fingerprints."""
    longest = tlist[0] if tlist else None
    return f'{label}|{disc_name}|{len(tlist)}|{longest["secs"] if longest else 0}|{sum(t["bytes"] for t in tlist)}'

SET_NUM = re.compile(r"(?i)(?:(?<=^)|(?<=[_\s.-]))(D|DISC|DISK|DVD|BD|VOL)[_\s.-]?(\d{1,2})(?=$|[_\s.-])")

def disc_set(label):
    """('INUYASHA_S1_D#', 3) for a label like INUYASHA_S1_D3: the pattern the other discs of the box set share,
    and this disc's number. None when the label has no disc number or is too vague to be a set."""
    label = (label or "").strip()
    if not label or GENERIC.match(label): return None
    m = None
    for m in SET_NUM.finditer(label): pass
    if not m: return None
    key = label[:m.start(2)] + "#" + label[m.end(2):]
    if GENERIC.match(key.replace("#", "")) or len(key.replace("#", "").strip("_ .-")) < 3: return None
    return key, int(m.group(2))

def find_override(ov, fp, label, disc_name, sets=True):
    """A disc's saved name: an entry for this exact disc ("fp:<fingerprint>") wins, then its label, then its name,
    then a name saved for its box set (unless sets is False: a name for the whole set doesn't say which film).
    A generic label ("DVD_VIDEO", "DISC1") only matches by fingerprint, so one saved name can't catch every disc
    that happens to share it."""
    if fp and ov.get("fp:" + fp.lower()): return ov["fp:" + fp.lower()]
    for k in (label, disc_name):
        k = (k or "").strip()
        if k and not GENERIC.match(k) and ov.get(k.lower()): return ov[k.lower()]
    if not sets: return None
    ds = disc_set(label)                      # box-set mode: a name saved for the whole set ("set:INUYASHA_S1_D#")
    if ds and ov.get("set:" + ds[0].lower()): return ov["set:" + ds[0].lower()]
    return None

VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".ts", ".m2ts", ".iso"}
IGNORE_DIRS = {"configurations", "system volume information", "#recycle", "_autorip-review", "@eadir", ".streams"}

def lib_norm(s):
    """norm() plus cleanup of rip-style names: trailing _tNN, [ids], SxxEyy."""
    s = os.path.splitext(s)[0] if os.path.splitext(s)[1].lower() in VIDEO_EXT else s
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = re.sub(r"_t\d+$", "", s.strip())
    s = re.sub(r"\bS\d{1,2}E\d{1,3}\b.*$", " ", s, flags=re.I)
    return norm(s)

def library_index(lib_dir):
    """Recursively index existing rips under lib_dir.
    Returns list of (display_name, relative_path) from:
      - every video file's name
      - every folder that directly contains a video file (the title folder)
      - parent folders of those, except top-level genre/container folders (which hold no video directly)
    Skips IGNORE_DIRS, hidden entries, and the review folder."""
    out, seen = [], set()
    if not os.path.isdir(lib_dir):
        config.log(f"library folder not found: {lib_dir}"); return None
    try:
        for root, dirs, files in os.walk(lib_dir):
            dirs[:] = [d for d in dirs if d.lower() not in IGNORE_DIRS and not d.startswith(".")
                       and d.lower() != config.c("nas", "review_subdir", "_autorip-review").lower()]
            vids = [f for f in files if os.path.splitext(f)[1].lower() in VIDEO_EXT and not f.startswith("._")]
            if not vids: continue
            rel = os.path.relpath(root, lib_dir)
            for f in vids:
                key = ("f", os.path.join(rel, f))
                if key not in seen: seen.add(key); out.append((os.path.splitext(f)[0], os.path.join(rel, f)))
            # folder chain: this folder, and ancestors down to (not including) a top-level container
            parts = [] if rel == "." else rel.split(os.sep)
            for i in range(len(parts), 0, -1):
                name = parts[i-1]
                if i == 1 and i != len(parts):
                    continue   # top-level folder that only holds subfolders = genre/container
                key = ("d", os.sep.join(parts[:i]))
                if key not in seen: seen.add(key); out.append((name, os.sep.join(parts[:i]) + os.sep))
    except OSError as e:
        config.log(f"cannot scan library {lib_dir}: {e}"); return None
    return out

def library_titles(lib_dir):
    idx = library_index(lib_dir)
    return None if idx is None else [n for n, _ in idx]

def jellyfin_enabled():
    return config.cb("jellyfin", "enabled", False) and bool(config.c("jellyfin", "url"))

def jellyfin_key():
    if not jellyfin_enabled(): return ""
    return config.keychain(config.c("jellyfin", "api_key_keychain_service"))

def jf(method, endpoint, body=None):
    if not jellyfin_enabled(): return None
    key = jellyfin_key()
    if not key: return None
    req = urllib.request.Request(config.c("jellyfin", "url") + endpoint, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Emby-Token": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read()
        return json.loads(data) if data else {}

def jellyfin_search(name):
    try:
        r = jf("GET", "/Items?" + urllib.parse.urlencode({"searchTerm": name, "IncludeItemTypes": "Movie", "Recursive": "true", "Limit": 10}))
        return None if r is None else [f'{i["Name"]} ({i.get("ProductionYear","")})' for i in r.get("Items", [])]
    except Exception as e:
        config.log(f"jellyfin search failed: {e}"); return None

def jellyfin_lookup_year(name):
    """Use Jellyfin's TMDB remote search to get canonical name + year."""
    if not jellyfin_enabled(): return None, None
    try:
        r = jf("POST", "/Items/RemoteSearch/Movie", {"SearchInfo": {"Name": name}})
        if r:
            best = r[0]; return best.get("Name"), best.get("ProductionYear")
    except Exception as e:
        config.log(f"jellyfin remote search failed: {e}")
    return None, None

QUAL = re.compile(r"\b(set|season|dis[ck]|vol(?:ume)?|part|pt|s)\s*0*(\d{1,3})\b", re.I)
QUAL_KEY = {"set": "set", "season": "season", "s": "season", "disc": "disc", "disk": "disc",
            "vol": "vol", "volume": "vol", "part": "part", "pt": "part", "v": "vol", "d": "disc"}
# Labels' short forms, written together: "PERRY-MASON-MOVIE-V3-D1" is volume 3, disc 1 (2026-12-26: it was held as
# a possible copy of "Perry-Mason-Movie-V2-D1").
QUAL_SHORT = re.compile(r"\b([vd])0*(\d{1,2})\b", re.I)

def qualifiers(s):
    """{'set': {4}, 'disc': {2}, ...} from names like 'Inuyasha HD Set 4 Disc 2' or 'S01E02'."""
    s = os.path.splitext(s)[0] if os.path.splitext(s)[1].lower() in VIDEO_EXT else s
    q = {}
    for rx in (QUAL, QUAL_SHORT):
        for m in rx.finditer(kw_arabic(s.replace("_", " ").replace(".", " "))):
            q.setdefault(QUAL_KEY[m.group(1).lower()], set()).add(int(m.group(2)))
    for m in re.finditer(r"\bS(\d{1,2})E\d{1,3}\b", s, re.I):
        q.setdefault("season", set()).add(int(m.group(1)))
    return q

def qualifiers_match(a, b):
    """Every set/season/disc/volume/part number on either side must be present and equal on the other."""
    qa, qb = qualifiers(a), qualifiers(b)
    return all(qa.get(k, set()) == qb.get(k, set()) for k in set(qa) | set(qb))

ROMAN = {"ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9}
# After one of these words, I and X are numbers too ("Part I", "Episode X").
KW_ROMAN = dict(ROMAN, i=1, x=10)
SEQ_KW = r"(?:part|pt|episode|chapter|vol(?:ume)?)"

def kw_arabic(s):
    """Roman numerals after Part/Episode/Chapter/Vol as digits: "Part II" -> "Part 2", "Episode V" -> "Episode 5"."""
    return re.sub(rf"\b({SEQ_KW})\s*([ivx]{{1,4}})\b",
                  lambda m: f"{m.group(1)} {KW_ROMAN[m.group(2).lower()]}" if m.group(2).lower() in KW_ROMAN else m.group(0),
                  s, flags=re.I)

def title_key(s):
    """(name without its sequel number, sequel number or None), both normalized like norm().
    The sequel number is the number after Part, Episode, Chapter or Vol ("The Godfather Part II", "Star Wars
    Episode 5"), else a number at the end of the name, also when it is glued to the last word ("HARRYPOTTER3",
    "Gremlins_2", "Rocky III"). Years ("(2004)", "2049") and set/season/disc numbers aren't sequel numbers."""
    s = os.path.splitext(s)[0] if os.path.splitext(s)[1].lower() in VIDEO_EXT else s
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = re.sub(r"_t\d+$", "", s.strip())
    s = re.sub(r"\bS\d{1,2}E\d{1,3}\b.*$", " ", s, flags=re.I)
    s = re.sub(r"\(\d{4}\)", " ", s).replace("_", " ").replace(".", " ")
    s = kw_arabic(re.sub(r"([A-Za-z])(\d)", r"\1 \2", s))
    seq = None
    kw = list(re.finditer(rf"\b{SEQ_KW}\s*0*(\d{{1,3}})\b", s, re.I))
    if kw:
        seq = int(kw[-1].group(1)); s = s[:kw[-1].start()] + " " + s[kw[-1].end():]
    s = QUAL.sub(" ", s).strip(" -")
    m = None if seq is not None else re.search(r"\s(\d{1,3}|[IVX]{1,4})$", s, re.I)
    if m:
        tok = m.group(1).lower()
        seq = int(tok) if tok.isdigit() else ROMAN.get(tok)
        if seq is not None: s = s[:m.start()]
    return norm(s), seq

def episode_number(s):
    """True when the name's sequel number is an Episode number ("Star Wars Episode IV")."""
    s = kw_arabic(re.sub(r"([A-Za-z])(\d)", r"\1 \2", s.replace("_", " ").replace(".", " ")))
    kw = list(re.finditer(rf"\b({SEQ_KW})\s*0*\d{{1,3}}\b", s, re.I))
    return bool(kw) and kw[-1].group(1).lower() == "episode"

def episode_unsure(a, b):
    """One name has an Episode number and the other is just the series name ("Star Wars Episode IV" / "Star Wars"),
    perhaps with the episode's title after the number ("Star Wars Episode V The Empire Strikes Back"):
    the library copy may be any of the episodes, and the first film of a series is often not Episode 1, so this
    is asked about, never taken as the same film or a different one, and never offered as an upgrade."""
    (ba, sa), (bb, sb) = title_key(a), title_key(b)
    if (sa is None) == (sb is None) or not ba or not bb: return False
    if sa is not None and not ba.startswith(bb): return False   # "Star Wars Episode V The Empire..." vs "Star Wars"
    if sb is not None and not bb.startswith(ba): return False
    return episode_number(a if sa is not None else b)

def sequel_conflict(a, b):
    """True when a and b are different films of a series: both have sequel numbers and they differ
    ("Harry Potter 3" / "Harry Potter 2"), or one is the other plus a Part/Chapter/Vol or trailing number from 2 to
    9 ("Gremlins_2" / "Gremlins", "The Godfather Part II" / "The Godfather"). An Episode number against the bare
    series name is unsure instead (episode_unsure)."""
    (ba, sa), (bb, sb) = title_key(a), title_key(b)
    if sa is not None and sb is not None: return sa != sb
    if episode_unsure(a, b): return False
    if (sa is None) != (sb is None) and ba == bb and ba: return 2 <= (sa or sb) <= 9
    return False

def same_title(name, t, n=None):
    """Exactly the same title: the same name once normalized (or the same name and sequel number, so
    "Rocky II" = "Rocky 2"), with matching set/season/disc numbers."""
    n = norm(name) if n is None else n
    if not qualifiers_match(name, t): return False
    if lib_norm(t) == n: return not sequel_conflict(name, t)
    ka, kb = title_key(name), title_key(t)
    return ka[1] is not None and ka == kb

# Words that make a different name for the same film ("Avatar Extended Edition", "Frozen The Movie"), as norm() leaves them.
EDITION_WORDS = re.compile(r"^(?:the|movie|film|extended|edition|special|collectors?|ultimate|anniversary|\d+(?:st|nd|rd|th)|"
                           r"directors?|cut|final|theatrical|unrated|uncut|remastered|restored|definitive|criterion|imax|"
                           r"widescreen|fullscreen|3d|hd|4k|uhd|hdr|bluray|dvd|digital|version|redux)+$")

def year_of(s):
    m = re.search(r"\((\d{4})\)", s or "")
    return int(m.group(1)) if m else None

def other_year(t, year, years=None):
    """True when both years are known and they are different films' years ("Batman (1966)" is not a 2017 film).
    One year apart is allowed: release dates differ by country. years: {name: [years]} from library_years, for a
    folder named without a year whose films are ("Family/BATMAN/Batman the Movie (1966).mkv")."""
    if not year: return False
    y = year_of(t)
    ys = [y] if y else (years or {}).get(t)
    return bool(ys) and all(abs(int(year) - v) > 1 for v in ys)

def library_years(idx):
    """{entry name: [years]} for entries whose year is known: from the name, or for a folder without one, from the
    video files under it. An entry name that is also something with no year to be found is left out (unknown)."""
    files = [(rel, year_of(n)) for n, rel in idx if not rel.endswith(os.sep)]
    out, unknown = {}, set()
    for n, rel in idx:
        y = year_of(n)
        if y: ys = [y]
        elif rel.endswith(os.sep):
            ys = [fy for frel, fy in files if frel.startswith(rel)]
            if not ys or None in ys: ys = None
            else: ys = sorted(set(ys))
        else: ys = None
        if ys is None: unknown.add(n)
        else: out.setdefault(n, []).extend(v for v in ys if v not in out.get(n, []))
    return {n: ys for n, ys in out.items() if n not in unknown}

def different_endings(n, t):
    """Names that share a long beginning (a series' name) and then say different things: "Perry Mason The Case of
    the Glass Coffin" / "... the Fatal Fashion" (2026-12-26), whose shared beginning made them look 81% alike.
    What's left once the shared beginning and end are taken off is at least 4 letters on both sides and mostly
    different. A typo or a missing word ("and the") leaves little or nothing on one side."""
    p = len(os.path.commonprefix([n, t]))
    a, b = n[p:], t[p:]
    s = len(os.path.commonprefix([a[::-1], b[::-1]]))
    if s: a, b = a[:-s], b[:-s]
    return p >= 5 and len(a) >= 4 and len(b) >= 4 and difflib.SequenceMatcher(None, a, b).ratio() < 0.5

def plain_title(s):
    """A disc's name as a film's name: without notes in brackets ("The Transformers: The Movie (40th Anniversary
    Edition)" -> "The Transformers: The Movie") or an edition after a dash, keeping a year ("(1986)")."""
    s = re.sub(r"\s*[\(\[](?!\d{4}[\)\]])[^\)\]]*[\)\]]", "", s or "")
    head, sep, tail = s.rpartition(" - ")
    if sep and head.strip() and EDITION_WORDS.match(re.sub(r"[^a-z0-9]+", "", tail.lower())): s = head
    return re.sub(r"\s+", " ", s).strip(" -:")

def near_name(n, t):
    """A name that may be the same film: nearly the same spelling; one name at the start of the other ("Blade Runner
    2049" / "Blade Runner", "Star Wars Episode IV" / "Star Wars"); one name at the end of the other, after a series or
    studio name ("National Lampoon's Christmas Vacation", "Indiana Jones and the Raiders of the Lost Ark", "Disney's
    Frozen"); or the same name plus edition words anywhere ("Avatar Extended Edition"). Not one name in the middle of
    the other: "The LEGO Batman Movie" is not "Batman". These are asked about, and a known year that differs rules
    them out (other_year)."""
    if different_endings(n, t): return False
    if difflib.SequenceMatcher(None, t, n).ratio() >= 0.8: return True
    short, long_ = sorted((n, t), key=len)
    if len(short) < 5 or short not in long_: return False
    return (long_.startswith(short) or long_.endswith(short)
            or bool(EDITION_WORDS.match(long_.replace(short, "", 1))))

def check_library(name, lib_dir, year=None):
    """Return ('present', match) | ('absent', None) | ('ambiguous', [matches]) | ('unknown', reason).
    year: the film's year when Jellyfin or TMDB knows it; library entries named with another year are other films."""
    n = norm(name)
    hits = jellyfin_search(name)
    if hits:
        exact = [h for h in hits if same_title(name, h, n) and not other_year(h, year)]
        if exact: return "present", exact[0]
    idx = library_index(lib_dir) if lib_dir else None
    if idx is None and hits is None:
        return "unknown", "no library access (NAS Movies folder not readable)"
    titles = [t for t, _ in idx or []]
    years = library_years(idx or [])
    exact = [t for t in titles if same_title(name, t, n) and not other_year(t, year, years)]
    if exact: return "present", exact[0]
    # Near matches: asked about, never taken as the same film. A different sequel number is a different film.
    close = [t for t in titles + (hits or []) if lib_norm(t) and qualifiers_match(name, t) and not sequel_conflict(name, t)
             and not other_year(t, year, years) and near_name(n, lib_norm(t))]
    if close: return "ambiguous", sorted(set(close))
    return "absent", None

def series_entries(name, lib_dir):
    """A disc label that is a series name plus a number ("HARRYPOTTER3") when your library names that series' films
    by title ("Harry Potter and the Prisoner of Azkaban"): the label doesn't say which film it is, so it shouldn't be
    ripped as a new title called "Harrypotter3". Returns the library entries of that series, or [] when the name
    isn't like that (no number, a short name, no titled film of the series, or an entry that is this very title)."""
    base, seq = title_key(name)
    if seq is None or len(base) < 5: return []
    titles = library_titles(lib_dir) or []
    if any(same_title(name, t) for t in titles): return []
    keys = [(t, title_key(t)[0]) for t in titles]
    if not any(k.startswith(base) and k != base for _, k in keys): return []
    return sorted({t for t, k in keys if k.startswith(base)})[:8]

def safe_fs(s):
    return re.sub(r'[\\/:*?"<>|]', "", s).strip().rstrip(".")
