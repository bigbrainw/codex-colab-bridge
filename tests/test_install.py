import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from colab_bridge import VERSION
from install import Installation


class TestInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.app = Installation(self.home)
        self.app.upstream.parent.mkdir(parents=True)
        self.app.link.parent.mkdir(parents=True)
        self.app.upstream.write_text("#!/bin/sh\necho upstream\n")
        self.app.upstream.chmod(0o700)
        self.app.python.symlink_to(sys.executable)
        self.app.link.symlink_to(self.app.upstream)
        self.env = {**os.environ, "HOME": str(self.home)}

    def test_install_idempotence_and_restore(self):
        # Use the test venv's unmodified interpreter independent of the fake home.
        self.app.python = Path(sys.executable)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app.install()
            original_release = self.app.link.readlink()
            self.app.install()
            self.assertEqual(original_release, self.app.link.readlink())
            self.assertEqual(self.app.upstream.read_text(), "#!/bin/sh\necho upstream\n")
            version = subprocess.check_output([self.app.link, "--version"], env=self.env, text=True)
            self.assertEqual(VERSION, version.strip())
            self.app.restore()
            self.assertEqual(self.app.link.readlink(), self.app.upstream)
            self.assertEqual(subprocess.check_output([self.app.link], text=True), "upstream\n")

    def test_foreign_link_and_regular_file_preserved(self):
        self.app.link.unlink()
        self.app.link.symlink_to("/usr/bin/false")
        with self.assertRaises(SystemExit):
            self.app.install()
        self.assertEqual(self.app.link.readlink(), Path("/usr/bin/false"))
        self.app.link.unlink()
        self.app.link.write_text("unrelated")
        with self.assertRaises(SystemExit):
            self.app.restore()
        self.assertEqual(self.app.link.read_text(), "unrelated")

    def test_preflight_failure_leaves_original_command(self):
        self.app.python = Path("/usr/bin/false")
        with self.assertRaises(SystemExit):
            self.app.install()
        self.assertEqual(self.app.link.readlink(), self.app.upstream)
