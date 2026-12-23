"""MCP server (streamable HTTP) built only on the Python standard library.

Everything here runs in worker threads, so nothing here may touch a
TouchDesigner object. Work for TouchDesigner goes through `submit`, which the
extension runs on the main thread.
"""
import base64
import ctypes
import hashlib
import hmac
import ipaddress
import json
import socket
import socketserver
import threading
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = '0.2.0'
PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26')
TAILSCALE = ipaddress.ip_network('100.64.0.0/10')
MAX_BODY = 32 * 1024 * 1024
RESCAN_SECONDS = 10

PC = {'type': 'string', 'description': (
    'Computer to work on: a name from the computers tool, an address, or name:port. '
    'Leave it out to work on this computer.')}

TOOLS = [
    {
        'name': 'td_code',
        'title': 'Run Python in TouchDesigner',
        'description': (
            'Run Python on the main thread of the live TouchDesigner project. All TouchDesigner globals are available '
            '(op, ops, root, project, ui, absTime, run, mod, and operator types such as noiseTOP). `me` is this '
            'component; use absolute paths for the rest of the project. Variables persist between calls. Return data '
            'with print(); the value of a final expression is printed too. Network changes are one undo step per call. '
            'The code has the full access of the TouchDesigner process on that computer: files, network, programs. '
            'It blocks rendering while it runs, so start slow work with subprocess.Popen or a thread and check it in a '
            'later call. To let frames pass between actions, pass `steps` instead of `code`. Prefer native operators '
            'over scripts when building networks.'),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'pc': PC,
                'code': {'type': 'string', 'description': 'Python code to run.'},
                'steps': {
                    'type': 'array',
                    'description': 'Several pieces of code run in order, stopping at the first error.',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'code': {'type': 'string'},
                            'delayFrames': {'type': 'integer', 'minimum': 0,
                                            'description': 'Frames to wait before this step. Default 0.'}},
                        'required': ['code']}}}},
        'annotations': {'readOnlyHint': False, 'destructiveHint': True, 'openWorldHint': True}},
    {
        'name': 'capture',
        'title': 'Capture an operator, window or desktop',
        'description': (
            'Return an image. Give exactly one of: `target`, the path of any operator (TOPs give their pixels, other '
            'families their viewer); or `window`, which is "list" to list open windows, "desktop" for all displays, '
            '"display 1" for one display, or a window id or part of its title. Windows are captured even when another '
            'window covers them, but not when minimised.'),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'pc': PC,
                'target': {'type': 'string', 'description': 'Operator path, for example /project1/null_out.'},
                'window': {'type': 'string', 'description': 'list, desktop, display N, a window id, or part of a title.'},
                'max_size': {'type': 'integer', 'minimum': 64, 'maximum': 4096,
                             'description': 'Longest side of the image in pixels. Default 1280.'}}},
        'annotations': {'readOnlyHint': True}},
    {
        'name': 'computers',
        'title': 'List the computers you can work on',
        'description': (
            'List this computer and the ones online in Tailscale, and say which have td_tool_light ready and with which '
            'project open. Use a name from this list as `pc` in the other tools. A computer of the local network that '
            'is not in Tailscale is not listed, but its name or address works as `pc` when its Local Network is on.'),
        'inputSchema': {'type': 'object', 'properties': {}},
        'annotations': {'readOnlyHint': True}},
]


NO_PASSWORD = ('This computer has no password yet, so it cannot reach the others. The user has to type it in the Password field '
               'of td_tool_light, the same one on every computer.')


class ToolError(Exception):
    """A problem to report to the client as a failed tool call."""


def _addresses():
    try:
        return socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return []


def tailscale_addresses():
    return [a for a in _addresses() if ipaddress.ip_address(a) in TAILSCALE]


def local_addresses():
    return [a for a in _addresses() if ipaddress.ip_address(a).is_private and not a.startswith('127.')]


# ---------------------------------------------------------------- HTTP

