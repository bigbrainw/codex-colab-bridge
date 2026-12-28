"""Legacy, reversible overlay for an existing Google uv installation.

For a standalone installation use uv tool install . instead.
"""

import argparse
import hashlib
import json
import os
import secrets
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
FILES = sorted(p.relative_to(SOURCE) for p in (SOURCE / "colab_bridge").glob("*.py"))


def replace_link(link, target):
    tmp = link.with_name(".colab-mcp-" + secrets.token_hex(8))
    try:
        tmp.symlink_to(target)
        os.replace(tmp, link)
    finally:
        tmp.unlink(missing_ok=True)


class Installation:
    def __init__(self, home):
        self.link = home / ".local/bin/colab-mcp"
        self.upstream = home / ".local/share/uv/tools/colab-mcp/bin/colab-mcp"
        self.python = self.upstream.with_name("python")
        self.releases = home / ".local/share/colab-mcp-bridge/releases"

    def check(self):
        if not self.link.is_symlink() or not self.upstream.is_file():
            raise SystemExit(
                "This overlay requires an existing Google uv installation. "
                "Use uv tool install . for the standalone bridge. Nothing changed."
            )
        target = self.link.readlink()
        if target != self.upstream and not (
            target.parent.parent == self.releases and target.name == "colab-mcp"
        ):
            raise SystemExit("An unrelated program owns the colab-mcp link. Nothing changed.")
        return target

    def restore(self):
        if self.check() != self.upstream:
            replace_link(self.link, self.upstream)
        print(f"Restored the original launcher at {self.link}")

    def install(self):
        before = self.check()
        command = f'#!/bin/sh\nexec {shlex.quote(str(self.python))} -I {{entry}} "$@"\n'
        snapshot = {path: (SOURCE / path).read_bytes() for path in FILES}
        digest = hashlib.sha256(command.encode())
        for path, contents in snapshot.items():
            digest.update(bytes(path) + b"\0" + contents + b"\0")
        release = self.releases / digest.hexdigest()[:16]
        executable = release / "colab-mcp"
        # Point directly at the immutable entry point even if another install
        # atomically updates the symlink while an old process is starting.
        entry = release / "colab_bridge" / "__main__.py"
        launcher = command.replace("{entry}", shlex.quote(str(entry))).encode()
        self.releases.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not release.exists():
            temp = Path(tempfile.mkdtemp(dir=self.releases))
            try:
                (temp / "colab_bridge").mkdir(mode=0o700)
                for path, contents in snapshot.items():
                    (temp / path).write_bytes(contents)
                (temp / "colab-mcp").write_bytes(launcher)
                (temp / "colab-mcp").chmod(0o700)
                temp.rename(release)
            finally:
                if temp.exists():
                    shutil.rmtree(temp)
        if executable.read_bytes() != launcher or any(
            (release / path).read_bytes() != contents for path, contents in snapshot.items()
        ):
            raise SystemExit("The staged Colab installation differs from source. Nothing changed.")
        # Validate imports and loopback support before changing the live command.
        check = subprocess.run([executable, "doctor"], capture_output=True, text=True, timeout=15)
        if check.returncode or not json.loads(check.stdout)["loopback_bind_ok"]:
            raise SystemExit(
                "Colab preflight failed. Check the existing uv environment. Nothing changed."
            )
        if self.check() != before:
            raise SystemExit("The launcher changed while installing. Nothing was replaced.")
        if before != executable:
            replace_link(self.link, executable)
        print(f"Verified {self.link} → {executable}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore", action="store_true", help="Restore the original Google launcher")
    args = parser.parse_args()
    installation = Installation(Path.home())
    if args.restore:
        installation.restore()
    else:
        installation.install()


if __name__ == "__main__":
    main()
