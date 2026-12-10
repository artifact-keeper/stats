"""Requests by country for hosts behind Cloudflare, e.g. the install script host.

``curl -fsSL https://get.artifactkeeper.com | bash`` is the documented install path,
so requests to that host, by the visitor's country, are the closest thing to
"installs by region" that exists. Cloudflare keeps this per-request data for a
few days only, so it is snapshotted daily into data/<project>/cf_<host>.csv.

The same requests are also grouped by the client's network (ASN), e.g. "AMAZON-02"
or "SIEMENS-AG", into cf_<host>_asn.csv and cf_zone_asn.csv. Enterprises that run
their own network show up by name; home ISPs and clouds do not identify anyone.
Only per-network counts are stored, never IPs. This uses a separate query, so a
plan without ASN fields loses only the ASN files.

Needs CLOUDFLARE_API_TOKEN (Zone > Analytics > Read) and CLOUDFLARE_ZONE_ID.
Skipped silently when either is missing.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path

from .config import Project

CF_GRAPHQL = "https://api.cloudflare.com/client/v4/graphql"

QUERY = """
query($zone: String!, $start: Date!, $end: Date!, $host: String!) {
  viewer {
    zones(filter: {zoneTag: $zone}) {
      zoneAll: httpRequestsAdaptiveGroups(
        limit: 10000,
        filter: {date_geq: $start, date_leq: $end, requestSource: "eyeball"}
      ) {
        count
        dimensions { date clientCountryName }
      }
      byHost: httpRequestsAdaptiveGroups(
        limit: 10000,
        filter: {date_geq: $start, date_leq: $end, clientRequestHTTPHost: $host, requestSource: "eyeball",
                 edgeResponseStatus_in: [200, 301, 302, 307, 308]}
      ) {
        count
        dimensions { date clientCountryName }
      }
    }
  }
}
"""


ASN_QUERY = """
query($zone: String!, $start: Date!, $end: Date!, $host: String!) {
  viewer {
    zones(filter: {zoneTag: $zone}) {
      zoneAsn: httpRequestsAdaptiveGroups(
        limit: 10000,
        filter: {date_geq: $start, date_leq: $end, requestSource: "eyeball"}
      ) {
        count
        dimensions { date clientAsn clientASNDescription }
      }
      hostAsn: httpRequestsAdaptiveGroups(
        limit: 10000,
        filter: {date_geq: $start, date_leq: $end, clientRequestHTTPHost: $host, requestSource: "eyeball",
                 edgeResponseStatus_in: [200, 301, 302, 307, 308]}
      ) {
        count
        dimensions { date clientAsn clientASNDescription }
      }
    }
  }
}
"""


def _post(token: str, query: str, variables: dict) -> dict:
    body = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request(CF_GRAPHQL, data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                          "User-Agent": "ak-stats"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.load(resp)
    if data.get("errors"):
        raise RuntimeError(data["errors"])
    return data


def _read_asn(path: Path) -> dict[tuple[str, str], tuple[str, int]]:
    out: dict[tuple[str, str], tuple[str, int]] = {}
    if path.exists():
        with path.open(newline="") as fh:
            for r in csv.DictReader(fh):
                out[(r["date"], r["asn"])] = (r["org"], int(r["requests"]))
    return out


def _upsert_asn(path: Path, rows: list[dict], start: str, end: str) -> None:
    """Replace the [start, end) window in an ASN CSV (date, asn, org, requests) with fresh rows."""
    data = {k: v for k, v in _read_asn(path).items() if not (start <= k[0] < end)}
    for row in rows:
        dims = row["dimensions"]
        d, asn = dims["date"], str(dims.get("clientAsn") or "0")
        if d >= end:
            continue
        org, n = data.get((d, asn), (dims.get("clientASNDescription") or "", 0))
        data[(d, asn)] = (org, n + int(row["count"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "asn", "org", "requests"])
        for (d, asn), (org, n) in sorted(data.items(), key=lambda kv: (kv[0][0], -kv[1][1], kv[0][1])):
            w.writerow([d, asn, org, n])


def _collect_asn(p: Project, token: str, variables: dict, host: str) -> None:
    try:
        z = _post(token, ASN_QUERY, variables)["data"]["viewer"]["zones"]
    except Exception as e:  # noqa: BLE001
        print(f"  warning: cloudflare ASN skipped: {str(e)[:200]}", file=sys.stderr)
        return
    if not z:
        return
    start, end = variables["start"], variables["end"]
    _upsert_asn(p.data_dir / f"cf_{host.replace('.', '_')}_asn.csv", z[0]["hostAsn"], start, end)
    _upsert_asn(p.data_dir / "cf_zone_asn.csv", z[0]["zoneAsn"], start, end)


def _read(path: Path) -> dict[tuple[str, str], int]:
    out: dict[tuple[str, str], int] = {}
    if path.exists():
        with path.open(newline="") as fh:
            for r in csv.DictReader(fh):
                out[(r["date"], r["country"])] = int(r["requests"])
    return out


def _write(path: Path, data: dict[tuple[str, str], int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "country", "requests"])
        for (d, c), n in sorted(data.items()):
            w.writerow([d, c, n])


def collect_cloudflare(p: Project, hosts: list[str], days: int = 7) -> dict[str, int]:
    token = os.environ.get("CLOUDFLARE_API_TOKEN")
    zone = os.environ.get("CLOUDFLARE_ZONE_ID")
    if not token or not zone or not hosts:
        return {}
    end = dt.date.today()
    start = end - dt.timedelta(days=days)
    totals: dict[str, int] = {}
    for host in hosts:
        variables = {"zone": zone, "start": start.isoformat(), "end": end.isoformat(), "host": host}
        data = _post(token, QUERY, variables)
        zones = data["data"]["viewer"]["zones"]
        if not zones:
            continue
        z = zones[0]
        path = p.data_dir / f"cf_{host.replace('.', '_')}.csv"
        existing = _read(path)
        # Drop the partial current day, then upsert the window.
        for (d, c) in list(existing):
            if start.isoformat() <= d < end.isoformat():
                existing.pop((d, c))
        for row in z["byHost"]:
            d, c = row["dimensions"]["date"], row["dimensions"]["clientCountryName"] or "??"
            if d >= end.isoformat():
                continue
            existing[(d, c)] = existing.get((d, c), 0) + int(row["count"])
        _write(path, existing)
        totals[host] = sum(existing.values())

        # Whole-zone daily totals (site traffic) as a plain snapshot too.
        zpath = p.data_dir / "cf_zone_daily.csv"
        zdata = _read(zpath)
        for (d, c) in list(zdata):
            if start.isoformat() <= d < end.isoformat():
                zdata.pop((d, c))
        for row in z["zoneAll"]:
            d, c = row["dimensions"]["date"], row["dimensions"]["clientCountryName"] or "??"
            if d >= end.isoformat():
                continue
            zdata[(d, c)] = zdata.get((d, c), 0) + int(row["count"])
        _write(zpath, zdata)
        write_web_countries(p, zdata)
        _collect_asn(p, token, variables, host)
    return totals


def write_web_countries(p: Project, zdata: dict[tuple[str, str], int], days: int = 28) -> None:
    """Aggregate the last `days` complete days of zone requests by country for charts and the globe."""
    today = dt.date.today().isoformat()
    cutoff = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    by_country: dict[str, int] = {}
    dates = set()
    for (d, c), n in zdata.items():
        if cutoff < d < today and c:
            by_country[c] = by_country.get(c, 0) + n
            dates.add(d)
    out = {
        "source": "Cloudflare zone analytics, client requests by country (excludes Worker subrequests)",
        "days": len(dates),
        "start": min(dates) if dates else None,
        "end": max(dates) if dates else None,
        "total": sum(by_country.values()),
        "countries": [{"code": c, "requests": n} for c, n in sorted(by_country.items(), key=lambda kv: -kv[1])],
    }
    (p.data_dir / "web_countries.json").write_text(json.dumps(out, indent=1) + "\n")