class _Listener(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self):
        # On Windows two programs can otherwise share a port and steal each other's requests.
        exclusive = getattr(socket, 'SO_EXCLUSIVEADDRUSE', None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        pass  # A client that hangs up is not worth a traceback in the textport.


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'td-tool-light'
    sys_version = ''
    timeout = 75

    def setup(self):
        super().setup()
        self.server.owner.connections.add(self.connection)

    def finish(self):
        self.server.owner.connections.discard(self.connection)
        super().finish()

    def log_message(self, *args):
        pass

    def _reply(self, status, payload=None, close=False):
        body = b'' if payload is None else json.dumps(payload).encode('utf-8')
        self.send_response(status)
        if body:
            self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        if close:
            self.send_header('Connection', 'close')
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, status, reason):
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            length = 0
        if 0 < length <= 65536:
            self.rfile.read(length)  # Otherwise Windows can drop the reply along with the unread body.
        self._reply(status, {'error': reason}, close=True)

    def _known_address(self):
        client = ipaddress.ip_address(self.client_address[0])
        own = ipaddress.ip_address(self.server.server_address[0])
        return client.is_loopback if own.is_loopback else client in TAILSCALE if own in TAILSCALE else client.is_private

    def _has_key(self):
        """Claude sends the token of this computer. Another td_tool_light signs with the password they share."""
        owner, header = self.server.owner, self.headers.get('Authorization') or ''
        self.body_hash = None
        if hmac.compare_digest(header.encode('utf-8'), ('Bearer ' + owner.token).encode('utf-8')):
            return True
        self.body_hash = owner.key and owner.sessions.accepts(header)
        return bool(self.body_hash)

    def _gate(self):
        """Refuse everything that is not an allowed client with the token or the password."""
        if not self._known_address():
            self._refuse(403, 'address not allowed')
        elif self.headers.get('Origin'):
            self._refuse(403, 'web pages are not allowed')
        elif not self._has_key():
            time.sleep(0.3)
            self._refuse(401, 'missing or wrong token')
        elif self.path.split('?')[0] != '/mcp':
            self._refuse(404, 'not found')
        else:
            return True
        return False

    def do_GET(self):
        path, _, asked = self.path.partition('?')
        owner = self.server.owner
        if path == owner.peers.HELLO and self._known_address() and not self.headers.get('Origin'):
            if not owner.key:
                return self._reply(409, {'error': 'no password set'}, close=True)
            try:
                hello = owner.sessions.hello(owner.key, self.server.server_address[0], self.client_address[0], asked)
            except ValueError:
                return self._reply(400, {'error': 'invalid hello'}, close=True)
            self._reply(200 if hello else 429, hello or {'error': 'too many attempts'}, close=True)
        elif self._gate():
            self._reply(405)

    def do_DELETE(self):
        if self._gate():
            self._reply(405)

    def do_POST(self):
        if not self._gate():
            return
        try:
            length = int(self.headers.get('Content-Length', ''))
        except ValueError:
            return self._reply(411, {'error': 'Content-Length required'}, close=True)
        if not 0 <= length <= MAX_BODY:
            return self._reply(413, {'error': 'request too large'}, close=True)
        body = self.rfile.read(length)
        if self.body_hash and not hmac.compare_digest(hashlib.sha256(body).hexdigest().encode(), self.body_hash.encode('utf-8')):
            return self._reply(401, {'error': 'the request was changed'}, close=True)
        try:
            message = json.loads(body)
        except ValueError:
            return self._reply(400, _error(None, -32700, 'Parse error'))
        if not isinstance(message, dict):
            return self._reply(400, _error(None, -32600, 'Invalid request'))
        if 'id' not in message or 'method' not in message:
            return self._reply(202)
        self._reply(200, self.server.owner.answer(message))


def _error(request_id, code, text):
    return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': text}}


# ---------------------------------------------------------------- MCP

