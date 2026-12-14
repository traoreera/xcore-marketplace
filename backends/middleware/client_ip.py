"""Adresse IP du client derrière un ou plusieurs reverse proxies.

X-Forwarded-For n'est fiable que s'il est ajouté par un proxy de confiance :
un client peut envoyer n'importe quelle valeur, et un proxy ne fait
qu'ajouter l'adresse qu'il voit À DROITE de la liste reçue. On ne lit donc
l'en-tête que si la connexion vient d'un proxy de confiance, et on le
parcourt de droite à gauche en sautant les proxies de confiance : la
première adresse restante est celle du client.

Proxies de confiance : loopback et réseaux privés (proxy dans le même
réseau Docker/VPC), plus les réseaux de la variable d'environnement
TRUSTED_PROXIES (CIDR séparés par des virgules). TRUSTED_PROXIES=* est
réservé au cas où l'API n'est accessible qu'à travers un proxy aux IP
variables (Vercel) : seule l'adresse ajoutée par ce proxy est lue.
"""

from __future__ import annotations

import ipaddress
import os
from functools import lru_cache

_DEFAULT_TRUSTED = (
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "fc00::/7",
)


@lru_cache(maxsize=1)
def _trusted_networks() -> tuple[ipaddress._BaseNetwork, ...]:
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


def client_ip(peer: str | None, forwarded_for: str | None) -> str:
    """IP du client à partir de l'adresse du pair TCP et de X-Forwarded-For."""
    if not peer:
        return "unknown"
    hops = [h.strip() for h in (forwarded_for or "").split(",") if h.strip()]
    if hops and _trust_any_peer():
        return hops[-1]
    if not hops or not _is_trusted(peer):
        return peer
    for hop in reversed(hops):
        if not _is_trusted(hop):
            return hop
    # Toute la chaîne est de confiance : l'adresse la plus à gauche.
    return hops[0] if hops else peer
