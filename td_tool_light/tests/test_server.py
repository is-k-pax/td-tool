"""End-to-end checks against a running td_tool_light. Usage: python test_server.py [address] [port] [image folder]"""
import base64
import hashlib
import http.client
import http.server
import json
import os
import socket
import sys
import threading
import time

ADDRESS = sys.argv[1] if len(sys.argv) > 1 else '127.0.0.1'
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 18770
IMAGES = sys.argv[3] if len(sys.argv) > 3 else None
TOKEN = open(os.path.join(os.environ['LOCALAPPDATA'], 'td_tool_light', 'token.txt')).read().strip()
KEY_FILE = os.path.join(os.environ['LOCALAPPDATA'], 'td_tool_light', 'password.key')
KEY = open(KEY_FILE).read().strip()  # The computer needs a password before testing
GOOD = {'Authorization': f'Bearer {TOKEN}', 'Content-Type': 'application/json'}
results = []


def post(body, headers=GOOD, path='/mcp', method='POST', address=ADDRESS):
    c = http.client.HTTPConnection(address, PORT, timeout=60)
    try:
        c.request(method, path, body if isinstance(body, (str, bytes)) else json.dumps(body), headers)
        r = c.getresponse()
        data = r.read()
        return r.status, json.loads(data) if data else None
    finally:
        c.close()


def rpc(method, params=None):
    return post({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}})[1]


def tool(name, **args):
    r = rpc('tools/call', {'name': name, 'arguments': args})['result']
    return r['content'], r['isError']


def code(text, **kw):
    content, failed = tool('td_code', code=text, **kw)
    return content[0]['text'], failed


def check(name, passed, detail=''):
    results.append(bool(passed))
    print('ok  ' if passed else 'FAIL', name, '' if passed else f'-> {detail}')


def image(name, **args):
    content, failed = tool('capture', **args)
    good = not failed and content[0]['type'] == 'image'
    raw = base64.b64decode(content[0]['data']) if good else b''
    if good and IMAGES:
        open(os.path.join(IMAGES, name + '.jpg'), 'wb').write(raw)
    check(f'capture {name}', good and raw[:2] == b'\xff\xd8', content)
    return content[-1]['text'] if good else ''


# Protocol
r = rpc('initialize', {'protocolVersion': '2025-06-18'})['result']
check('initialize', r['protocolVersion'] == '2025-06-18' and r['serverInfo']['name'] == 'td_tool_light', r)
check('three tools', [t['name'] for t in rpc('tools/list')['result']['tools']] == ['td_code', 'capture', 'computers'])
check('notification gives 202', post({'jsonrpc': '2.0', 'method': 'notifications/initialized'})[0] == 202)
check('unknown method', rpc('nope').get('error', {}).get('code') == -32601)
check('broken JSON gives 400', post('{')[0] == 400)
check('GET gives 405', post('', method='GET')[0] == 405)

# Access
hello = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}
check('no password gives 401', post(hello, {'Content-Type': 'application/json'})[0] == 401)
check('wrong password gives 401', post(hello, {**GOOD, 'Authorization': 'Bearer wrong'})[0] == 401)
check('non-ASCII password gives 401', post(hello, {**GOOD, 'Authorization': b'Bearer \xc3\xb1'})[0] == 401)
check('web page gives 403', post(hello, {**GOOD, 'Origin': 'https://example.com'})[0] == 403)
check('other path gives 404', post(hello, path='/other')[0] == 404)

# From one computer to another (here the same one, through its real addresses)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src'))
import text_peers  # noqa: E402
own = next((a for a in socket.gethostbyname_ex(socket.gethostname())[2] if a.startswith('100.')), '127.0.0.1')
ping = {'jsonrpc': '2.0', 'id': 1, 'method': 'td_light/identity'}
check('signed call', text_peers.call(KEY, own, PORT, ping)['computer'] == socket.gethostname())
try:
    text_peers.call('x' * 43, own, PORT, ping)
    check('another key is noticed', False)
except text_peers.PeerError as e:
    check('another key is noticed', 'different' in str(e), e)


RESET = "next(c for c in root.findChildren(type=baseCOMP, name='td_tool_light*') if str(c.par.Status).startswith('On')).ext.LightToolExt._server.sessions.reset()"
code(RESET)


def signed(key, address, body, sent=None, again=None):
    """Status of a hand-made signed call, and its header to use it again."""
    if not again:
        secret, public = text_peers._half(key, address)
        hello_ = json.loads(text_peers._request(own, PORT, 'GET', f'/hello?{public:x}')[1])
        answerer = int(hello_['public'], 16)
        session = text_peers._session(secret, answerer, address, public, answerer)
        digest = hashlib.sha256(json.dumps(body).encode()).hexdigest()
        again = f"TDLight {hello_['number']} {digest} {text_peers._sign(session, 'call', hello_['number'], digest)}"
    return post(sent or body, {**GOOD, 'Authorization': again}, address=own)[0], again