class LightServer:
    """Listens on this computer and, when switched on, on its Tailscale and local network addresses."""

    def __init__(self, port, token, key, remote, local, submit, instructions, announce, peers, project, build):
        self.port, self.token, self.key, self.remote, self.local = port, token, key, remote, local
        self.submit, self.instructions, self.announce = submit, instructions, announce
        self.peers, self.sessions, self.project, self.build = peers, peers.Sessions(), project, build
        self.status = 'Starting'
        self.connections = set()
        self._listeners = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch, name='td_tool_light', daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(5)
        for connection in list(self.connections):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _watch(self):
        """Keep the listeners matching the addresses: Tailscale can start after TouchDesigner."""
        while not self._stop.is_set():
            tailscale = tailscale_addresses() if self.remote else []
            wanted = ['127.0.0.1'] + tailscale + (local_addresses() if self.local else [])
            for address in [a for a in self._listeners if a not in wanted]:
                self._close(address)
            problem = ''
            for address in wanted:
                if address not in self._listeners:
                    try:
                        listener = _Listener((address, self.port), _Handler)
                    except OSError as e:
                        problem = f'Port {self.port} in use' if e.winerror in (10013, 10048) else str(e)
                        continue
                    listener.owner = self
                    self._listeners[address] = listener
                    threading.Thread(target=listener.serve_forever, kwargs={'poll_interval': 0.2}, daemon=True).start()
            running = 'On: ' + ', '.join(self._listeners) if self._listeners else 'Off'
            if self.remote and not tailscale:
                problem = problem or 'Tailscale not found'
            self.status = f'{running} ({problem})' if problem else running
            self._stop.wait(RESCAN_SECONDS)
        for address in list(self._listeners):
            self._close(address)
        self.status = 'Off'

    def _close(self, address):
        listener = self._listeners.pop(address)
        listener.shutdown()
        listener.server_close()

    def answer(self, message):
        request_id, method = message['id'], message['method']
        params = message.get('params') or {}
        if method == 'initialize':
            asked = params.get('protocolVersion')
            result = {'protocolVersion': asked if asked in PROTOCOLS else PROTOCOLS[0],
                      'capabilities': {'tools': {}},
                      'serverInfo': {'name': 'td_tool_light', 'version': VERSION},
                      'instructions': self.instructions}
        elif method == 'ping':
            result = {}
        elif method == 'td_light/identity':
            result = {'computer': socket.gethostname(), 'project': self.project, 'build': self.build}
        elif method == 'tools/list':
            result = {'tools': TOOLS}
        elif method == 'tools/call':
            result = self._call(params.get('name'), params.get('arguments') or {})
        else:
            return _error(request_id, -32601, f'Method not found: {method}')
        return {'jsonrpc': '2.0', 'id': request_id, 'result': result}

    def _call(self, name, args):
        try:
            pc = str(args.pop('pc', None) or '').strip()
            if name == 'computers':
                return {'content': [{'type': 'text', 'text': self._computers()}], 'isError': False}
            if pc and pc.lower() != socket.gethostname().lower():
                return self._forward(pc, name, args)
            if name == 'td_code':
                text, failed = self.submit('code', args)
                return {'content': [{'type': 'text', 'text': text}], 'isError': failed}
            if name == 'capture':
                return {'content': self._capture(args), 'isError': False}
            raise ToolError(f'Unknown tool: {name}')
        except ToolError as e:
            text = str(e)
        except Exception as e:
            text = f'{type(e).__name__}: {e}'
        return {'content': [{'type': 'text', 'text': text}], 'isError': True}

    def _forward(self, pc, name, args):
        if not self.key:
            raise ToolError(NO_PASSWORD)
        try:
            computer, result = self.peers.forward(self.key, pc, self.port, self.remote, {
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}})
        except self.peers.PeerError as e:
            raise ToolError(f'{pc}: {e}')
        result['content'].append({'type': 'text', 'text': f'[on {computer}]'})
        return result

    def _computers(self):
        lines = [f'{socket.gethostname()} (this computer): ready: {self.project}, TouchDesigner {self.build}']
        if not self.remote:
            return lines[0] + '\nTailscale is off in td_tool_light, so the others are not listed.'
        if not self.key:
            return f'{lines[0]}\n{NO_PASSWORD}'
        return '\n'.join(lines + [f'{n} ({a}): {what}' for n, a, what in self.peers.survey(self.key, self.port)])

    def _capture(self, args):
        target, window = args.get('target'), args.get('window')
        if bool(target) == bool(window):
            raise ToolError('Give either target or window.')
        max_size = max(64, min(4096, int(args.get('max_size') or 1280)))
        self.announce(str(target or window))
        if target:
            pixels, note = self.submit('pixels', args)
        elif str(window).strip().lower() == 'list':
            return [{'type': 'text', 'text': describe_windows()}]
        else:
            pixels, note = grab(str(window).strip())
        return [{'type': 'image', 'data': encode(pixels, max_size), 'mimeType': 'image/jpeg'},
                {'type': 'text', 'text': note}]


