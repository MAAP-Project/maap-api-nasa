#!/usr/bin/env python3
"""One-time report: cross-reference MAAP's pending members against Keycloak to
separate CAS-era signups (no Keycloak account -> candidates to Decline) from
Keycloak-era signups (have a Keycloak account -> to be reviewed).

Read-only: nothing is written to MAAP or Keycloak.

How it decides
  * Keycloak usernames are the Earthdata Login uid (edl IdP "username" mapper),
    and MAAP member usernames are the JWT preferred_username, i.e. the same uid.
    So a pending member is matched to Keycloak by username (case-insensitive),
    falling back to email.
  * Matched     -> REVIEW  (has a Keycloak account)
  * Not matched -> DECLINE (no Keycloak account)
  The "note" column flags unmatched members created after the Keycloak
  cutover (commit 42451f8, 2026-07-20; override with --cutover) purely as
  information — it does not change the recommendation.

Inputs (env vars, same names the Console BFF uses for Keycloak)
  MAAP_API_URL                  default https://api.maap-project.org/api
  MAAP_PAT                      an admin's MAAP personal access token (X-MAAP-API-Key)
  KEYCLOAK_URL                  e.g. https://auth.openveda.cloud
  KEYCLOAK_REALM                e.g. maap
  KEYCLOAK_ADMIN_CLIENT_ID      e.g. maap-console-admin (needs view-users)
  KEYCLOAK_ADMIN_CLIENT_SECRET

Usage (the CSV goes to stdout, the summary to stderr)
  python3 scripts/classify_pending_members.py > pending_members_classified.csv
  python3 scripts/classify_pending_members.py --members-stdin < members.json > out.csv   # skip the API call

The script takes no file paths: the report is written to stdout and a members
dump is read from stdin, so the shell, not the script, decides which files are
touched.
"""
import argparse
import csv
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

DEFAULT_CUTOVER = "2026-07-20"
REGISTRATION_ATTRS = ("institution", "project", "sponsor", "funding", "additional_details")


