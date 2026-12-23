"""Calls from one computer to the td_tool_light of another. Pure standard library, used from worker threads.

Both computers hold the same key, made from the password typed on each one, and it never travels. They agree on a
one-time session with SPEKE, a password-authenticated Diffie-Hellman exchange: what goes through the network does not
let anyone try passwords on their own computer, so each guess needs a new visit here, and those are limited. The
caller sends its request only after the other side has proved that it knows the password. The address is part of the
exchange, so a computer in the middle cannot pass a request on to a different one.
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
SESSION_SECONDS = 30
WAIT_SECONDS = 600     # wrong attempts of one computer are remembered this long
CLIENT_TRIES = 10
HOURLY_TRIES = 60      # from all computers together
CONNECT_SECONDS = 4
MIN_PASSWORD = 4       # letters and digits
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


# RFC 3526, group 14: a safe prime of 2048 bits.
PRIME = int(
    'FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B'
    '302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7EDEE386BFB5A899FA5AE9F24117C4B1FE6'
    '49286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB9ED529077096966D'
    '670C354E4ABC9804F1746C08CA18217C32905E462E36CE3BE39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718'
    '3995497CEA956AE515D2261898FA051015728E5A8AACAA68FFFFFFFFFFFFFFFF', 16)


def _half(key, address):
    """(secret, public) of one side. The base comes from the password, so the public number says nothing about it."""
    base = pow(int.from_bytes(hashlib.shake_256(f'td_tool_light|{address}|{key}'.encode('utf-8')).digest(272), 'big'), 2, PRIME)
    secret = secrets.randbits(512)
    return secret, pow(base, secret, PRIME)


def _session(secret, other, address, caller, answerer):
    """Key shared by both sides when they used the same password."""
    if not 1 < other < PRIME - 1:
        raise ValueError('not a valid number')
    return hashlib.sha256(f'{address}|{caller:x}|{answerer:x}|{pow(other, secret, PRIME):x}'.encode('utf-8')).hexdigest()


# ---------------------------------------------------------------- side that answers

class Sessions:
    """One-time sessions given to callers. One that is never used counts as a wrong password."""

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self._given, self._unused = {}, []

    def hello(self, key, address, client, asked):
        """The answer to a caller, or None when there have been too many wrong attempts."""
        caller = int(asked[:600], 16)
        now = time.monotonic()
        with self._lock:
            self._unused = [u for u in self._unused if now - u[0] < 3600]
            recent = [u for u in self._unused if u[1] == client and now - u[0] < WAIT_SECONDS]
            if len(recent) >= CLIENT_TRIES or len(self._unused) >= HOURLY_TRIES:
                return None
            number = secrets.token_hex(16)
            self._unused.append((now, client, number))
        secret, public = _half(key, address)
        session = _session(secret, caller, address, caller, public)
        with self._lock:
            self._given = {n: g for n, g in self._given.items() if g[0] > now}
            self._given[number] = (now + SESSION_SECONDS, session)
        return {'number': number, 'public': f'{public:x}', 'proof': _sign(session, 'hello', number)}

    def accepts(self, header):
        """The hash that the body must have, or None when the signature is not valid."""
        parts = header.split(' ')
        if len(parts) != 4 or parts[0] != SCHEME:
            return None
        _, number, digest, signature = parts
        with self._lock:
            until, session = self._given.pop(number, (0, ''))
        if until < time.monotonic() or not hmac.compare_digest(
                signature.encode('utf-8'), _sign(session, 'call', number, digest).encode('utf-8')):
            return None
        with self._lock:
            self._unused = [u for u in self._unused if u[2] != number]
        return digest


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
    secret, public = _half(key, address)
    status, data = _request(address, port, 'GET', f'{HELLO}?{public:x}')
    if status == 409:
        raise PeerError('it has no password yet. Type it there, in the Password field of td_tool_light')
    if status == 429:
        raise PeerError(f'too many attempts with a wrong password. Wait {WAIT_SECONDS // 60} minutes, or type the password there again')
    try:
        hello = json.loads(data)
        number, proof = str(hello['number']), str(hello['proof'])
        answerer = int(hello['public'][:600], 16)
        session = _session(secret, answerer, address, public, answerer)
    except (ValueError, KeyError, TypeError):
        raise PeerError('it answers, but not with this version of td_tool_light') from None
    if not hmac.compare_digest(proof.encode('utf-8'), _sign(session, 'hello', number).encode('utf-8')):
        raise PeerError('its password is different from the one of this computer')
    body = json.dumps(message).encode('utf-8')
    digest = hashlib.sha256(body).hexdigest()
    status, data = _request(address, port, 'POST', '/mcp', body, {
        'Content-Type': 'application/json',
        'Authorization': f'{SCHEME} {number} {digest} {_sign(session, "call", number, digest)}'}, ANSWER_SECONDS)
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
