"""Check the full staged Git snapshot for local artifacts and common credentials."""
import os
from pathlib import PurePosixPath
import re
import subprocess
import sys


ARTIFACT = re.compile(
    r"(^|/)(?:\.telar|\.deploy-backup[^/]*|\.runtime|runs|logs|captures)(?:/|$)"
    r"|^(?:analysis/|benchmarks/results/|docs/[^/]*evidence[-/])"
    r"|(?:^|/)(?:config\.toml|[^/]*\.local\.(?:json|toml)|\.env(?:\.[^/]+)?|id_(?:rsa|ed25519)|credentials\.json)$"
    r"|\.(?:settings-backup|p12|pfx|key|pem)$", re.I
)
PATTERNS = {
    # A zero suffix is reserved for synthetic run examples.
    "possible captured run ID": rb"\b[0-9]{8}_[0-9]{6}_(?:[A-Za-z0-9-]+_)?(?!00000000\b)[a-fA-F0-9]{8}\b",
    "private key": rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "provider token": rb"\b(?:sk-(?:proj-|ant-|or-v1-)?[A-Za-z0-9_-]{23,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|xox[baprs]-[A-Za-z0-9-]{20,})",
    "cloud access key": rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "embedded URL credentials": rb"https?://[^\s/:@]+:[^\s/@]+@[\w.-]+",
    "literal credential": rb"""(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|client[_-]?secret|secret)["']?\s*[:=]\s*["'](?=[A-Za-z0-9_+/=-]*[0-9])(?=[A-Za-z0-9_+/=-]*[a-z])[A-Za-z0-9_+/=-]{24,}["']""",
}
RULES = {name: re.compile(pattern) for name, pattern in PATTERNS.items()}


def git(*args):
    return subprocess.check_output(["git", *args])


def main():
    root = os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\n"))
    os.chdir(root)
    entries = git("ls-files", "--stage", "-z").split(b"\0")
    findings = 0
    inspected = 0
    for entry in filter(None, entries):
        fields, raw_path = entry.split(b"\t", 1)
        mode, oid, stage = fields.split()
        path = os.fsdecode(raw_path)
        label = ascii(path)
        inspected += 1
        if stage != b"0":
            print(f"{label}: unresolved merge")
            findings += 1
            continue
        if ARTIFACT.search(path) and PurePosixPath(path).name != ".env.example":
            print(f"{label}: private artifact")
            findings += 1
            continue
        if mode == b"160000":  # Gitlinks point to an independent repository.
            continue
        data = git("cat-file", "blob", os.fsdecode(oid))
        for line_no, line in enumerate(data.split(b"\n"), start=1):
            for name, pattern in RULES.items():
                if pattern.search(line):
                    print(f"{label}:{line_no}: {name}")
                    findings += 1
    print(f"Checked {inspected} Git index entries, {findings} finding(s).")
    return int(findings > 0)


if __name__ == "__main__":
    sys.exit(main())
