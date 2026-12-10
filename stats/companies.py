"""Which organizations do the people who star, fork and contribute work for?

GitHub profiles carry a free-text, self-reported ``company``. When an organization
account forks the repo, the org itself counts as the company. Strings are normalised
(``@acme``, ``Acme, Inc.`` and ``ACME`` group together) and aggregated to
data/<project>/companies.csv. Only counts per company are written; no logins.

The profile shows where someone works now, not when they starred.
"""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict

from .config import Project

JUNK = {
    "", "none", "n/a", "na", "null", "nil", "-", "--", "self", "self-employed", "self employed", "freelance",
    "freelancer", "independent", "student", "unemployed", "home", "personal", "private", "me", "myself",
    "nothing", "no", "open source", "opensource", "github", "looking for job", "looking for work", "retired",
}
_SUFFIX = re.compile(r"[\s,.]+(inc|llc|ltd|limited|gmbh|ag|sa|sas|srl|bv|b\.v|corp|corporation|co|company|plc|pty|oy|ab|as)\.?$", re.I)


def _clean(raw: str | None) -> str:
    """Primary org name from a profile company string, original case, legal suffixes dropped."""
    if not raw:
        return ""
    s = re.sub(r"\s+", " ", raw.strip())
    # A website instead of a name: use its domain ("https://www.acme.io/about" -> "acme.io").
    url = re.match(r"^(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?:[/:?#]\S*)?$", s, re.I)
    if url and (s.lower().startswith(("http", "www.")) or " " not in s):
        s = url.group(1)
    # "@acme @other" or "Acme / Other": the first named org is the primary one.
    s = re.split(r"\s*(?:[|/;]|,\s*@|\s@)\s*", s)[0]
    s = s.lstrip("@").strip(" ,.;-")
    while True:
        t = _SUFFIX.sub("", s).strip(" ,.")
        if t == s:
            break
        s = t
    return s


def norm_company(raw: str | None) -> str:
    """Grouping key for a profile company string; '' when it does not name an organization."""
    key = _clean(raw).lower()
    if key in JUNK or len(key) < 2:
        return ""
    return key


def write_companies(p: Project, companies: dict[str, str], stars: set[str], forks: set[str], contribs: set[str]) -> int:
    """companies: login -> raw profile company. Writes companies.csv; returns distinct companies."""
    display: dict[str, Counter] = defaultdict(Counter)
    counts: dict[str, Counter] = defaultdict(Counter)
    for login, raw in companies.items():
        key = norm_company(raw)
        if not key:
            continue
        display[key][_clean(raw)] += 1
        c = counts[key]
        c["people"] += 1
        c["stargazers"] += login in stars
        c["forkers"] += login in forks
        c["contributors"] += login in contribs
    rows = sorted(counts.items(), key=lambda kv: (-kv[1]["people"], -kv[1]["contributors"], kv[0]))
    p.data_dir.mkdir(parents=True, exist_ok=True)
    with (p.data_dir / "companies.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["company", "people", "stargazers", "forkers", "contributors"])
        for key, c in rows:
            # Most used spelling; on ties prefer normal capitalisation ("Google" over "google" / "GOOGLE").
            name = max(display[key].items(), key=lambda kv: (kv[1], kv[0] != kv[0].lower() and kv[0] != kv[0].upper()))[0]
            w.writerow([name, c["people"], c["stargazers"], c["forkers"], c["contributors"]])
    return len(rows)
