"""What a person would see: a small terminal that keeps the characters, their colours and the cursor."""
import codecs, re, unicodedata

TOKEN = re.compile(r'\x1b\[([0-?]*)[ -/]*([@-~])|\x1b[\]_P^X].*?(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[^\[\]_P^X()]|[\r\n\b\t]|[^\x00-\x1f\x7f\x1b]+', re.S)
UNFINISHED = re.compile(r'\x1b(?:\[[0-?]*[ -/]*|[\]_P^X](?:(?!\x07|\x1b\\).)*|[()])?$', re.S)
FLAGS = {1: 'bold', 2: 'dim', 3: 'italic', 4: 'underline', 7: 'inverse', 9: 'strikethrough'}
OFF = {22: ('bold', 'dim'), 23: ('italic',), 24: ('underline',), 27: ('inverse',), 29: ('strikethrough',), 39: ('color',), 49: ('background',)}
PLAIN = {}
FRAME_START, FRAME_END = b'\x1b[?2026h', b'\x1b[?2026l'


def is_flag(c):
    return '\U0001f1e6' <= c <= '\U0001f1ff'


def width(c):
    if c < '\u0300':
        return 1
    if unicodedata.combining(c) or c in '\u200b\u200d\ufe0e\ufe0f' or unicodedata.category(c) in ('Mn', 'Me', 'Cf'):
        return 0
    return 2 if unicodedata.east_asian_width(c) in 'WF' or is_flag(c) else 1


