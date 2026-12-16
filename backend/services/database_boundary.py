"""Public PostgreSQL connections: restricted parameters, verified TLS, pinned public IP."""
import ipaddress
import socket
from urllib.parse import parse_qsl, unquote, urlsplit

from fastapi import HTTPException


def connection_parameters(dsn):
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
        if not answers or any(not ipaddress.ip_address(address).is_global for address in answers):
            raise ValueError
    except (ValueError, OSError):
        raise HTTPException(422, 'Use a public PostgreSQL host on port 5432, 6543, or 25060 with a database, username, and password. Internal addresses and extra connection parameters are blocked.') from None
    # hostaddr pins the validated address, preventing a second DNS lookup/rebinding.
    # Keeping host verifies the certificate's original hostname.
    selected = sorted(answers, key=lambda address: (ipaddress.ip_address(address).version != 4, address))[0]
    return {'host': host, 'hostaddr': selected, 'port': port,
            'user': unquote(parsed.username), 'password': unquote(parsed.password),
            'dbname': unquote(parsed.path[1:]), 'sslmode': 'verify-full', 'sslrootcert': 'system', 'gssencmode': 'disable'}
