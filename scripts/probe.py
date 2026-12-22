"""Check a public Domesly deployment without credentials or calendar writes."""

import argparse
import re
import time

import httpx

PUBLIC = "https://domesly.vercel.app"
CANONICAL = "https://dual-interface-agentic-service-api-mcp-domesly.vercel.app"
SCENARIO = {
    "mode": "simulated",
    "verified": True,
    "webhook": {"tampered": 401, "accepted": 202, "duplicate": 200},
    "partner_http": [401, 429, 503, 503, 200],
    "token_grants": 2,
    "retry_after_respected": True,
    "before_redrive": "dead",
    "after_redrive": "delivered",
    "delivered_events": 1,
}


class ProbeError(Exception):
    pass


def verify(client: httpx.Client, expected: str | None = None) -> None:
    def check(condition: bool, path: str) -> None:
        if not condition:
            raise ProbeError(f"{path} returned unexpected content")

    def get(path: str, status: int = 200, accept: str = "*/*") -> httpx.Response:
        reply = client.get(path, headers={"Accept": accept})
        if reply.status_code == 503 and path.endswith("/health/ready"):
            print(f"RETRY {path} returned 503")
            time.sleep(3)
            reply = client.get(path)
        if reply.status_code != status:
            raise ProbeError(f"{path} expected HTTP {status}, got {reply.status_code}")
        return reply

    root = get("/", accept="application/json").json()
    check(root["app"] == "/app/" and root["mcp"] == "/mcp", "/")
    if expected:
        check(root["version"] == expected, "Deployment version")
    check(get("/", 307, "text/html").headers.get("location") == "/app/", "Browser redirect")
    index = get("/app/")
    check("no-store" in index.headers.get("cache-control", ""), "HTML cache policy")
    page = index.text
    for ext, mime in [("js", "javascript"), ("css", "text/css")]:
        assets = re.findall(rf'"(/app/assets/[\w.-]+\.{ext})"', page)
        if not assets:
            raise ProbeError(f"Missing {ext} bundle reference")
        for path in assets:
            asset = get(path)
            check(mime in asset.headers.get("content-type", "") and bool(asset.content), path)
    print(f"PASS  Calendar, browser redirect and assets, version {root['version']}")
    for prefix, operation in [("", "/api/v1/workspace"), ("/agent", "/api/v1/conversations")]:
        check("SwaggerUIBundle" in get(prefix + "/docs").text, prefix + "/docs")
        spec = prefix + "/openapi.json"
        check(operation in get(spec).json()["paths"], spec)
    for prefix in ("", "/agent", "/mcp"):
        path = prefix + "/health/ready"
        check(get(path).json()["status"] == "ready", path)
    print("PASS  REST, agent and MCP readiness, both documentation pages and API schemas")
    for path in (
        "/api/v1/workspace",
        "/mcp",
        "/agent/api/v1/conversations/00000000-0000-4000-8000-000000000001/runs",
    ):
        get(path, 401)
    print("PASS  All three protected interfaces reject anonymous requests")
    check(get("/demo/integrations").json() == SCENARIO, "/demo/integrations")
    print("PASS  Simulated webhook, refresh, rate limit, retry and dead-letter recovery")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", choices=[PUBLIC, CANONICAL], default=PUBLIC)
    parser.add_argument("--version", help="Require a specific deployed version")
    args = parser.parse_args()
    try:
        with httpx.Client(base_url=args.origin, trust_env=False, timeout=40) as session:
            verify(session, args.version)
    except ProbeError as exc:
        raise SystemExit(f"FAIL  {exc}") from None
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"FAIL  Public response error ({type(exc).__name__})") from None
