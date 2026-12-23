"""Calls from one computer to the td_tool_light of another. Pure standard library, used from worker threads.

Both computers hold the same key, made from the password typed on each one, and it never travels. The caller asks for a one-time number, the other side
proves that it has the key, and only then the caller sends its request, signed. The address is part of every
signature, so a computer in the middle cannot pass a request on to a different one.
"""
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

SCHEME = 'TDLight'
HELLO = '/hello'
NONCE_SECONDS = 30
CONNECT_SECONDS = 4
MIN_PASSWORD = 16     # letters and digits
ANSWER_SECONDS = 330  # a little more than the other computer waits for its TouchDesigner


class PeerError(Exception):
    """The other computer could not be used."""


def key_from_password(password):
    """The key of a password, or None when it is too short. Capitals, accents, spaces and symbols make no difference."""
    plain = ''.join(c for c in unicodedata.normalize('NFKD', password).casefold() if c.isalnum())
    if len(plain) < MIN_PASSWORD:
        return None
    # Slow on purpose: whoever tries passwords pays this for each one.
    return hashlib.scrypt(plain.encode('utf-8'), salt=b'td_tool_light', n=2 ** 17, r=8, p=1, maxmem=2 ** 28, dklen=32).hex()


def _sign(key, *parts):
    return hmac.new(key.encode('utf-8'), '|'.join(parts).encode('utf-8'), hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- side that answers

class Nonces:
    """One-time numbers given to callers."""

    def __init__(self):
        self._given, self._lock = {}, threading.Lock()

    def hello(self, key, address, asked):
        number, now = secrets.token_hex(16), time.monotonic()
        with self._lock:
            self._given = {n: t for n, t in list(self._given.items())[-500:] if t > now}
            self._given[number] = now + NONCE_SECONDS
        return {'nonce': number, 'proof': _sign(key, 'hello', address, asked[:64], number)}

    def accepts(self, key, address, header):
        """The hash that the body must have, or None when the signature is not valid."""
        parts = header.split(' ')
        if len(parts) != 4 or parts[0] != SCHEME:
            return None
        _, number, digest, signature = parts
        if not hmac.compare_digest(signature.encode('utf-8'), _sign(key, 'call', address, number, digest).encode('utf-8')):
            return None
        with self._lock:
            return digest if self._given.pop(number, 0) > time.monotonic() else None


# ---------------------------------------------------------------- side that calls

def _request(address, port, method, path, body=None, headers=None, seconds=CONNECT_SECONDS):
    connection = http.client.HTTPConnection(address, port, timeout=CONNECT_SECONDS)
    try:
        connection.connect()
        connection.sock.settimeout(seconds)
        connection.request(method, path, body, headers or {})
        reply = connection.getresponse()
        return reply.status, reply.read()
    finally:
        connection.close()


def call(key, address, port, message):
    """Send one JSON-RPC message to another computer and return its result."""
    asked = secrets.token_hex(16)
    status, data = _request(address, port, 'GET', f'{HELLO}?{asked}')
    if status == 409:
        raise PeerError('it has no password yet. Type it there, in the Password field of td_tool_light')
    try:
        hello = json.loads(data)
        number, proof = str(hello['nonce']), str(hello['proof'])
    except (ValueError, KeyError, TypeError):
        raise PeerError('it answers, but not with this version of td_tool_light') from None
    if not hmac.compare_digest(proof.encode('utf-8'), _sign(key, 'hello', address, asked, number).encode('utf-8')):
        raise PeerError('its password is different from the one of this computer')
    body = json.dumps(message).encode('utf-8')
    digest = hashlib.sha256(body).hexdigest()
    status, data = _request(address, port, 'POST', '/mcp', body, {
        'Content-Type': 'application/json',
        'Authorization': f'{SCHEME} {number} {digest} {_sign(key, "call", address, number, digest)}'}, ANSWER_SECONDS)
    if status != 200:
        raise PeerError(f'it refused the request ({status})')
    reply = json.loads(data)
    if 'error' in reply:
        raise PeerError(str(reply['error'].get('message')))
    return reply['result']


def tailscale_peers():
    """[(name, address)] of the other Windows or Mac computers that are online in Tailscale."""
    program = os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'Tailscale', 'tailscale.exe')
    try:
        text = subprocess.run([program if os.path.exists(program) else 'tailscale', 'status', '--json'], timeout=8,
                              stdin=subprocess.DEVNULL, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        peers = (json.loads(text).get('Peer') or {}).values()
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    found = []
    for peer in peers:
        address = next((a for a in peer.get('TailscaleIPs') or [] if ':' not in a), None)
        if address and peer.get('Online') and peer.get('OS') in ('windows', 'macOS'):
            found.append((peer.get('DNSName', '').split('.')[0] or peer.get('HostName', address), address))
    return sorted(found)


def _plain(name):
    return re.sub(r'[^a-z0-9]', '', name.lower())


def find(pc, port, use_tailscale):
    """[(name, address, port)] worth trying for the name or address that Claude gave."""
    name, _, given_port = pc.strip().partition(':')
    if given_port:
        if not given_port.isdigit():
            raise PeerError('write it as name, address, or name:port')
        port = int(given_port)
    try:
        return [(name, str(ipaddress.IPv4Address(name)), port)]
    except ValueError:
        pass
    peers = tailscale_peers() if use_tailscale else []
    matches = [p for p in peers if _plain(p[0]) == _plain(name)] or [p for p in peers if _plain(name) and _plain(name) in _plain(p[0])]
    if len(matches) > 1:
        raise PeerError('several computers match: ' + ', '.join(p[0] for p in matches))
    found = [(n, a, port) for n, a in matches]
    # Without Tailscale, Windows can still find a computer of the same network by its name.
    if not found and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', name):
        try:
            found = [(name, a, port) for a in socket.gethostbyname_ex(name)[2]]
        except OSError:
            pass
    if not found:
        raise PeerError('no computer online with that name. Use the computers tool to see the available ones')
    return found


def forward(key, pc, port, use_tailscale, message):
    """(name, result) of a message sent to the computer called `pc`."""
    problem = None
    for name, address, at in find(pc, port, use_tailscale):
        try:
            return name, call(key, address, at, message)
        except ConnectionRefusedError:
            problem = f'nothing is listening at {address}:{at}. Is TouchDesigner open there with td_tool_light?'
        except (OSError, http.client.HTTPException) as e:
            problem = f'no answer from {address}:{at} ({type(e).__name__})'
    raise PeerError(problem)


def survey(key, port):
    """[(name, address, what was found)] for every computer online in Tailscale."""
    def look(peer):
        try:
            who = call(key, peer[1], port, {'jsonrpc': '2.0', 'id': 1, 'method': 'td_light/identity'})
            return (*peer, f"ready: {who['project']}, TouchDesigner {who['build']}")
        except PeerError as e:
            return (*peer, f'not usable: {e}')
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            return (*peer, 'no td_tool_light')
    peers = tailscale_peers()
    with ThreadPoolExecutor(16) as pool:
        return list(pool.map(look, peers))
