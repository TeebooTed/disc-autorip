"""Load a fresh disc_autorip package against a temporary data folder with its own config.ini."""
import importlib, os, sys, tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if ROOT not in sys.path: sys.path.insert(0, ROOT)

# The macOS code paths are what most tests exercise; test_linux.py loads with platform="linux".
os.environ.setdefault("DISC_AUTORIP_PLATFORM", "darwin")

MODULES = ("host", "config", "detect", "library", "notify", "drive", "progress", "recovery", "tmdb", "tracks", "tv",
           "run", "setup", "selftest", "diagnostics", "app", "coverage", "history", "mediaservers", "maintenance", "archive", "updates", "upgrade", "mqtt", "mkvkey", "discreport", "homeassistant", "serve", "addon", "cli", "staging")

def load(config_text, data_dir=None, platform="darwin", container=False, addon=False):
    """Returns (package, data_dir). Every module is re-imported, so settings are read from this config.ini.
    container: behave as in the Docker image (Linux only). Always set, so tests run the same inside the image."""
    data_dir = data_dir or tempfile.mkdtemp()
    with open(os.path.join(data_dir, "config.ini"), "w") as f: f.write(config_text)
    os.environ["DISC_AUTORIP_HOME"] = data_dir
    os.environ["DISC_AUTORIP_PLATFORM"] = platform
    os.environ["DISC_AUTORIP_CONTAINER"] = "1" if container or addon else "0"
    os.environ["DISC_AUTORIP_ADDON"] = "1" if addon else "0"
    for k in [k for k in sys.modules if k == "disc_autorip" or k.startswith("disc_autorip.")]:
        del sys.modules[k]
    pkg = importlib.import_module("disc_autorip")
    for m in MODULES: importlib.import_module(f"disc_autorip.{m}")
    return pkg, data_dir


class Facade:
    """The whole package as one namespace, for tests written against the earlier single-file autorip.py.
    Reading a name finds it in the module that defines it (config first for shared settings). Setting a name
    patches the defining module and every module holding the same object, and deleting it puts the originals back,
    so mock.patch.object(facade, name, ...) works as it would on a module."""
    ORDER = ("config", "detect", "drive", "recovery", "library", "tv", "run", "notify", "setup",
             "permissions", "progress", "tmdb", "tracks", "selftest", "app", "cli", "history", "mediaservers",
             "maintenance", "archive", "updates", "coverage", "diagnostics", "upgrade", "homeassistant", "mqtt", "staging", "host")   # host last: its low-level helpers share names

    def __init__(self, pkg):
        mods = [getattr(pkg, m) for m in self.ORDER if hasattr(pkg, m)]
        object.__setattr__(self, "_mods", mods)
        object.__setattr__(self, "_saved", {})
        object.__setattr__(self, "pkg", pkg)

    def _holders(self, name):
        """(defining module, [modules holding the same object]) for a name, or (None, [])."""
        found = [(m, getattr(m, name)) for m in self._mods
                 if hasattr(m, name) and not isinstance(getattr(m, name), type(sys))]
        if not found: return None, []
        home = next((m for m, v in found if getattr(v, "__module__", None) == m.__name__), found[0][0])
        orig = getattr(home, name)
        return home, [m for m, v in found if v is orig]

    def __getattr__(self, name):
        home, _ = self._holders(name)
        if home is None:
            if name in vars(builtins) or hasattr(sys.modules.get(name), "__name__"):
                return sys.modules.get(name) or getattr(builtins, name)
            raise AttributeError(name)
        return getattr(home, name)

    def __setattr__(self, name, value):
        _, holders = self._holders(name)
        if name in self._saved:
            holders = [m for m, _ in self._saved[name]]
        elif not holders:
            holders = [self._mods[0]]          # a new name (e.g. a builtin like open): the config module
            self._saved[name] = [(holders[0], _MISSING)]
        else:
            self._saved[name] = [(m, getattr(m, name)) for m in holders]
        for m in holders: setattr(m, name, value)

    def __delattr__(self, name):
        for m, v in self._saved.pop(name, []):
            if v is _MISSING: delattr(m, name)
            else: setattr(m, name, v)

_MISSING = object()
import builtins  # noqa: E402


def write(p, text, mode="w"):
    """Write a file and close it (no ResourceWarning)."""
    with open(p, mode) as f: f.write(text)

def read(p, mode="r"):
    with open(p, mode) as f: return f.read()

def read_json(p):
    import json
    with open(p) as f: return json.load(f)
