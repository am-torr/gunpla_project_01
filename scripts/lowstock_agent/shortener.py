"""Link shortening: own YOURLS -> TinyURL -> raw affiliate URL.

YOURLS (go.ugfinds.online) is the owner's shortener and comes first. A YOURLS link
is used only after it has been opened through its public address and redirects to
the right page, so a stopped container or tunnel can never put a dead link in a post.

Best-effort: every step swallows errors and falls through. Returns the original
affiliate URL if shortening is disabled or all providers fail.
"""
from typing import Optional
from urllib.parse import unquote, urlsplit

import httpx

from .config import settings


def _yourls_api_url() -> str:
    if settings.YOURLS_API_URL:
        return settings.YOURLS_API_URL
    return f"{settings.YOURLS_DOMAIN_URL.rstrip('/')}/yourls-api.php"


async def _yourls(client: httpx.AsyncClient, long_url: str) -> Optional[str]:
    """Return a verified public YOURLS link, or None to fall through."""
    if not settings.YOURLS_DOMAIN_URL or not settings.YOURLS_SIGNATURE:
        return None

    # The signature goes in the body, not the query string, so it stays out of access logs.
    r = await client.post(
        _yourls_api_url(),
        data={
            "signature": settings.YOURLS_SIGNATURE,
            "action": "shorturl",
            "format": "json",
            "url": long_url,
        },
    )
    # An already shortened URL comes back as HTTP 400 (error:url) WITH its short link.
    link = r.json().get("shorturl")
    if not link:
        print(f"  WARN shorten/yourls: no short link returned (HTTP {r.status_code})")
        return None
    if urlsplit(link).netloc != urlsplit(settings.YOURLS_DOMAIN_URL).netloc:
        print("  WARN shorten/yourls: short link is not on the configured domain")
        return None

    check = await client.get(link, follow_redirects=False)
    target = check.headers.get("location", "")
    if check.status_code not in (301, 302) or unquote(target) != unquote(long_url):
        print(f"  WARN shorten/yourls: link does not open publicly (HTTP {check.status_code})")
        return None
    return link


async def _tinyurl(client: httpx.AsyncClient, long_url: str) -> Optional[str]:
    r = await client.get("https://tinyurl.com/api-create.php", params={"url": long_url})
    if r.status_code == 200 and r.text.strip().startswith("http"):
        return r.text.strip()
    return None


async def shorten(affiliate_url: str) -> str:
    if not settings.ENABLE_SHORTENER or not affiliate_url:
        return affiliate_url

    async with httpx.AsyncClient(timeout=15.0) as client:
        for name, provider in (("yourls", _yourls), ("tinyurl", _tinyurl)):
            try:
                link = await provider(client, affiliate_url)
                if link:
                    return link
            except Exception as exc:
                # Type only: exception text can carry request details.
                print(f"  WARN shorten/{name}: {type(exc).__name__}")

    return affiliate_url
