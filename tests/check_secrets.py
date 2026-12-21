"""Check tracked files and added PR lines for common secret formats without printing values."""
import argparse
import os
from pathlib import Path
import re
import subprocess

EXAMPLES = {".env.example", "deploy/staging.env.example"}
PATTERNS = (
    ("private key", re.compile(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")),
    ("Anthropic key", re.compile(rb"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("live API key", re.compile(rb"sk_live_[A-Za-z0-9]{20,}|sk-live-[A-Za-z0-9_-]{20,}")),
    ("AWS access key", re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("Telegram bot token", re.compile(rb"(?<![0-9])[0-9]{8,10}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
)


def findings(name, data):
    """Return only locations and types. Never return matching values."""
    parts = Path(name).parts
    basename = parts[-1] if parts else ""
    if name not in EXAMPLES and (basename == ".env" or basename.startswith(".env.")):
        yield (name, 0, "environment file")
    if b"\0" in data:
        return
    for number, line in enumerate(data.splitlines(), 1):
        for kind, pattern in PATTERNS:
            if pattern.search(line):
                yield (name, number, kind)


def git(*args):
    return subprocess.check_output(["git", *args])


def scan(base=None):
    for raw in git("ls-files", "-z").split(b"\0"):
        if not raw:
            continue
        name = os.fsdecode(raw)
        path = Path(name)
        data = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
        yield from findings(name, data)
    if base:
        if not re.fullmatch(r"[0-9a-fA-F]{40}", base):
            raise ValueError("Expected a full base commit SHA")
        diff = git("diff", "--no-ext-diff", "--unified=0", base + "...HEAD", "--")
        for number, line in enumerate(diff.splitlines(), 1):
            if line.startswith(b"+") and not line.startswith(b"+++"):
                for kind, pattern in PATTERNS:
                    if pattern.search(line[1:]):
                        yield ("PR diff", number, kind)


def format_finding(finding):
    name, number, kind = finding
    return f"{ascii(name)}:{number}: {kind}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=None, help="PR base commit SHA")
    args = parser.parse_args()
    hits = list(scan(args.base))
    for finding in hits:
        print(format_finding(finding))
    if hits:
        raise SystemExit(1)
    print("Secret guard passed")


if __name__ == "__main__":
    main()
