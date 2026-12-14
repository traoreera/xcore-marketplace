from __future__ import annotations

import time
from collections import defaultdict
from threading import Lock

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .client_ip import client_ip

# Routes exclues du rate limiting (health, metrics)
_EXCLUDED_PATHS = {"/health", "/metrics", "/docs", "/openapi.json", "/redoc"}


class RateLimitMiddleware(BaseHTTPMiddleware):
    """
    Rate limiting par IP — fenêtre glissante en mémoire.
    Par défaut : 200 requêtes / 60 secondes (configurable).
    """

    def __init__(self, app, calls: int = 200, period_seconds: int = 60) -> None:
        super().__init__(app)
        self._calls = calls
        self._period = period_seconds
        self._store: dict[str, list[float]] = defaultdict(list)
        self._lock = Lock()
        self._last_sweep = time.monotonic()

    def _get_ip(self, request: Request) -> str:
        # X-Forwarded-For n'est lu que derrière un proxy de confiance : avant,
        # changer cet en-tête à chaque requête contournait la limite.
        return client_ip(
            request.client.host if request.client else None,
            request.headers.get("X-Forwarded-For"),
        )

    def _sweep(self, window_start: float) -> None:
        """Supprime les IP sans requête récente (sinon le dict grossit sans fin)."""
        stale = [ip for ip, ts in self._store.items() if not ts or ts[-1] <= window_start]
        for ip in stale:
            del self._store[ip]

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.url.path in _EXCLUDED_PATHS:
            return await call_next(request)

        ip = self._get_ip(request)
        now = time.monotonic()
        window_start = now - self._period

        with self._lock:
            if now - self._last_sweep > self._period:
                self._sweep(window_start)
                self._last_sweep = now
            timestamps = self._store[ip]
            # Nettoie les entrées hors fenêtre
            self._store[ip] = [t for t in timestamps if t > window_start]
            if len(self._store[ip]) >= self._calls:
                retry_after = int(self._period - (now - self._store[ip][0]))
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Trop de requêtes. Réessayez plus tard."},
                    headers={"Retry-After": str(max(retry_after, 1))},
                )
            self._store[ip].append(now)

        return await call_next(request)
