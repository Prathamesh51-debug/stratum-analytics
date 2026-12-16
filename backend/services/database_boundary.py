"""Public PostgreSQL connections: restricted parameters, verified TLS, pinned public IP."""
import ipaddress
import socket
import time
from threading import Lock
from urllib.parse import parse_qsl, unquote, urlsplit

from fastapi import HTTPException
from core.workspace_context import workspace_user

_attempts = {}
_attempt_lock = Lock()
_transition_networks = tuple(ipaddress.ip_network(value) for value in ('64:ff9b::/96', '64:ff9b:1::/48', '2002::/16', '2001::/32'))


def public_address(address):
    value = ipaddress.ip_address(address)
    return (value.is_global and not value.is_multicast and not value.is_reserved
            and not getattr(value, 'is_site_local', False)
            and not (value.version == 6 and any(value in network for network in _transition_networks)))


def connection_budget():
    actor = workspace_user.get()
    if not actor or actor['id'] == 'local':
        return
    now = time.monotonic()
    with _attempt_lock:
        for identifier in list(_attempts):
            _attempts[identifier] = [stamp for stamp in _attempts[identifier] if now - stamp < 60]
            if not _attempts[identifier]:
                del _attempts[identifier]
        recent = _attempts.get(actor['id'], [])
        if len(recent) >= 20 or (actor['id'] not in _attempts and len(_attempts) >= 4096):
            raise HTTPException(429, 'Database connection limit reached. Retry in a minute.', headers={'Retry-After': '60'})
        _attempts[actor['id']] = [*recent, now]


def connection_parameters(dsn):
    connection_budget()
    try:
        parsed = urlsplit(dsn)
        parameters = parse_qsl(parsed.query, strict_parsing=True)
        if parsed.scheme not in {'postgres', 'postgresql'} or not parsed.hostname or not parsed.username or not parsed.password or parsed.fragment:
            raise ValueError
        if parsed.port not in {None, 5432, 6543, 25060} or not parsed.path or parsed.path == '/':
            raise ValueError
        if any(key != 'sslmode' or value not in {'require', 'verify-full'} for key, value in parameters) or len(parameters) > 1:
            raise ValueError
        host, port = parsed.hostname, parsed.port or 5432
        answers = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
        if not answers or any(not public_address(address) for address in answers):
            raise ValueError
    except (ValueError, OSError):
        raise HTTPException(422, 'Use a public PostgreSQL host on port 5432, 6543, or 25060 with a database, username, and password. Internal addresses and extra connection parameters are blocked.') from None
    # hostaddr pins the validated address, preventing a second DNS lookup/rebinding.
    # Keeping host verifies the certificate's original hostname.
    selected = sorted(answers, key=lambda address: (ipaddress.ip_address(address).version != 4, address))[0]
    return {'host': host, 'hostaddr': selected, 'port': port,
            'user': unquote(parsed.username), 'password': unquote(parsed.password),
            'dbname': unquote(parsed.path[1:]), 'sslmode': 'verify-full', 'sslrootcert': 'system', 'gssencmode': 'disable'}
