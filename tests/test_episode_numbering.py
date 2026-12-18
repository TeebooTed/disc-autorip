"""Episode numbering on TV discs: a failed title or an unsplit bundle must not shift later episode numbers,
and a re-queued disc must get the same numbers again. Ripping, copying and the NAS are replaced by fakes."""
import os, json, shutil, tempfile, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
from _support import load, read# noqa: E402

def log_(*a, **k):
    if os.environ.get("VERBOSE"): print(*a, **k)

def read_json(p):
    with open(p) as f: return json.load(f)

def write(p, text):
    with open(p, "w") as f: f.write(text)

def scenario():
    src = os.path.join(ROOT, "autorip.py")
    T = tempfile.mkdtemp(); os.makedirs(f"{T}/nas/Movies"); os.makedirs(f"{T}/state")
    shutil.copy(src, f"{T}/autorip.py")
    write(f"{T}/overrides.tsv", "INU_D1\tTV: Inuyasha | S01\n")
    write(f"{T}/config.ini", f"""[general]
    enabled = true
    dry_run = false
    staging_dir = {T}/staging
    log_file = {T}/autorip.log
    state_file = {T}/state/processed.json
    lock_file = {T}/state/lock
    overrides_file = {T}/overrides.tsv
    cleanup_staging = true
    [nas]
    server = x
    share = s
    user = u
    mount_point = {T}/nas
    movies_subdir = Movies
    tv_subdir = TV Shows
    review_subdir = _autorip-review
    [notify]
    enabled = false
    """)
    A, _ = load(read(f"{T}/config.ini"), T)
    copied = []
    A.library.mount_nas = lambda: True; A.library.nas_ready = lambda *a, **k: True; A.library.free_bytes = lambda p: 10**15
    A.notify.notify = lambda *a, **k: None; A.drive.eject = lambda: None
    A.library.copy_to_nas = lambda s, d: (copied.append(os.path.relpath(d, f"{T}/nas")), "ok")[1]
    A.library.drop_staging = lambda s: None
    FAIL, UNSPLIT = set(), set()
    def fake_rip(d, e, rip_dir, ml, label, ctx):
        if e["id"] in FAIL: return {"tid": e["id"], "status": "failed", "file": None, "tier": 4, "why": "x", "errors": [], "recovered": False}
        return {"tid": e["id"], "status": "clean", "file": f"/tmp/t{e['id']}.mkv", "tier": 1, "errors": [], "recovered": False}
    A.recovery.rip_with_recovery = fake_rip; A.recovery.recovery_alert = lambda *a: None
    A.tv.split_bundled = lambda s, n: ([s], "nosplit") if any(f"t{u}." in s for u in UNSPLIT) else ([f"{s}-ep{j}" for j in range(n)], "ok")
    def ep(i, segs): return {"id": i, "secs": 1400*len(segs), "bytes": 10, "segments": frozenset(segs), "chapters": 6}
    def run(eps, fp, label="INU_D1"):
        copied.clear(); st = {}
        def done(r, eject_it=False, extra=None): st["r"] = r
        A.tv.handle_tv({"disc": label, "index": 0}, {2: label}, fp, eps, done, label, eps)
        return st["r"], list(copied)
    # 1) four single episodes, title 1 fails
    FAIL.add(1)
    r, c = run([ep(0,[10]), ep(1,[11]), ep(2,[12]), ep(3,[13])], "fpA")
    cnt = read_json(f"{T}/state/tv_counters.json"); log_("counters", cnt)
    assert [os.path.basename(x) for x in c] == ["Inuyasha - S01E01.mkv","Inuyasha - S01E03.mkv","Inuyasha - S01E04.mkv"], c
    assert cnt["inuyasha|S01"] == 5
    # 2) re-queue same disc after cleaning: all succeed, same numbers, counter unchanged
    FAIL.clear()
    r, c = run([ep(0,[10]), ep(1,[11]), ep(2,[12]), ep(3,[13])], "fpA")
    assert [os.path.basename(x) for x in c] == [f"Inuyasha - S01E0{i}.mkv" for i in (1,2,3,4)], c
    assert read_json(f"{T}/state/tv_counters.json")["inuyasha|S01"] == 5
    # 3) next disc: bundled title 0 (2 eps) fails to split, title 1 normal -> review 05-06, library E07
    UNSPLIT.add(0)
    r, c = run([ep(0,[20,21]), ep(1,[22])], "fpB")
    assert c[0].endswith("Inuyasha - S01E05-E06 (bundled, needs split).mkv") and "_autorip-review" in c[0], c
    assert c[1] == "TV Shows/Inuyasha/Season 01/Inuyasha - S01E07.mkv", c
    assert read_json(f"{T}/state/tv_counters.json")["inuyasha|S01"] == 8
    # 4) bundled title that splits fine
    UNSPLIT.clear()
    r, c = run([ep(0,[30,31]), ep(1,[32])], "fpC")
    assert [os.path.basename(x) for x in c] == ["Inuyasha - S01E08.mkv","Inuyasha - S01E09.mkv","Inuyasha - S01E10.mkv"], c
    # 5) separate folder name: the folder uses it, file names keep the show name
    write(f"{T}/overrides.tsv", "INU_D2\tTV: Inuyasha (2000) | S02 | E14 | folder: Inuyasha\n")
    r, c = run([ep(0,[40]), ep(1,[41])], "fpD", "INU_D2")
    assert c == ["TV Shows/Inuyasha/Season 02/Inuyasha (2000) - S02E14.mkv",
                 "TV Shows/Inuyasha/Season 02/Inuyasha (2000) - S02E15.mkv"], c
    # 6) "episodes: 7" on a disc whose one long title has no segment map (autorip would count 1)
    write(f"{T}/overrides.tsv", "INU_D3\tTV: Inuyasha | S03 | E01 | episodes: 7\n")
    long_title = {"id": 0, "secs": 170 * 60, "bytes": 10, "segments": frozenset(), "chapters": 42}
    r, c = run([long_title], "fpE", "INU_D3")
    assert [os.path.basename(x) for x in c] == [f"Inuyasha - S03E0{i}.mkv" for i in range(1, 8)], c
    assert read_json(f"{T}/state/tv_counters.json")["inuyasha|S03"] == 8
    # 7) a folder name with no usable characters falls back to the show name, never to the TV folder itself
    write(f"{T}/overrides.tsv", "INU_D4\tTV: Inuyasha | S04 | E01 | folder: ..\n")
    r, c = run([ep(0,[50])], "fpF", "INU_D4")
    assert c == ["TV Shows/Inuyasha/Season 04/Inuyasha - S04E01.mkv"], c
    # 8) a show name with no usable characters goes to review, not into "TV Shows/Season 01/"
    write(f"{T}/overrides.tsv", "INU_D5\tTV: ... | S01\n")
    r, c = run([ep(0,[60])], "fpG", "INU_D5")
    assert r == "tv-review" and "_autorip-review" in c[0], (r, c)
    # state file atomic + readable
    A.config.record_result("x", {"a": 1}); assert read_json(f"{T}/state/processed.json") == {"x": {"a": 1}}
    assert not [f for f in os.listdir(f"{T}/state") if ".tmp-" in f]
    shutil.rmtree(T)

class EpisodeNumbering(unittest.TestCase):
    def test_scenarios(self):
        scenario()   # raises AssertionError on any wrong file name or counter

if __name__ == "__main__":
    unittest.main()
