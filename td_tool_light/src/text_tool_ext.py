"""TouchDesigner side of td_tool_light: starts the server and runs its work on the main thread."""
import ast
import contextlib
import io
import os
import re
import secrets
import socket
import sys
import threading
import traceback
from queue import Empty, SimpleQueue

import td
import tdu

CALL_TIMEOUT = 300   # seconds a client waits for TouchDesigner
MAX_OUTPUT = 30000   # characters returned by one call
DIM_FRAMES = 300     # frames the robot stays dimmed after the last text
VIEWER_FRAMES = 12   # frames the Op Viewer TOP needs to draw a new operator
SAVED, NOT_SET = 'Saved on this computer', 'Not set'


class Job:
    """One piece of work: a generator that yields how many frames to wait."""

    def __init__(self, work):
        self.work, self.wait = work, 0
        self.started = self.cancelled = False
        self.result = self.error = None
        self.done = threading.Event()


class LightToolExt:

    def __init__(self, ownerComp):
        self.ownerComp = ownerComp
        self._server = None
        self._queue, self._jobs = SimpleQueue(), []
        self._viewer_busy = False
        self._names = None
        self._frame = 0
        self._captures = SimpleQueue()
        self._screen = ownerComp.op('text_screen').module.Screen()
        self._screen_text, self._dimmed, self._dim_until = tdu.Dependency(''), tdu.Dependency(False), 0
        # A re-initialised extension must close the server that the previous one left open.
        self._servers = sys.__dict__.setdefault('_td_tool_light_servers', {})
        self._close_server()
        self.Update()

    def onDestroyTD(self):
        self._close_server()

    # ------------------------------------------------------------ server

    def _close_server(self):
        previous = self._servers.pop(self.ownerComp.id, None)
        if previous:
            previous.stop()
        self._server = None

    def Update(self):
        """Start, stop or restart the server to match the parameters."""
        self._close_server()
        par = self.ownerComp.par
        par.Passwordstatus = SAVED if self._key() else NOT_SET
        if not par.Active.eval():
            par.Status = 'Off'
            return
        module = self.ownerComp.op('text_server').module
        host = socket.gethostname()
        self._error_type = module.ToolError
        self._server = module.LightServer(
            int(par.Port.eval()), self._token(), self._key(), bool(par.Remote.eval()), bool(par.Localnetwork.eval()), self._submit,
            f'TouchDesigner {td.app.build} on the computer "{host}", project {td.project.name}. '
            'To work on another computer pass its name as `pc`; the computers tool lists them. '
            'Check which computer and project you are on before changing anything.', self._captures.put,
            self.ownerComp.op('text_peers').module, td.project.name, str(td.app.build))
        self._servers[self.ownerComp.id] = self._server
        self._server.start()
        par.Status = 'Starting'
        self._schedule(self._server)

    def _schedule(self, server):
        # TDResources keeps running when the timeline is paused.
        td.run('args[0](args[1])', self._pump, server, delayFrames=1, delayRef=td.op.TDResources)

    def _pump(self, server):
        """Once per frame: take new work and move every running job forward."""
        if server is not self._server:
            return
        self._schedule(server)
        with contextlib.suppress(Empty):
            while True:
                self._jobs.append(self._queue.get_nowait())
        for job in list(self._jobs):
            if job.cancelled and not job.started:
                self._jobs.remove(job)
            elif job.wait > 0:
                job.wait -= 1
            else:
                self._advance(job)
        self._draw()
        self._frame += 1
        if self._frame % 30 == 0:
            server.project = td.project.name
            if self.ownerComp.par.Status.eval() != server.status:
                self.ownerComp.par.Status = server.status

    def _advance(self, job):
        job.started = True
        try:
            job.wait = max(0, int(next(job.work)) - 1)
            return
        except StopIteration as e:
            job.result = e.value
        except Exception as e:
            job.error = e
        self._jobs.remove(job)
        job.done.set()

    def _submit(self, kind, args):
        """Called from a server thread: run the work on the main thread and wait for it."""
        job = Job((self._code if kind == 'code' else self._operator_pixels)(args))
        self._queue.put(job)
        if not job.done.wait(CALL_TIMEOUT):
            job.cancelled = True
            raise self._error_type(
                f'No answer after {CALL_TIMEOUT} s. The code is still running in TouchDesigner.' if job.started else
                f'TouchDesigner did not start this in {CALL_TIMEOUT} s, so it was cancelled. It may be busy or showing a dialog.')
        if job.error:
            raise job.error
        return job.result

    # ------------------------------------------------------------ live text

    @property
    def ScreenText(self):
        """Read by text_live. An expression, so the code is never saved in the project."""
        return self._screen_text.val

    @property
    def Dimmed(self):
        """True while text is appearing and shortly after, so it can be read over the robot."""
        return self._dimmed.val

    def _draw(self):
        live = self.ownerComp.par.Livetext.eval()
        with contextlib.suppress(Empty):
            while True:
                name = self._captures.get_nowait()
                if live:
                    self._screen.command(name)
        if self._frame % 2 == 0 and live:
            text = self._screen.step()
            if text is not None:
                self._screen_text.val = text
                self._dim_until = self._frame + DIM_FRAMES
        dimmed = self._frame < self._dim_until
        if self._dimmed.peekVal != dimmed:
            self._dimmed.val = dimmed

    def _clear_screen(self):
        self._screen = self.ownerComp.op('text_screen').module.Screen()
        self._screen_text.val, self._dim_until = '', 0

    # ------------------------------------------------------------ td_code

    def _namespace(self):
        if self._names is None:
            self._names = {}
            for name in dir(td):
                if not name.startswith('__'):
                    with contextlib.suppress(Exception):
                        self._names[name] = getattr(td, name)
            self._names.update(__name__='td_code', me=self.ownerComp, parent=self.ownerComp.parent,
                               mod=self.ownerComp.mod, td=td)
        return self._names

    def _code(self, args):
        steps = args.get('steps')
        if not steps:
            if not args.get('code'):
                raise self._error_type('Give code or steps.')
            steps = [{'code': args['code']}]
        report = []
        for number, step in enumerate(steps, 1):
            delay = int(step.get('delayFrames') or 0)
            if delay > 0:
                yield delay
            live = self.ownerComp.par.Livetext.eval()
            if live:
                self._screen.code(step['code'])
            text, failed = self._run(step['code'])
            if live:
                self._screen.output(text, failed)
            report.append(f'[step {number}]\n{text}' if len(steps) > 1 else text)
            if failed:
                break
        text = '\n'.join(report)
        if len(text) > MAX_OUTPUT:
            text = f'{text[:MAX_OUTPUT]}\n[cut: {len(text)} characters in total, print less]'
        return text, failed

    def _run(self, code):
        names, output, failed = self._namespace(), io.StringIO(), False
        title = next((line.strip() for line in code.splitlines() if line.strip()), '')[:48]
        td.ui.undo.startBlock(f'MCP {title}')
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                tree = ast.parse(code, '<td_code>')
                last = ast.Expression(tree.body.pop().value) if tree.body and isinstance(tree.body[-1], ast.Expr) else None
                exec(compile(tree, '<td_code>', 'exec'), names)
                if last:
                    value = eval(compile(last, '<td_code>', 'eval'), names)
                    if value is not None:
                        print(value if isinstance(value, str) else repr(value))
        except BaseException as e:  # sys.exit() in the code must not close TouchDesigner
            failed = True
            lines = code.splitlines()
            output.write('Error, most recent call last:\n')
            for frame in traceback.extract_tb(e.__traceback__):
                if frame.filename == '<td_code>':
                    source = lines[frame.lineno - 1].strip() if 0 < frame.lineno <= len(lines) else ''
                    output.write(f'  line {frame.lineno}: {source}\n')
                elif frame.filename != __file__ and 'text_tool_ext' not in frame.filename:
                    output.write(f'  {frame.filename}:{frame.lineno} in {frame.name}\n')
            output.write(''.join(traceback.format_exception_only(type(e), e)))
        finally:
            with contextlib.suppress(td.tdError):  # Some operations close the undo block themselves.
                td.ui.undo.endBlock()
        return output.getvalue().rstrip() or 'Done, nothing printed.', failed

    # ------------------------------------------------------------ capture

    def _operator_pixels(self, args):
        import numpy
        target = td.op(args['target'])
        if target is None:
            raise self._error_type(f"No operator at {args['target']}")
        note = f'{target.path} ({target.OPType})'
        if target.isTOP:
            data = target.numpyArray()
            note += f' {target.width}x{target.height}'
        else:
            while self._viewer_busy:
                yield 1
            self._viewer_busy = True
            viewer = self.ownerComp.op('opviewer_capture')
            try:
                viewer.par.opviewer = target.path
                for _ in range(VIEWER_FRAMES):
                    viewer.cook(force=True)
                    yield 1
                data = viewer.numpyArray()
            finally:
                viewer.par.opviewer = ''
                self._viewer_busy = False
        if data is None:
            raise self._error_type(f'{target.path} has no image to capture.')
        problems = target.errors() or target.warnings()
        if problems:
            note += f'\n{problems}'
        if data.dtype != numpy.uint8:
            low, high = float(numpy.nanmin(data[..., :3])), float(numpy.nanmax(data[..., :3]))
            if low < 0 or high > 1.001:
                note += f'\nValues go from {low:.3g} to {high:.3g}; the image is clipped to 0-1.'
            data = (numpy.nan_to_num(data).clip(0, 1) * 255 + 0.5).astype(numpy.uint8)
        if not data[..., :3].any():
            note += '\nThe image is completely black.'
        if data.shape[2] < 3:
            data = numpy.repeat(data[..., :1], 3, axis=2)
        return numpy.ascontiguousarray(data[::-1, :, 2::-1]), note  # bottom-up RGB to top-down BGR

    # ------------------------------------------------------------ password and commands

    def _file(self, name, text=None):
        """Read or write a file of this computer. Nothing secret is kept in the project, so sharing it shares nothing."""
        path = os.path.join(os.environ['LOCALAPPDATA'], 'td_tool_light', name)
        if text is None:
            if not os.path.exists(path):
                return ''
            with open(path, encoding='utf-8') as f:
                return f.read().strip()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return text

    def _token(self):
        """What Claude Code uses to enter this computer only. Made once and independent of the password."""
        saved = self._file('token.txt')
        return saved if len(saved) >= 32 else self._file('token.txt', secrets.token_urlsafe(32))

    def _key(self):
        """Made from the password. The password itself is never saved."""
        return self._file('password.key')

    def _set_password(self, password):
        par = self.ownerComp.par
        par.Password = ''  # Never leave it in the project.
        key = self.ownerComp.op('text_peers').module.key_from_password(password)
        if key:
            self._file('password.key', key)
            if self._server:
                self._server.key = key
                self._server.sessions.reset()
        par.Passwordstatus = SAVED if key else 'Not changed: use at least 4 letters or numbers'

    def _command(self, remote):
        par = self.ownerComp.par
        name, address = par.Servername.eval(), '127.0.0.1'
        if remote:
            module = self.ownerComp.op('text_server').module
            found = (module.tailscale_addresses() if par.Remote.eval() else []) + (
                module.local_addresses() if par.Localnetwork.eval() else [])
            if not found:
                return None
            address = found[0]
            name += '_' + re.sub(r'[^a-z0-9]+', '_', socket.gethostname().lower()).strip('_')
        return (f'claude mcp add --transport http --scope user {name} http://{address}:{int(par.Port.eval())}/mcp '
                f'--header "Authorization: Bearer {self._token()}"')

    def OnValue(self, name):
        if name in ('Active', 'Port', 'Remote', 'Localnetwork'):
            self.Update()
        elif name == 'Livetext':
            self._clear_screen()
        elif name == 'Password':
            password = self.ownerComp.par.Password.eval()
            if password:
                self._set_password(password)

    def OnPulse(self, name):
        if name in ('Copylocal', 'Copyremote'):
            command = self._command(name == 'Copyremote')
            if command:
                td.ui.clipboard = command
            td.ui.status = 'Command copied' if command else 'Turn on Tailscale or Local Network first'