def encode(pixels, max_size):
    """JPEG as base64 from a uint8 BGR array."""
    import cv2
    height, width = pixels.shape[:2]
    scale = max_size / max(height, width)
    if scale < 1:
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        pixels = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
    done, data = cv2.imencode('.jpg', pixels, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not done:
        raise ToolError('The image could not be encoded.')
    return base64.b64encode(data.tobytes()).decode('ascii')


# ---------------------------------------------------------------- Windows and displays

# Private library handles: ctypes.windll is shared with every other script in TouchDesigner.
_user, _gdi, _dwm, _kernel = (ctypes.WinDLL(n, use_last_error=True) for n in ('user32', 'gdi32', 'dwmapi', 'kernel32'))
_H = ctypes.c_void_p
for _lib, _name, _result, _args in (
        (_user, 'GetWindowDC', _H, [_H]), (_user, 'GetDC', _H, [_H]), (_user, 'ReleaseDC', ctypes.c_int, [_H, _H]),
        (_user, 'PrintWindow', wintypes.BOOL, [_H, _H, wintypes.UINT]),
        (_user, 'GetWindowRect', wintypes.BOOL, [_H, ctypes.POINTER(wintypes.RECT)]),
        (_user, 'IsWindowVisible', wintypes.BOOL, [_H]), (_user, 'IsIconic', wintypes.BOOL, [_H]),
        (_user, 'IsHungAppWindow', wintypes.BOOL, [_H]),
        (_user, 'GetWindowTextLengthW', ctypes.c_int, [_H]),
        (_user, 'GetWindowTextW', ctypes.c_int, [_H, wintypes.LPWSTR, ctypes.c_int]),
        (_user, 'GetWindowThreadProcessId', wintypes.DWORD, [_H, ctypes.POINTER(wintypes.DWORD)]),
        (_user, 'SetThreadDpiAwarenessContext', _H, [_H]),
        (_gdi, 'CreateCompatibleDC', _H, [_H]), (_gdi, 'DeleteDC', wintypes.BOOL, [_H]),
        (_gdi, 'CreateCompatibleBitmap', _H, [_H, ctypes.c_int, ctypes.c_int]),
        (_gdi, 'SelectObject', _H, [_H, _H]), (_gdi, 'DeleteObject', wintypes.BOOL, [_H]),
        (_gdi, 'BitBlt', wintypes.BOOL, [_H] + [ctypes.c_int] * 4 + [_H, ctypes.c_int, ctypes.c_int, wintypes.DWORD]),
        (_gdi, 'GetDIBits', ctypes.c_int, [_H, _H, wintypes.UINT, wintypes.UINT, _H, _H, wintypes.UINT]),
        (_dwm, 'DwmGetWindowAttribute', ctypes.c_long, [_H, wintypes.DWORD, _H, wintypes.DWORD]),
        (_kernel, 'OpenProcess', _H, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
        (_kernel, 'CloseHandle', wintypes.BOOL, [_H]),
        (_kernel, 'QueryFullProcessImageNameW', wintypes.BOOL,
         [_H, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)])):
    _function = getattr(_lib, _name)
    _function.restype, _function.argtypes = _result, _args

_WINDOW_CALLBACK = ctypes.WINFUNCTYPE(wintypes.BOOL, _H, wintypes.LPARAM)
_MONITOR_CALLBACK = ctypes.WINFUNCTYPE(wintypes.BOOL, _H, _H, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
_user.EnumWindows.argtypes = [_WINDOW_CALLBACK, wintypes.LPARAM]
_user.EnumDisplayMonitors.argtypes = [_H, _H, _MONITOR_CALLBACK, wintypes.LPARAM]


def _physical_pixels():
    _user.SetThreadDpiAwarenessContext(_H(-4))


def _program(hwnd):
    pid = wintypes.DWORD()
    _user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = _kernel.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return '?'
    name, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    found = _kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
    _kernel.CloseHandle(handle)
    return name.value.rsplit('\\', 1)[-1] if found else '?'


def windows():
    """(id, program, title, minimised) of every window a person could see."""
    handles = []
    _user.EnumWindows(_WINDOW_CALLBACK(lambda hwnd, _: handles.append(hwnd) or True), 0)
    found = []
    for hwnd in handles:
        length = _user.GetWindowTextLengthW(hwnd)
        cloaked = wintypes.DWORD()
        _dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
        if not length or not _user.IsWindowVisible(hwnd) or cloaked.value:
            continue
        title = ctypes.create_unicode_buffer(length + 1)
        _user.GetWindowTextW(hwnd, title, length + 1)
        program = _program(hwnd)
        if title.value != 'Program Manager':
            found.append((hwnd, program, title.value, bool(_user.IsIconic(hwnd))))
    return found


def displays():
    _physical_pixels()
    found = []

    def add(monitor, dc, rect, _):
        r = rect.contents
        found.append((r.left, r.top, r.right, r.bottom))
        return True
    _user.EnumDisplayMonitors(None, None, _MONITOR_CALLBACK(add), 0)
    return found


def _window_line(w):
    return f'{w[0]}: [{w[1]}] {w[2]}' + (' (minimised)' if w[3] else '')


def describe_windows():
    lines = ['desktop'] + [f'display {i + 1}: {r - l}x{b - t}' for i, (l, t, r, b) in enumerate(displays())]
    return '\n'.join(lines + [_window_line(w) for w in windows()])


def _pixels(source_dc, width, height, draw):
    import numpy
    memory = _gdi.CreateCompatibleDC(source_dc)
    bitmap = _gdi.CreateCompatibleBitmap(source_dc, width, height)
    previous = _gdi.SelectObject(memory, bitmap)
    try:
        drawn = draw(memory)
        _gdi.SelectObject(memory, previous)
        header = (ctypes.c_uint32 * 10)(40, width, (-height) & 0xffffffff, 1 | 32 << 16)
        data = numpy.empty((height, width, 4), numpy.uint8)
        copied = _gdi.GetDIBits(memory, bitmap, 0, height, data.ctypes.data, ctypes.byref(header), 0)
        return data[:, :, :3] if drawn and copied else None
    finally:
        _gdi.DeleteObject(bitmap)
        _gdi.DeleteDC(memory)


def _grab_screen(left, top, right, bottom):
    screen = _user.GetDC(None)
    try:
        width, height = right - left, bottom - top
        return _pixels(screen, width, height, lambda memory: _gdi.BitBlt(
            memory, 0, 0, width, height, screen, left, top, 0x00CC0020 | 0x40000000))
    finally:
        _user.ReleaseDC(None, screen)


def _grab_window(hwnd):
    if _user.IsIconic(hwnd):
        raise ToolError('That window is minimised. Restore it first.')
    if _user.IsHungAppWindow(hwnd):
        raise ToolError('That window is not responding.')
    outer, frame = wintypes.RECT(), wintypes.RECT()
    _user.GetWindowRect(hwnd, ctypes.byref(outer))
    width, height = outer.right - outer.left, outer.bottom - outer.top
    if width <= 0 or height <= 0:
        raise ToolError('That window has no size.')
    dc = _user.GetWindowDC(hwnd)
    try:
        image = _pixels(dc, width, height, lambda memory: _user.PrintWindow(hwnd, memory, 2))
    finally:
        _user.ReleaseDC(hwnd, dc)
    # Cut the invisible resize border that Windows adds around the frame.
    if image is not None and _dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), 16) == 0:
        x, y = max(0, frame.left - outer.left), max(0, frame.top - outer.top)
        cut = image[y:y + frame.bottom - frame.top, x:x + frame.right - frame.left]
        image = cut if cut.size else image
    return image


