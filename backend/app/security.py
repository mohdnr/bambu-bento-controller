"""Admin password hashing, session tokens, credential encryption and device address checks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

# scrypt parameters (OWASP minimum: N=2^17, r=8, p=1).
_N, _R, _P = 2**17, 8, 1
_MAXMEM = 256 * 1024 * 1024


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=_MAXMEM)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=_MAXMEM)
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


def new_session_token() -> tuple[str, str]:
    """Returns (token for the cookie, hash to store)."""
    token = secrets.token_urlsafe(32)
    return token, token_hash(token)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SecretBox:
    """Encrypts stored device credentials (printer access code, plug password).

    The key comes from FILTRATION_SECRET_KEY if set, otherwise from <data>/secret.key, created
    on first start with mode 0600. A key stored in the same volume protects copies of the
    database alone (backups, bug reports), not someone with access to the whole volume.
    """

    def __init__(self, data_dir: Path, env_key: str | None = None):
        if env_key:
            key = env_key.encode()
        else:
            path = data_dir / "secret.key"
            if path.exists():
                key = path.read_bytes().strip()
            else:
                key = Fernet.generate_key()
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(key)
        self._f = Fernet(key)

    def encrypt(self, value: str | None) -> str | None:
        return self._f.encrypt(value.encode()).decode() if value else None

    def decrypt(self, token: str | None) -> str | None:
        if not token:
            return None
        try:
            return self._f.decrypt(token.encode()).decode()
        except InvalidToken:
            raise ValueError("stored credential cannot be decrypted (secret key changed?)") from None


DEFAULT_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")


class AddressPolicy:
    """Device addresses must be IPv4 literals inside the allowed LAN ranges.

    Hostnames and URLs are rejected so the server can't be pointed at arbitrary targets.
    Extra ranges (e.g. a VPN subnet) can be allowed with FILTRATION_ALLOWED_NETWORKS.
    """

    def __init__(self, extra: tuple[str, ...] = ()):
        self.networks = [ipaddress.ip_network(n, strict=False) for n in (*DEFAULT_NETWORKS, *extra)]

    def check(self, host: str) -> str:
        host = (host or "").strip()
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise ValueError("Enter the device's IPv4 address, e.g. 192.168.1.50") from None
        if ip.version != 4 or not any(ip in n for n in self.networks):
            raise ValueError("Address must be a local network address (10.x, 172.16-31.x or 192.168.x)")
        return str(ip)

    def check_network(self, cidr: str) -> ipaddress.IPv4Network:
        try:
            net = ipaddress.ip_network(cidr.strip(), strict=False)
        except ValueError:
            raise ValueError("Enter a network like 192.168.1.0/24") from None
        if net.version != 4 or net.prefixlen < 24 or not any(net.subnet_of(n) for n in self.networks):
            raise ValueError("Scan range must be a local /24 or smaller")
        return net
