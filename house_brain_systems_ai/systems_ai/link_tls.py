"""TLS credentials for the advisory research listener, scoped to app data."""

from hashlib import sha256
import hmac
import re
import socket
import ssl


def configure(directory, required=False):
    """Absence selects the staged legacy listener. Incomplete credential custody fails closed."""
    if not directory.exists() and not directory.is_symlink():
        if required:
            raise ValueError('LINK_TLS_CREDENTIALS_MISSING')
        return None
    key = directory / 'server.key'
    if key.stat().st_mode & 0o077:
        raise ValueError('LINK_TLS_SERVER_KEY_PERMISSIONS')
    pin = (directory / 'client.sha256').read_text(encoding='ascii').strip()
    if not re.fullmatch(r'[0-9a-f]{64}', pin):
        raise ValueError('LINK_TLS_CLIENT_PIN_INVALID')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_mode = ssl.CERT_REQUIRED
    context.num_tickets = 0
    context.load_verify_locations(cafile=directory / 'client-ca.pem')
    context.load_cert_chain(directory / 'server.pem', key)
    return context, pin


def route_socket(request, config, timeout, allow_legacy_onm):
    """TLS handshakes use a worker slot. Plain sockets can reach only the signed O&M routes."""
    context, pin = config
    request.settimeout(timeout)
    first = request.recv(1, socket.MSG_PEEK)
    if not first:
        return None
    if first != b'\x16':
        return request if allow_legacy_onm else None
    secure = context.wrap_socket(request, server_side=True)
    cert = secure.getpeercert(binary_form=True)
    if not cert or not hmac.compare_digest(sha256(cert).hexdigest(), pin):
        secure.close()
        return None
    return secure


def is_tls(connection):
    return isinstance(connection, ssl.SSLSocket)
