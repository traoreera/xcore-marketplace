from __future__ import annotations

import ipaddress
import os
from functools import lru_cache

from fastapi import Request

# Proxies dont on accepte X-Forwarded-For : loopback, réseaux privés, plus la
# variable d'environnement TRUSTED_PROXIES (CIDR séparés par des virgules).
# Même logique que middleware/client_ip.py (le plugin auth reste autonome).
_DEFAULT_TRUSTED = (
    "127.0.0.0/8", "::1/128", "10.0.0.0/8",
    "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
)


@lru_cache(maxsize=1)
def _trusted_networks() -> tuple:
    extra = [p.strip() for p in os.environ.get("TRUSTED_PROXIES", "").split(",") if p.strip()]
    nets = []
    for cidr in (*_DEFAULT_TRUSTED, *extra):
        try:
            nets.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            continue
    return tuple(nets)


def _trust_any_peer() -> bool:
    """TRUSTED_PROXIES=* : l'API n'est joignable QUE via un proxy (ex. Vercel,
    dont les IP ne sont pas fixes). On fait alors confiance au pair direct et
    on lit uniquement l'adresse que ce proxy a ajoutée (la plus à droite)."""
    return os.environ.get("TRUSTED_PROXIES", "").strip() == "*"


def _is_trusted(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in _trusted_networks())


def get_client_ip(request: Request) -> str:
    """IP du client. L'ancienne version comparait des préfixes de chaîne
    ("10.0.0.0/8" ne correspondait à rien) et prenait l'adresse la plus à
    gauche de X-Forwarded-For, que le client contrôle. On parcourt désormais
    la chaîne depuis la droite en sautant les proxies de confiance."""
    peer = request.client.host if request.client else None
    if not peer:
        return "unknown"
    hops = [
        h.strip()
        for h in (request.headers.get("x-forwarded-for") or "").split(",")
        if h.strip()
    ]
    if hops and _trust_any_peer():
        return hops[-1]
    if not hops or not _is_trusted(peer):
        return peer
    for hop in reversed(hops):
        if not _is_trusted(hop):
            return hop
    return hops[0] if hops else peer
