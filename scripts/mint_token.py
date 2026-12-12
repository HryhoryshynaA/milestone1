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
    print(auth.issue(secret, sub, scopes, tables, a.ttl))


main()
