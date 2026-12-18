"""Every `sibling.name` used inside the disc_autorip package must exist in that sibling module.
(pyflakes can't see these; a wrong one only fails when that line runs, which might be on someone's Mac.)"""
import ast, os, unittest
from _support import read

PKG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "disc_autorip")

class ModuleRefs(unittest.TestCase):
    def test_all_cross_module_names_exist(self):
        mods = {f[:-3]: ast.parse(read(os.path.join(PKG, f))) for f in os.listdir(PKG) if f.endswith(".py")}
        defined = {}
        for m, tree in mods.items():
            names = set()
            for n in tree.body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): names.add(n.name)
                elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                        names |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    names |= {(a.asname or a.name).split(".")[0] for a in n.names}
            defined[m] = names
        bad = [f"{m}.py:{n.lineno}: {n.value.id}.{n.attr}" for m, tree in mods.items() for n in ast.walk(tree)
               if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in mods
               and n.value.id != m and n.attr not in defined[n.value.id]]
        self.assertEqual(bad, [])

if __name__ == "__main__":
    unittest.main()
