"""GraphQL fetchers for public repo history.

Used instead of the REST endpoints because the Actions GITHUB_TOKEN cannot call
several REST endpoints on repos outside the workflow's own repo, and anonymous
REST is refused from GitHub-hosted runners. GraphQL reads of public data work
with any token.
"""
from __future__ import annotations

from dataclasses import dataclass

from .github import GitHub


def _forbidden(e: Exception) -> bool:
    return "FORBIDDEN" in str(e) or "not accessible" in str(e)


def profiles(gh: GitHub, logins: list[str]) -> dict[str, tuple[str | None, str | None]]:
    """login -> (profile location, company) via batched GraphQL lookups; empty on refusal."""
    out: dict[str, tuple[str | None, str | None]] = {}
    logins = sorted(u for u in set(logins) if "[bot]" not in u)
    for i in range(0, len(logins), 100):
        batch = logins[i:i + 100]
        parts = [f'u{j}: repositoryOwner(login: "{login}") {{ ... on User {{ location company }} ... on Organization {{ location orgName: name }} }}'
                 for j, login in enumerate(batch)]
        try:
            data = gh.graphql("query { " + " ".join(parts) + " }")
        except RuntimeError as e:
            if _forbidden(e):
                return out
            raise
        for j, login in enumerate(batch):
            node = data.get(f"u{j}") or {}
            out[login] = (node.get("location"), node.get("company") or node.get("orgName") or (login if "orgName" in node else None))
    return out


@dataclass
class Person:
    login: str
    location: str | None
    # Self-reported profile company for users; the organization's own name when an org is the actor (fork owner).
    company: str | None = None


def _owner_name(repo: str) -> tuple[str, str]:
    owner, name = repo.split("/")
    return owner, name


def stargazers(gh: GitHub, repo: str) -> list[tuple[str, Person]]:
    owner, name = _owner_name(repo)
    q = """
    query($owner:String!, $name:String!, $after:String) {
      repository(owner:$owner, name:$name) {
        stargazers(first:100, after:$after, orderBy:{field:STARRED_AT, direction:ASC}) {
          pageInfo { hasNextPage endCursor }
          edges { starredAt node { login location company } }
        }
      }
    }"""
    out: list[tuple[str, Person]] = []
    after = None
    while True:
        try:
            conn = gh.graphql(q, owner=owner, name=name, after=after)["repository"]["stargazers"]
        except RuntimeError as e:
            if _forbidden(e) and not out:
                return _stargazers_rest(gh, repo)
            raise
        out += [(e["starredAt"], Person(e["node"]["login"], e["node"].get("location"), e["node"].get("company")))
                for e in conn["edges"]]
        if not conn["pageInfo"]["hasNextPage"]:
            return out
        after = conn["pageInfo"]["endCursor"]


def _stargazers_rest(gh: GitHub, repo: str) -> list[tuple[str, Person]]:
    rows = [(s["starred_at"], s["user"]["login"]) for s in
            gh.paginate(f"/repos/{repo}/stargazers", accept="application/vnd.github.star+json") if s.get("user")]
    prof = profiles(gh, [login for _, login in rows])
    return [(ts, Person(login, *prof.get(login, (None, None)))) for ts, login in rows]


def forks(gh: GitHub, repo: str) -> list[tuple[str, Person]]:
    owner, name = _owner_name(repo)
    q = """
    query($owner:String!, $name:String!, $after:String) {
      repository(owner:$owner, name:$name) {
        forks(first:100, after:$after, orderBy:{field:CREATED_AT, direction:ASC}) {
          pageInfo { hasNextPage endCursor }
          nodes { createdAt owner { login ... on User { location company } ... on Organization { location orgName: name } } }
        }
      }
    }"""
    out: list[tuple[str, Person]] = []
    after = None
    while True:
        try:
            conn = gh.graphql(q, owner=owner, name=name, after=after)["repository"]["forks"]
        except RuntimeError as e:
            if _forbidden(e) and not out:
                rows = [(f["created_at"], f["owner"]["login"]) for f in gh.paginate(f"/repos/{repo}/forks", sort="oldest")]
                prof = profiles(gh, [login for _, login in rows])
                return [(ts, Person(login, *prof.get(login, (None, None)))) for ts, login in rows]
            raise
        for n in conn["nodes"]:
            o = n["owner"]
            org = (o.get("orgName") or o["login"]) if "orgName" in o else None
            out.append((n["createdAt"], Person(o["login"], o.get("location"), o.get("company") or org)))
        if not conn["pageInfo"]["hasNextPage"]:
            return out
        after = conn["pageInfo"]["endCursor"]


def releases(gh: GitHub, repo: str) -> list[dict]:
    owner, name = _owner_name(repo)
    q = """
    query($owner:String!, $name:String!, $after:String) {
      repository(owner:$owner, name:$name) {
        releases(first:50, after:$after, orderBy:{field:CREATED_AT, direction:ASC}) {
          pageInfo { hasNextPage endCursor }
          nodes { tagName publishedAt isPrerelease isDraft releaseAssets(first:100) { nodes { downloadCount } } }
        }
      }
    }"""
    out: list[dict] = []
    after = None
    while True:
        conn = gh.graphql(q, owner=owner, name=name, after=after)["repository"]["releases"]
        for n in conn["nodes"]:
            if n["isDraft"] or not n["publishedAt"]:
                continue
            out.append({"tag": n["tagName"], "published_at": n["publishedAt"], "prerelease": n["isPrerelease"],
                        "downloads": sum(a["downloadCount"] for a in n["releaseAssets"]["nodes"])})
        if not conn["pageInfo"]["hasNextPage"]:
            out.sort(key=lambda r: r["published_at"])
            return out
        after = conn["pageInfo"]["endCursor"]


def contributors(gh: GitHub, repo: str) -> list[Person]:
    """Distinct commit authors on the default branch that map to a GitHub account."""
    owner, name = _owner_name(repo)
    q = """
    query($owner:String!, $name:String!, $after:String) {
      repository(owner:$owner, name:$name) {
        defaultBranchRef { target { ... on Commit {
          history(first:100, after:$after) {
            pageInfo { hasNextPage endCursor }
            nodes { author { user { login location company } } }
          } } } }
      }
    }"""
    seen: dict[str, Person] = {}
    after = None
    while True:
        hist = gh.graphql(q, owner=owner, name=name, after=after)["repository"]["defaultBranchRef"]["target"]["history"]
        for n in hist["nodes"]:
            u = (n.get("author") or {}).get("user")
            if u and u["login"] not in seen:
                seen[u["login"]] = Person(u["login"], u.get("location"), u.get("company"))
        if not hist["pageInfo"]["hasNextPage"]:
            return list(seen.values())
        after = hist["pageInfo"]["endCursor"]