def grab(name):
    """(pixels, note) for the desktop, a display or a window."""
    _physical_pixels()
    low = name.lower()
    if low == 'desktop' or low.startswith('display '):
        areas = displays()
        if low != 'desktop':
            number = low[8:].strip()
            if not number.isdigit() or not 1 <= int(number) <= len(areas):
                raise ToolError(f'There are {len(areas)} displays.')
            areas = [areas[int(number) - 1]]
        if not areas:
            raise ToolError('No display is active on that computer.')
        lefts, tops, rights, bottoms = zip(*areas)
        image, note = _grab_screen(min(lefts), min(tops), max(rights), max(bottoms)), low
    else:
        everything = windows()
        found = [w for w in everything if str(w[0]) == name] or [w for w in everything if w[2] == name] \
            or [w for w in everything if low in f'{w[1]} {w[2]}'.lower()]
        if len(found) != 1:
            reason = 'Several windows match' if found else 'No window matches'
            raise ToolError(f'{reason} "{name}":\n' + '\n'.join(_window_line(w) for w in found or everything))
        image, note = _grab_window(found[0][0]), _window_line(found[0])
    if image is None:
        raise ToolError('Windows refused the capture. The screen may be locked or the remote session closed.')
    if not image.any():
        note += '\nThe image is completely black: the screen may be locked, or the window has not drawn anything.'
    return image, note
