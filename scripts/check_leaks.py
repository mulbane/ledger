#!/usr/bin/env python3
"""Fail if any tracked file contains a denied term.

The deny-list lives outside the repository: a file named by LEDGER_DENYLIST_FILE, or the
newline-separated terms in LEDGER_DENYLIST (for a CI secret). One term per line; blank lines and
lines starting with "#" are ignored. Matching is case-insensitive, and a term that starts (or
ends) with a letter or digit must not be glued to another letter or digit on that side, so a
short term like "ab-" matches "AB-12" or "feature/ab-12" but not "crab-cake".

Findings are printed as `path:line: denied term #N` (N is the term's position among the terms):
the term itself is never printed, so the output is safe to show in a public CI log.

Exit codes: 0 clean, 1 denied terms found, 2 no deny-list given.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path


def load_terms() -> list[str] | None:
    path = os.environ.get("LEDGER_DENYLIST_FILE", "").strip()
    if path:
        text = Path(path).expanduser().read_text(encoding="utf-8")
    elif os.environ.get("LEDGER_DENYLIST", "").strip():
        text = os.environ["LEDGER_DENYLIST"]
    else:
        return None
    terms = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            terms.append(line.lower())
    return terms


def pattern(term: str) -> re.Pattern:
    left = r"(?<![a-z0-9])" if term[:1].isalnum() else ""
    right = r"(?![a-z0-9])" if term[-1:].isalnum() else ""
    return re.compile(left + re.escape(term) + right)


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout.decode(
        "utf-8", "replace"
    )
    return [f for f in out.split("\0") if f]


def main() -> int:
    terms = load_terms()
    if terms is None:
        print("No deny-list: set LEDGER_DENYLIST_FILE or LEDGER_DENYLIST.", file=sys.stderr)
        return 2
    hits = 0
    files = tracked_files()
    patterns = [pattern(term) for term in terms]
    for name in files:
        path = Path(name)
        if not path.is_file():
            continue
        try:
            text = path.read_bytes().decode("utf-8", "replace").lower()
        except OSError:
            continue
        lowered_name = name.lower()
        for n, rx in enumerate(patterns, 1):
            if rx.search(lowered_name):
                print(f"{name}:0: denied term #{n} (in the file name)")
                hits += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            for n, rx in enumerate(patterns, 1):
                if rx.search(line):
                    print(f"{name}:{lineno}: denied term #{n}")
                    hits += 1
    if hits:
        print(f"{hits} finding(s) in {len(files)} tracked files.")
        return 1
    print(f"No denied terms in {len(files)} tracked files ({len(terms)} terms checked).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