status, used = signed(KEY, own, ping)
check('signature accepted once', status == 200 and signed(KEY, own, ping, again=used)[0] == 401)
check('signature with another key gives 401', signed('x' * 43, own, ping)[0] == 401)
check('signature for another address gives 401', signed(KEY, '100.64.0.1', ping)[0] == 401)
check('changed request gives 401', signed(KEY, own, ping, sent=hello)[0] == 401)
check('hello from a web page is refused', post('', {'Origin': 'https://example.com'}, '/hello?a', 'GET')[0] in (401, 403))
check('invalid numbers are refused', [text_peers._request(own, PORT, 'GET', f'/hello?{n}')[0] for n in ('', 'zz', '0', '1', f'{text_peers.PRIME - 1:x}')] == [400] * 5)
code(RESET)
check('many good calls are never blocked', all(text_peers.call(KEY, own, PORT, ping) for _ in range(15)))
tries = []
for _ in range(12):
    try:
        text_peers.call('x' * 43, own, PORT, ping)
    except text_peers.PeerError as e:
        tries.append('too many' in str(e))
check('ten wrong passwords and then blocked', tries == [False] * 10 + [True] * 2, tries)
try:
    text_peers.call(KEY, own, PORT, ping)
    check('blocked even with the right one', False)
except text_peers.PeerError:
    check('blocked even with the right one', True)
code(RESET)

