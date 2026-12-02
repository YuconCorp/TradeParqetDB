"""Parqet Connect: OAuth 2.0 + PKCE, alleen scope portfolio:read (nooit schrijven).
Endpoints volgens de OpenAPI-spec: GET /portfolios, GET /portfolios/{id}/activities (cursor-paginatie)."""
import base64, hashlib, secrets, time, urllib.parse
import pandas as pd
import requests

ISSUER = "https://connect.parqet.com"
SCOPE = "portfolio:read"
# Alleen de goedgekeurde lijst uit wealth_agent.CFG; andere posities worden overgeslagen en gemeld.
ISIN_TO_TICKER = {
    "IE00BK5BQT80": "VWCE", "US5949181045": "MSFT", "NL0010273215": "ASML",
    "US67066G1040": "NVDA", "US0378331005": "AAPL", "US0231351067": "AMZN",
}
CRYPTO = {"BTC", "ETH"}


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def new_login(client_id, redirect_uri):
    """Geeft (authorize_url, state, code_verifier). Bewaar verifier server-side onder `state`."""
    verifier, state = _b64(secrets.token_bytes(48)), _b64(secrets.token_bytes(16))
    q = dict(client_id=client_id, redirect_uri=redirect_uri, response_type="code", scope=SCOPE,
             code_challenge=_b64(hashlib.sha256(verifier.encode()).digest()),
             code_challenge_method="S256", state=state)
    return f"{ISSUER}/oauth2/authorize?{urllib.parse.urlencode(q)}", state, verifier


def _stamp(tok):
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 30
    return tok


def exchange(code, verifier, client_id, redirect_uri):
    r = requests.post(f"{ISSUER}/oauth2/token", timeout=20, data=dict(
        grant_type="authorization_code", code=code, redirect_uri=redirect_uri,
        client_id=client_id, code_verifier=verifier))
    r.raise_for_status()
    return _stamp(r.json())


class Parqet:
    def __init__(self, tok, client_id, on_refresh=lambda t: None):
        self.tok, self.cid, self.on_refresh = tok, client_id, on_refresh

    def _fresh(self):
        if time.time() > self.tok["expires_at"] and self.tok.get("refresh_token"):
            r = requests.post(f"{ISSUER}/oauth2/token", timeout=20, data=dict(
                grant_type="refresh_token", refresh_token=self.tok["refresh_token"], client_id=self.cid))
            r.raise_for_status()
            new = _stamp(r.json())
            new.setdefault("refresh_token", self.tok["refresh_token"])
            self.tok = new
            self.on_refresh(new)

    def get(self, path, **params):
        self._fresh()
        r = requests.get(ISSUER + path, params=params, timeout=30,
                         headers={"Authorization": f"Bearer {self.tok['access_token']}"})
        r.raise_for_status()
        return r.json()

    def portfolios(self):
        d = self.get("/portfolios")
        items = d.get("items", d.get("portfolios", [])) if isinstance(d, dict) else d
        return [{"id": p.get("id") or p.get("_id"), "name": p.get("name", "?")} for p in items]

    def activities(self, portfolio_id):
        out, cursor = [], None
        while True:
            p = dict(limit=500, activityType=["buy", "sell"])
            if cursor: p["cursor"] = cursor
            d = self.get(f"/portfolios/{portfolio_id}/activities", **p)
            out += d.get("activities", [])
            cursor = d.get("cursor")
            if not cursor or not d.get("activities"): return out


def activities_to_tx(acts):
    """-> (DataFrame date,ticker,qty,price_eur,fee_eur ; lijst overgeslagen posities).
    Aanname: portefeuillevaluta is EUR (`amount` is in portefeuillevaluta)."""
    rows, skipped = [], set()
    for a in acts:
        asset = a.get("asset", {})
        t = ISIN_TO_TICKER.get(asset.get("isin")) if asset.get("assetIdentifierType") == "isin" else (
            asset.get("symbol") if asset.get("symbol") in CRYPTO else None)
        if not t:
            skipped.add(asset.get("isin") or asset.get("symbol") or asset.get("assetIdentifierType", "?"))
            continue
        sh = float(a["shares"]) * (1 if a["type"] == "buy" else -1)
        rows.append(dict(date=pd.to_datetime(a["datetime"]).tz_localize(None).normalize(), ticker=t, qty=sh,
                         price_eur=abs(float(a["amount"])) / abs(sh), fee_eur=float(a.get("fee") or 0)))
    cols = ["date", "ticker", "qty", "price_eur", "fee_eur"]
    return pd.DataFrame(rows, columns=cols).sort_values("date"), sorted(skipped)
