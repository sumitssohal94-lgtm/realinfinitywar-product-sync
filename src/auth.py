"""AliExpress access token: first-time exchange, and automatic refresh.

Tokens are stored as GitHub repository secrets, written with the gh CLI
using the GH_PAT secret (a token allowed to edit this repo's secrets).

  python -m src.auth url               print the authorization link
  python -m src.auth exchange CODE     swap the one-time code for tokens
"""
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

from .aliexpress import AliExpress
from .util import env

CALLBACK = "https://realinfinitywar.com/"
REFRESH_WITHIN_DAYS = 10


def _when(ms):
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%d") if ms else "unknown"


def _save(name, value, secret=True):
    repo = env("GITHUB_REPOSITORY")
    if not os.environ.get("GH_TOKEN"):
        raise RuntimeError("Missing GH_PAT secret, so the new AliExpress token can't be saved.")
    if secret:
        cmd = ["gh", "secret", "set", name, "--repo", repo]
        subprocess.run(cmd, input=value, text=True, check=True, capture_output=True)
    else:
        subprocess.run(["gh", "variable", "set", name, "--repo", repo, "--body", value],
                       text=True, check=True, capture_output=True)


def _store_tokens(resp):
    access, refresh = resp.get("access_token"), resp.get("refresh_token")
    if not access:
        raise RuntimeError(f"AliExpress returned no token: {resp.get('code')} {resp.get('message')}")
    print(f"::add-mask::{access}")
    if refresh:
        print(f"::add-mask::{refresh}")
    now = int(time.time() * 1000)
    access_exp = int(resp.get("expire_time") or now + int(resp.get("expires_in") or 0) * 1000)
    refresh_exp = int(resp.get("refresh_token_valid_time") or now + int(resp.get("refresh_expires_in") or 0) * 1000)
    _save("AE_ACCESS_TOKEN", access)
    if refresh:
        _save("AE_REFRESH_TOKEN", refresh)
    _save("AE_ACCESS_EXPIRES_AT", str(access_exp), secret=False)
    _save("AE_REFRESH_EXPIRES_AT", str(refresh_exp), secret=False)
    print(f"Saved. Access works until {_when(access_exp)}; renewal possible until {_when(refresh_exp)}.")
    return access


def authorize_url():
    return ("https://api-sg.aliexpress.com/oauth/authorize?response_type=code&force_auth=true"
            f"&redirect_uri={CALLBACK}&client_id={env('AE_APP_KEY')}")


def exchange(code):
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"))
    return _store_tokens(ae.system_call("/auth/token/create", code=code.strip()))


def ensure_token():
    """Return a working access token, renewing it first if it's close to expiry."""
    token = env("AE_ACCESS_TOKEN", required=False)
    if not token:
        raise RuntimeError("No AliExpress access token yet. Run the 'Connect AliExpress' workflow first.")
    expires = int(os.environ.get("AE_ACCESS_EXPIRES_AT") or 0)
    days_left = (expires - time.time() * 1000) / 86_400_000 if expires else None
    if days_left is None or days_left > REFRESH_WITHIN_DAYS:
        return token
    refresh = env("AE_REFRESH_TOKEN", required=False)
    if not refresh or not os.environ.get("GH_TOKEN"):
        print(f"WARNING: AliExpress token expires in {days_left:.0f} days and can't renew automatically.")
        return token
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"))
    try:
        return _store_tokens(ae.system_call("/auth/token/refresh", refresh_token=refresh))
    except Exception as e:
        print(f"WARNING: token renewal failed ({e}). Run 'Connect AliExpress' again soon.")
        return token


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "url":
        print(authorize_url())
    elif len(sys.argv) >= 3 and sys.argv[1] == "exchange":
        exchange(sys.argv[2])
    else:
        print(__doc__)
        sys.exit(1)
