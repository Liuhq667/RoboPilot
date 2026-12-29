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

    def test_rejects_short_token_lookalikes_before_writing(self):
        for prefix in ("sk-", "ghp_", "github_pat_"):
            with self.subTest(prefix=prefix):
                source = self.version_file.read_text(encoding="utf8").splitlines()[0]
                self.version_file.write_text(source + "\ndata = " + repr(prefix + "x" * 18), encoding="utf8")
                with self.assertRaisesRegex(ValueError, "凭据"):
                    package.build()
                self.assertFalse(list(self.dist.iterdir()))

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


    def test_release_rejects_extra_files_and_staged_substitutions(self):
        from tools.verify_release import check_index
        files = {"README.md": b"public"}
        check_index(files, {"README.md": ("100644", b"public")})
        for index in ({"README.md": ("100644", b"other")},
                      {"README.md": ("120000", b"public")},
                      {"README.md": ("100644", b"public"), "runs/query.csv": ("100644", b"test")},
                      {}):
            with self.assertRaises(ValueError):
                check_index(files, index)

    def test_release_rejects_replaced_fixtures_and_embedded_credentials(self):
        from tools.verify_release import check_files
        files = {name: package.prepare(name) for name in package.FILES if name.startswith("tests/fixtures/")}
        check_files(files)
        for name, value in (("tests/fixtures/ppo.csv", b"replacement"),
                            ("README.md", b"api_key = '" + b"q" * 28 + b"'"),
                            ("docs/TESTING.md", b"Bearer " + b"a1_" * 12),
                            ("docs/demo.md", b"step,mean_return\n1,4\n2,3"),
                            ("robopilot/main.py", b"sk-" + b"y" * 16)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_files({**files, name: value})
