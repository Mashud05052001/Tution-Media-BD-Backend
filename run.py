"""Local entrypoint (production runs on Vercel via api/index.py).

Reads the port from $PORT (default 8000) and trusts proxy
forwarding headers so request.url / client info reflect the real caller.
Run locally with:  python run.py
"""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8000")),
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