class Screen:
    def __init__(self, columns, rows):
        self.columns, self.rows, self.row, self.column = columns, rows, 0, 0
        self.style, self.wrap, self.rest, self.decoder = PLAIN, True, '', codecs.getincrementaldecoder('utf-8')('replace')
        self.pending, self.ready, self.clock, self.wanted = bytearray(), 0, 0, None
        self.stepping = False
        self.arrivals = []  # [bytes still pending up to here, time]
        self.cells = [self.blank() for _ in range(rows)]

    def blank(self):
        return [(' ', PLAIN, 0)] * self.columns  # A character, its style, and when it was written

    def feed(self, chunk, at=0):
        """Pi clears and draws in one go, between two marks. A person never sees half of that, so it waits here for the end."""
        searched = len(self.pending) - len(FRAME_END)
        self.pending += chunk
        self.arrivals.append((len(self.pending), at))
        while (start := self.pending.find(FRAME_START, self.ready)) >= 0:
            self.ready = start
            end = self.pending.find(FRAME_END, max(searched, start))
            if end < 0:
                return
            self.ready = end + len(FRAME_END)
        cut = next((n for n in range(len(FRAME_START) - 1, 0, -1) if self.pending.endswith(FRAME_START[:n])), 0)
        self.ready = max(self.ready, len(self.pending) - cut)

    def frames(self):
        """Draws one frame at a time, because some are only visible for a moment. Yields when each arrived."""
        while self.ready:
            self.stepping = False
            end = self.pending.find(FRAME_END, 0, self.ready)
            end = end + len(FRAME_END) if end >= 0 else self.ready
            at = next(at for length, at in self.arrivals if length >= end)
            self.draw(end)
            self.stepping = True  # Looking at this frame must not draw the next one.
            yield at
        self.stepping = False

    def mark(self):
        """For `drawn`."""
        self.draw()
        self.clock += 1
        return self.clock

    def drawn(self, start, end, since):
        """Whether a part of the text was written since a mark."""
        begin = 0
        for line in self.cells:
            after = begin + len(self.line(line)) + 1
            if begin < end and after > start:
                at = begin
                for c, _, clock in line:
                    if clock >= since and c.strip() and at < end and at + len(c) > start:
                        return True
                    at += len(c)
            begin = after
        return False

    def resize(self, columns, rows):
        """Pi clears the screen and draws it again. Until then, a person sees the old one."""
        self.draw()
        self.wanted = columns, rows

    def text(self):
        self.draw()
        return '\n'.join(map(self.line, self.cells))

    @staticmethod
    def line(cells):
        return ''.join(cell[0] for cell in cells).rstrip()

    def describe(self):
        """Lines, and the pieces of each as [column, text, style]."""
        text, styled = self.text(), []
        for line in self.cells:
            pieces, whole = [], True
            for column, (c, style, _) in enumerate(line):
                if not c:
                    continue
                if pieces and pieces[-1][2] == style and whole:
                    pieces[-1][1] += c
                else:
                    pieces.append([column, c, style])
                whole = len(c) == 1 and c < '\u1100'  # After others, columns and text no longer match.
            styled.append(pieces)
        return dict(lines=text.split('\n'), styled=styled, cursor=dict(row=self.row, column=self.column))

    def draw(self, end=None):
        """Works off what has arrived. Only when somebody looks, because it takes time."""
        if not self.ready or self.stepping:
            return
        end = end or self.ready
        data = self.rest + self.decoder.decode(self.pending[:end])
        del self.pending[:end]
        self.ready -= end
        self.arrivals = [(length - end, at) for length, at in self.arrivals if length > end]
        cut = UNFINISHED.search(data)
        self.rest, data = (data[cut.start():], data[:cut.start()]) if cut and len(data) - cut.start() < 100_000 else ('', data)
        for token in TOKEN.finditer(data):
            if token[2]:
                self.control(token[1], token[2])
            elif token[0][0] == '\x1b':
                pass  # Titles, links, images and character sets
            elif token[0] == '\n':
                self.down()
            elif token[0] == '\r':
                self.column = 0
            elif token[0] == '\b':
                self.column = max(0, self.column - 1)
            elif token[0] == '\t':
                self.column = min(self.columns - 1, (self.column // 8 + 1) * 8)
            else:
                self.put(token[0])

    def down(self):
        if self.row < self.rows - 1:
            self.row += 1
        else:
            self.cells = self.cells[1:] + [self.blank()]

    def put(self, text):
        if text.isascii() and self.column + len(text) <= self.columns:
            self.cells[self.row][self.column:self.column + len(text)] = [(c, self.style, self.clock) for c in text]
            self.column += len(text)
            return
        joined = False
        for c in text:
            wide = 0 if joined or self.extends(c) else width(c)
            joined = c == '\u200d'
            line = self.cells[self.row]
            if not wide:
                at = max(0, self.column - 1)
                while at and not line[at][0]:
                    at -= 1
                line[at] = (line[at][0] + c, line[at][1], self.clock)
                if c == '\ufe0f' and at == self.column - 1 and self.column < self.columns:  # The emoji form is wide.
                    line[self.column] = ('', self.style, self.clock)
                    self.column += 1
                continue
            if self.column + wide > self.columns:
                if not self.wrap:
                    self.column = self.columns - wide
                else:
                    self.column = 0
                    self.down()
                    line = self.cells[self.row]
            line[self.column] = (c, self.style, self.clock)
            if wide == 2:
                line[self.column + 1] = ('', self.style, self.clock)
            self.column += wide

    def extends(self, c):
        """Skin tones, the second half of a flag, and Korean letters that join the one before."""
        if not self.column or c < '\u1160':
            return False
        before = self.cells[self.row][max(0, self.column - 2)][0]
        return '\U0001f3fb' <= c <= '\U0001f3ff' or '\u1160' <= c <= '\u11ff' or is_flag(c) and len(before) == 1 and is_flag(before)

    def control(self, given, final):
        if given[:1] in ('?', '>', '<', '='):
            if final in 'hl' and given == '?7':
                self.wrap = final == 'h'
            elif final in 'hl' and given == '?1049':
                self.cells, self.row, self.column = [self.blank() for _ in range(self.rows)], 0, 0
            return
        if final == 'm':
            self.paint(given)
            return
        numbers = [int(n) if n.isdigit() else 0 for n in given.split(';')]
        n = max(1, numbers[0])
        self.column = min(self.column, self.columns - 1)
        if final in 'Hf':
            self.row = min(self.rows, n) - 1
            self.column = min(self.columns, max(1, numbers[1]) if len(numbers) > 1 else 1) - 1
        elif final == 'A':
            self.row = max(0, self.row - n)
        elif final == 'B':
            self.row = min(self.rows - 1, self.row + n)
        elif final == 'C':
            self.column = min(self.columns - 1, self.column + n)
        elif final == 'D':
            self.column = max(0, self.column - n)
        elif final == 'G':
            self.column = min(self.columns, n) - 1
        elif final in 'JK':
            self.erase(final, numbers[0])

    def erase(self, final, mode):
        if final == 'J' and mode == 2 and self.wanted:
            (self.columns, self.rows), self.wanted = self.wanted, None
            self.cells = [self.blank() for _ in range(self.rows)]
            self.row, self.column = min(self.row, self.rows - 1), min(self.column, self.columns - 1)
            return
        line, blank = self.cells[self.row], self.blank()
        if mode in (0, 1):
            keep_left = mode == 0
            self.cells[self.row] = line[:self.column] + blank[self.column:] if keep_left else blank[:self.column + 1] + line[self.column + 1:]
            others = (range(self.row + 1, self.rows) if keep_left else range(self.row)) if final == 'J' else ()
        else:
            others = range(self.rows) if final == 'J' else (self.row,)
        for row in others:
            self.cells[row] = self.blank()

    def paint(self, given):
        """Colours are a number of the palette, such as "42", or "#rrggbb"."""
        numbers, style = [int(n) if n.isdigit() else 0 for n in re.split('[;:]', given)], dict(self.style)
        while numbers:
            n = numbers.pop(0)
            if n == 0:
                style = {}
            elif n in FLAGS:
                style[FLAGS[n]] = True
            elif n in OFF:
                for name in OFF[n]:
                    style.pop(name, None)
            elif n in (38, 48):
                kind = numbers.pop(0) if numbers else 0
                count = 3 if kind == 2 else 1
                parts, numbers = numbers[:count], numbers[count:]
                style['color' if n == 38 else 'background'] = '#' + ''.join(f'{p:02x}' for p in parts) if kind == 2 else str(*parts[:1])
            elif n // 10 in (3, 4, 9, 10) and n % 10 < 8:
                style['color' if n // 10 in (3, 9) else 'background'] = str(n % 10 + (8 if n >= 90 else 0))
        self.style = style or PLAIN
