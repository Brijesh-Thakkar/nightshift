"""Count a visitor without knowing who it is (SEC-32).

An address is kept only as a keyed hash. The key changes every day, and is made of a
random salt from the database and the edge key, which is not in the database. So a copy
of the database can't be searched for an address, and once the salt is deleted, after
two days, nobody can compute that day's hashes again.
"""

import datetime
import hashlib
import hmac
from collections.abc import Mapping
from ipaddress import IPv6Address, IPv6Network, ip_address

LABEL = b"nightshift visitor v1\n"
SALT_BYTES = 32


def normal_address(text: str) -> str:
    """Return one name for one visitor. Raises ValueError if it is no address.

    A home gets a whole /64 network of IPv6 addresses, and could use another one for
    each request.
    """
    address = ip_address(text)
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(IPv6Network((int(address), 64), strict=False))
    return str(address)


def visitor_hashes(
    edge_key: bytes, salts: Mapping[datetime.date, bytes], address: str
) -> dict[datetime.date, str]:
    """Return the visitor's hash for each day whose salt still exists."""
    name = normal_address(address).encode()
    return {
        day: hmac.new(
            hmac.new(edge_key, LABEL + salt, hashlib.sha256).digest(),
            name,
            hashlib.sha256,
        ).hexdigest()
        for day, salt in salts.items()
    }
