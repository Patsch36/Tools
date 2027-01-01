import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class JsonTreeTests(unittest.TestCase):
    def test_link_to_ancestor_stops_at_link(self):
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            docs = Path(tmp) / "tree" / "docs"
            docs.mkdir(parents=True)
            (docs / "note.txt").touch()
            try:
                (docs / "back").symlink_to("..", target_is_directory=True)
            except (OSError, NotImplementedError) as error:
                self.skipTest(f"Directory symlinks unavailable: {error}")

            script = Path(__file__).resolve().with_name("jsontree.py")
            subprocess.run(
                [sys.executable, "-I", "-B", "-S", str(script)],
                cwd=tmp, input="tree\ns\n", text=True, check=True,
                stdout=subprocess.PIPE, timeout=5,
            )
            tree = json.loads((Path(tmp) / "directory_tree.json").read_text())
            self.assertEqual(tree["name"], "tree")
            self.assertEqual(len(tree["children"]), 1)
            child = tree["children"][0]
            self.assertEqual(child["name"], "docs")
            self.assertCountEqual(child["children"], [
                {"name": "note.txt", "type": "file"},
                {"name": "back", "type": "directory", "children": []},
            ])


if __name__ == "__main__":
    unittest.main()
