import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from tools import package_source as package


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.dist = self.root / "dist"
        self.dist.mkdir()
        self.version_file = self.root / "robopilot" / "__init__.py"
        self.version_file.parent.mkdir()
        self.version_file.write_text('__version__ = "0.10.0"\n', encoding="utf8")
        self.enterContext(patch.multiple(package, ROOT=self.root, FILES=["robopilot/__init__.py"]))
        self.enterContext(patch("builtins.print"))

    def archive(self, version):
        path = self.dist / f"RoboPilot-{version}-source.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr("RoboPilot/robopilot/__init__.py", f'__version__ = "{version}"\n')
        checksum = path.with_suffix(".zip.sha256")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        checksum.write_text(f"{digest}  {path.name}\n", encoding="ascii")
        return path, checksum

    def test_build_retires_only_intact_older_packages(self):
        older = self.archive("0.9.0")
        newer = self.archive("0.11.0")
        changed = self.archive("0.8.0")
        changed[0].write_bytes(b"changed")
        other = self.dist / "personal.zip"
        other.write_bytes(b"personal")
        package.build()
        latest = self.dist / "RoboPilot-0.10.0-source.zip"
        self.assertTrue(all(not p.exists() for p in older))
        self.assertTrue(all(p.exists() for p in (*newer, *changed, other, latest, latest.with_suffix(".zip.sha256"))))

    def test_failed_packaging_leaves_prior_version_intact(self):
        older = self.archive("0.9.0")
        self.archive("0.10.0")
        with self.assertRaises(FileExistsError):
            package.build()
        self.assertTrue(all(p.exists() for p in older))

class ManifestTests(unittest.TestCase):
    def test_release_manifest_separates_fixtures_from_runtime(self):
        self.assertIn("tests/fixtures/robot-demo.log", package.FILES)
        self.assertFalse(any(name.startswith("examples/") for name in package.FILES))
        self.assertTrue(all(not n.endswith((".json", ".log", ".csv")) or n.startswith("tests/fixtures/")
                            for n in package.FILES))
