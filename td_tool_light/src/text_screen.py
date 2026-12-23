"""Small terminal: colours the code that Claude sends and types it out. Pure Python, drawn by one Text TOP."""
import keyword
import re

COLUMNS, ROWS = 44, 23
MAX_CODE, MAX_OUTPUT = 1600, 500   # characters shown of each call
TYPING_STEPS = 25                  # higher types more slowly

COLORS = {'plain': (225, 228, 222), 'mark': (150, 156, 164), 'keyword': (112, 165, 255), 'call': (100, 215, 170),
          'string': (243, 146, 36), 'number': (180, 140, 255), 'comment': (120, 126, 132), 'title': (250, 190, 100),
          'output': (175, 188, 182), 'error': (255, 110, 95)}
TOKENS = re.compile(r'''(?P<comment>\#[^\n]*)|(?P<string>[rbfuRBFU]{0,2}(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'))'''
                    r'''|(?P<word>[^\W\d]\w*)|(?P<number>\d[\w.]*)|(?P<plain>\s+)|(?P<mark>.)''', re.S)


def _coloured(code):
    for match in TOKENS.finditer(code):
        kind, text = match.lastgroup, match.group()
        if kind == 'word':
            kind = 'keyword' if keyword.iskeyword(text) else 'call' if code[match.end():match.end() + 1] == '(' else 'plain'
        yield kind, text


class Screen:

    def __init__(self):
        self.lines = [[]]    # each line is a list of (colour, text)
        self.typed = 0       # characters of `lines` already visible
        self.total = 0

    def _add(self, kind, text):
        for i, part in enumerate(text.expandtabs(4).split('\n')):
            if i:
                self.lines.append([])
            while part:
                room = COLUMNS - sum(len(t) for _, t in self.lines[-1])
                if room <= 0:
                    self.lines.append([])
                    continue
                self.lines[-1].append((kind, part[:room]))
                self.total += len(part[:room])
                part = part[room:]

    def _title(self, text):
        self._add('title', ('\n\n' if self.total else '') + text + '\n')

    def _finish(self):
        """Complete what is still being typed, so that the screen never falls behind Claude."""
        self.lines = self.lines[-ROWS:]  # Only the last screenful is worth keeping.
        self.total = self.typed = sum(len(t) for line in self.lines for _, t in line)

    def code(self, code):
        self._finish()
        self._title('COMMAND')
        for kind, text in _coloured(code.strip('\n')[:MAX_CODE]):
            self._add(kind, text)
        if len(code) > MAX_CODE:
            self._add('comment', '\n...')

    def command(self, text):
        self._finish()
        self._title('CAPTURE')
        self._add('plain', text[:MAX_OUTPUT])

    def output(self, text, failed):
        self._title('ERROR' if failed else 'OUTPUT')
        self._add('error' if failed else 'output', text[:MAX_OUTPUT] + ('\n...' if len(text) > MAX_OUTPUT else ''))

    def step(self):
        """Type a little more. Returns the text to draw, or None when there is nothing new."""
        if self.typed >= self.total:
            return None
        self.typed = min(self.total, self.typed + max(3, (self.total - self.typed) // TYPING_STEPS + 1))
        left, visible = self.typed, []
        for line in self.lines:
            shown = []
            for kind, text in line:
                if left <= 0:
                    break
                shown.append((kind, text[:left]))
                left -= len(text)
            visible.append(shown)
            if left <= 0:
                break
        done = self.typed >= self.total
        if done:
            self._finish()
        return '\n'.join(self._format(line) for line in visible[-ROWS:]) + ('' if done else '{#color(250,245,234)}_')

    @staticmethod
    def _format(line):
        # A code such as {#color()} inside Claude's own text must be drawn, not obeyed.
        return ''.join('{#color(%d,%d,%d)}%s' % (*COLORS[kind], text.replace('\\', '\\\\').replace('{#', '{ #'))
                       for kind, text in line)
