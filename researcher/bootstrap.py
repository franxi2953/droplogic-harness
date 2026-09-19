"""Prepare the writable data volume, then permanently drop root privileges.

Claude Code refuses bypassPermissions as root. Only /runs ownership is migrated;
read-only sources are never traversed. All agent/service code runs as uid 1000.
"""
import os
from pathlib import Path
import sys


def main():
    if os.environ.get("RESEARCHER_CONTAINER") != "1" or not Path("/.dockerenv").exists():
        raise SystemExit("Bootstrap requires the researcher Docker container")
    target = Path("/tmp/researcher-config.toml")
    if os.geteuid() == 0:
        root = Path("/runs")
        root.mkdir(exist_ok=True)
        os.chown(root, 1000, 1000)
        for directory, dirs, files in os.walk(root, followlinks=False):
            for name in dirs + files:
                os.chown(Path(directory) / name, 1000, 1000, follow_symlinks=False)
        # The host's private mount can be mode 0600; expose a private copy to
        # the non-root service without relaxing permissions on the host file.
        if target.is_symlink():
            raise SystemExit("Unexpected symlink for researcher configuration")
        target.write_bytes(Path("/config/config.toml").read_bytes())
        target.chmod(0o600)
        os.chown(target, 1000, 1000)
        os.setgroups([])
        os.setgid(1000)
        os.setuid(1000)
    os.environ["RESEARCHER_CONFIG"] = str(target)
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