def _get_json(url, headers=None, data=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------- MAAP API --
def fetch_members(api_url, pat):
    """All members via GET /members (admin PAT)."""
    return _get_json(api_url.rstrip("/") + "/members", headers={"X-MAAP-API-Key": pat})


def parse_member_date(s):
    """GET /members formats creation_date as m/d/Y."""
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
    return None


# ---------------------------------------------------------------- Keycloak --
def keycloak_token(base, realm, client_id, client_secret):
    data = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode()
    tok = _get_json(f"{base}/realms/{realm}/protocol/openid-connect/token",
                    headers={"Content-Type": "application/x-www-form-urlencoded"}, data=data)
    return tok["access_token"]


def keycloak_users(base, realm, token, page_size=200):
    """Every user in the realm (full representation, so attributes are included)."""
    users, first = [], 0
    while True:
        page = _get_json(
            f"{base}/admin/realms/{realm}/users?first={first}&max={page_size}&briefRepresentation=false",
            headers={"Authorization": f"Bearer {token}"})
        users.extend(page)
        if len(page) < page_size:
            return users
        first += page_size


def index_keycloak(users):
    by_username, by_email = {}, {}
    for u in users:
        if u.get("username"):
            by_username[u["username"].lower()] = u
        if u.get("email"):
            by_email.setdefault(u["email"].lower(), u)
    return by_username, by_email


def kc_date(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ms else ""


# ---------------------------------------------------------------- classify --
def is_pending(member):
    return (member.get("status") or "pending") == "pending"


def match_keycloak(member, by_username, by_email):
    """The member's Keycloak user and how it was matched, or (None, "")."""
    uname = (member.get("username") or "").lower()
    email = (member.get("email") or "").lower()
    if uname and uname in by_username:
        return by_username[uname], "username"
    if email and email in by_email:
        return by_email[email], "email"
    return None, ""


def recommend(how, created, cutover):
    """(recommendation, reason, note) for a member matched by `how` ("" = no match)."""
    if how:
        return "REVIEW", "has a Keycloak account (matched by %s)" % how, ""
    if not created:
        note = "unparseable creation date"
    elif created >= cutover:
        note = "member created after the Keycloak cutover"
    else:
        note = ""
    return "DECLINE", "no Keycloak account", note


def keycloak_columns(kc, how):
    """The Keycloak half of a report row; blank where there is no match."""
    found = kc is not None
    kc = kc or {}
    attrs = kc.get("attributes") or {}
    return {
        "in_keycloak": "yes" if found else "no",
        "kc_match": how,
        "kc_username": kc.get("username", ""),
        "kc_email": kc.get("email", ""),
        "kc_created": kc_date(kc.get("createdTimestamp")),
        "kc_enabled": str(bool(kc.get("enabled"))).lower() if found else "",
        "kc_email_verified": str(bool(kc.get("emailVerified"))).lower() if found else "",
        **{"kc_" + a: " | ".join(attrs.get(a, [])) for a in REGISTRATION_ATTRS},
    }


def classify(members, by_username, by_email, cutover):
    rows = []
    for m in members:
        if not is_pending(m):
            continue
        kc, how = match_keycloak(m, by_username, by_email)
        created = parse_member_date(m.get("creation_date") or "")
        rec, reason, note = recommend(how, created, cutover)
        rows.append({
            "recommendation": rec,
            "reason": reason,
            "note": note,
            "username": m.get("username"),
            "email": m.get("email"),
            "first_name": m.get("first_name"),
            "last_name": m.get("last_name"),
            "member_created": created.strftime("%Y-%m-%d") if created else m.get("creation_date"),
            **keycloak_columns(kc, how),
        })
    order = {"DECLINE": 0, "REVIEW": 1}
    rows.sort(key=lambda r: (order[r["recommendation"]], r["username"] or ""))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--members-stdin", action="store_true",
                    help="read members from a GET /members dump on stdin instead of calling the API")
    ap.add_argument("--cutover", default=DEFAULT_CUTOVER, help="Keycloak cutover date, YYYY-MM-DD")
    args = ap.parse_args()

    cutover = datetime.strptime(args.cutover, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    env = os.environ.get

    if args.members_stdin:
        members = json.load(sys.stdin)
    else:
        pat = env("MAAP_PAT")
        if not pat:
            sys.exit("MAAP_PAT (admin personal access token) is required, or pass --members-stdin")
        members = fetch_members(env("MAAP_API_URL", "https://api.maap-project.org/api"), pat)

    kc_base = (env("KEYCLOAK_URL") or "").rstrip("/")
    realm, cid, secret = env("KEYCLOAK_REALM"), env("KEYCLOAK_ADMIN_CLIENT_ID"), env("KEYCLOAK_ADMIN_CLIENT_SECRET")
    if not all((kc_base, realm, cid, secret)):
        sys.exit("KEYCLOAK_URL, KEYCLOAK_REALM, KEYCLOAK_ADMIN_CLIENT_ID and KEYCLOAK_ADMIN_CLIENT_SECRET are required")
    users = keycloak_users(kc_base, realm, keycloak_token(kc_base, realm, cid, secret))
    by_username, by_email = index_keycloak(users)

    rows = classify(members, by_username, by_email, cutover)

    if rows:
        w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
        sys.stdout.flush()

    pending = sum(1 for m in members if is_pending(m))
    counts = {k: sum(1 for r in rows if r["recommendation"] == k) for k in ("DECLINE", "REVIEW")}
    after = sum(1 for r in rows if r["note"].startswith("member created after"))
    print(f"members: {len(members)} total, {pending} pending; keycloak users: {len(users)}", file=sys.stderr)
    print(f"DECLINE (no Keycloak account): {counts['DECLINE']}  (of which created after the "
          f"{args.cutover} cutover: {after})", file=sys.stderr)
    print(f"REVIEW  (Keycloak account):    {counts['REVIEW']}", file=sys.stderr)


if __name__ == "__main__":
    main()
