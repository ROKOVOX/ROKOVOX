"""Explicit local SOCKS5h route. An empty setting preserves the old route."""
import ipaddress
from urllib.parse import urlsplit


def socks_proxy(value):
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        try:
            parsed = urlsplit(value)
            if (parsed.scheme == 'socks5h' and parsed.hostname and parsed.port
                    and ipaddress.ip_address(parsed.hostname).is_loopback
                    and parsed.username is None and parsed.password is None
                    and parsed.path in ('','/') and not parsed.query and not parsed.fragment):
                host = f'[{parsed.hostname}]' if ':' in parsed.hostname else parsed.hostname
                return f'socks5h://{host}:{parsed.port}'
        except ValueError:
            pass
    raise ValueError('Укажите локальный SOCKS5h: socks5h://<локальный IP>:<порт>')


def http_route(proxy):
    return {'proxy': proxy, 'trust_env': False} if proxy is not None else {}
