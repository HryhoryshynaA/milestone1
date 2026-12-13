import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
import auth


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--profile", choices=sorted(auth.PROFILES))
    p.add_argument("--scopes", help="comma separated, overrides the profile")
    p.add_argument("--tables", default="*", help="comma separated table names, or *")
    p.add_argument("--sub")
    p.add_argument("--ttl", type=int, default=28800, help="lifetime in seconds")
    p.add_argument("--rps", type=float, help="requests per second this token may use (rate limit quota)")
    p.add_argument("--burst", type=int, help="requests this token may send at once (default: one second of rps)")
    a = p.parse_args()
    secret = os.environ.get("AUTH_SECRET", "")
    if not secret:
        sys.exit("AUTH_SECRET is not set")
    if a.scopes:
        scopes = [s.strip() for s in a.scopes.split(",") if s.strip()]
    elif a.profile:
        scopes = auth.PROFILES[a.profile]
    else:
        sys.exit("give --profile or --scopes")
    tables = [t.strip() for t in a.tables.split(",") if t.strip()]
    sub = a.sub or a.profile or "custom"
    print(auth.issue(secret, sub, scopes, tables, a.ttl, rps=a.rps, burst=a.burst))


main()