seen = []
class Stranger(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        seen.append(str(self.headers) + self.path)
        body = json.dumps({'number': 'a', 'proof': 'b', 'public': 'abc'}).encode()
        self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        seen.append('POST ' + str(self.headers)); self.send_response(500); self.end_headers()
    def log_message(self, *a): pass
stranger = http.server.HTTPServer(('127.0.0.1', 0), Stranger)
threading.Thread(target=stranger.serve_forever, daemon=True).start()
content, failed = tool('td_code', pc=f'127.0.0.1:{stranger.server_port}', code='1')
check('a stranger gets neither the key nor the code', failed and len(seen) == 1 and TOKEN not in seen[0] and KEY not in seen[0], (content, len(seen)))
stranger.shutdown()

content, failed = tool('td_code', pc=f'{own}:{PORT}', code='6 * 7')
check('td_code on another computer', not failed and content[0]['text'] == '42' and own in content[-1]['text'], content)
content, failed = tool('td_code', pc=f'{own}:{PORT}', code='1/0')
check('errors come back from the other computer', failed and 'ZeroDivisionError' in content[0]['text'], content)
check('own name works as pc', code('1', pc=socket.gethostname().lower())[0] == '1')
check('unknown computer', tool('td_code', pc='no-such-computer', code='1')[1])
listed = tool('computers')[0][0]['text']
check('list of computers', socket.gethostname() in listed.splitlines()[0], listed)
print(listed)
check('list does not contain secrets', TOKEN not in listed and KEY not in listed)
check('the password is not a way in by itself', post(hello, {**GOOD, 'Authorization': f'Bearer {KEY}'})[0] == 401)
make = text_peers.key_from_password
check('same password written differently', make('Túnel  Cañón farola-remo') == make('tunel canon FAROLA remo') != make('tunel canon farola rema'))
check('short password refused', make('sol') is None and make('farola') and make('- - - - - - - - - - - -') is None)

# td_code
check('expression value', code('1 + 1') == ('2', False), code('1 + 1'))
check('print', code("print('hola ñ')") == ('hola ñ', False))
code('light_test_value = 41')
check('variables persist', code('light_test_value + 1')[0] == '42')
text, failed = code('a = 1\nb = a / 0')
check('error with its line', failed and 'line 2: b = a / 0' in text and 'ZeroDivisionError' in text, text)
check('syntax error', code('x = (')[1])
check('SystemExit is contained', code('raise SystemExit(3)')[1] and code('1')[0] == '1')
check('long output is cut', '[cut: 50000 characters' in code("print('x' * 50000, end='')")[0])
check('no code is an error', tool('td_code')[1])
content, failed = tool('td_code', steps=[{'code': 'f0 = absTime.frame'}, {'code': 'print(absTime.frame - f0)', 'delayFrames': 20}])
check('steps wait for frames', 20 <= int(content[0]['text'].splitlines()[-1]) <= 40, content)
content, failed = tool('td_code', steps=[{'code': '1/0'}, {'code': 'print("later")'}])
check('steps stop at an error', failed and 'later' not in content[0]['text'], content)

# Network, undo and captures of operators
code('''old = op('/light_test')
if old: old.destroy()''')
text, failed = code('''c = root.create(baseCOMP, 'light_test')
c.nodeX, c.nodeY = 1300, -600
n = c.create(noiseTOP, 'noise_source'); n.par.mono = False
n.par.outputresolution = 'custom'; n.par.resolutionw = 640; n.par.resolutionh = 360
r = c.create(rampTOP, 'ramp_vertical'); r.par.type = 'vertical'; r.nodeY = -200
s = c.create(sphereSOP, 'sphere_shape'); s.nodeY = -400; s.viewer = True
w = c.create(waveCHOP, 'wave_signal'); w.nodeY = -600
[o.name for o in c.children]''')
check('build a network', not failed and 'noise_source' in text, text)
check('change is in the undo list', 'MCP c = root.create' in code('[str(x) for x in ui.undo.undoStack][:3]')[0], code('[str(x) for x in ui.undo.undoStack][:3]'))
note = image('top', target='/light_test/noise_source')
check('TOP size in the note', '640x360' in note, note)
image('ramp', target='/light_test/ramp_vertical')
image('sop', target='/light_test/sphere_shape')
image('chop', target='/light_test/wave_signal')
check('empty COMP says it is black', 'completely black' in image('empty_comp', target='/light_test'))
if code("print(bool(op('/tdmcp')))")[0] == 'True':
    check('COMP with a viewer is not black', 'completely black' not in image('comp', target='/tdmcp'))
check('missing operator', tool('capture', target='/nope')[1])

# Several clients at once
answers = {}
threads = [threading.Thread(target=lambda i=i: answers.__setitem__(i, code(f'{i} * 10')[0])) for i in range(8)]
threads += [threading.Thread(target=lambda i=i, o=o: answers.__setitem__(i, tool('capture', target=o)[1]))
            for i, o in ((100, '/light_test/sphere_shape'), (101, '/light_test/wave_signal'))]
[t.start() for t in threads]
[t.join() for t in threads]
check('ten calls at once', all(answers.get(i) == str(i * 10) for i in range(8)) and not answers[100] and not answers[101], answers)

# Undo really removes what was created
code("root.create(nullTOP, 'null_undo_test')")
tool('td_code', steps=[{'code': 'run("ui.undo.undo()", delayFrames=1)'}, {'code': '1', 'delayFrames': 5}])
check('undo removes a new operator', code("print(op('/null_undo_test'))")[0] == 'None', code("print(op('/null_undo_test'))"))
code('''o = op('/null_undo_test')
if o: o.destroy()
op('/light_test').destroy()''')

# Windows and desktop
listing = tool('capture', window='list')[0][0]['text']
check('window list', 'TouchDesigner.exe' in listing and 'display 1' in listing, listing)
image('desktop', window='desktop')
image('display_1', window='display 1')
image('window', window=next(line.split(':')[0] for line in listing.splitlines() if 'TouchDesigner.exe' in line))
check('unknown window', tool('capture', window='no such window')[1])
check('target and window together', tool('capture', window='desktop', target='/')[1])

# Code that closes the undo block itself
text, failed = code('ui.undo.endBlock(); 7')
check('undo block closed by the code', not failed and text == '7', text)

# Live text
LIGHT = "next(c for c in root.findChildren(type=baseCOMP, name='td_tool_light*') if str(c.par.Status).startswith('On'))"
wrote = code('live_text_marker = 1')
time.sleep(2.5)
shown = code(f"import re; x = {LIGHT}.ext.LightToolExt.ScreenText; re.sub(r'\\{{#color[^}}]*\\}}', '', x)")[0]
check('live text shows the code', 'live_text_marker = 1' in shown and 'OUTPUT' in shown, shown)
check('live text is not stored in the project', 'live_text' not in code(
    f"{LIGHT}.op('container_screen/text_live').par.text.val")[0])
# Measured by TouchDesigner itself: any call made meanwhile would write on the screen.
code(f'''import builtins
nodes = [{LIGHT}] + {LIGHT}.findChildren()
def count():
    builtins.light_cooks = getattr(builtins, 'light_cooks', []) + [[o.totalCooks for o in nodes]]
run('args[0]()', count, delayFrames=600)
run('args[0]()', count, delayFrames=690)''')
time.sleep(13)
idle = code('import builtins; x = builtins.light_cooks; del builtins.light_cooks; [len(x), x[0] == x[1]]')[0]
check('nothing cooks when idle', idle == '[2, True]', idle)

# Speed
started = time.time()
for _ in range(20):
    code('1')
print(f'{(time.time() - started) * 50:.0f} ms per call')

# The local network must not see the port
for address in socket.gethostbyname_ex(socket.gethostname())[2]:
    if ADDRESS == '127.0.0.1' and address.startswith(('192.168.', '10.')):
        with socket.socket() as s:
            s.settimeout(3)
            check(f'closed on the local network ({address})', s.connect_ex((address, PORT)) != 0)
print(f'{sum(results)}/{len(results)} passed')
sys.exit(not all(results))
