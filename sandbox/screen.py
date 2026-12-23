"""What a person would see: a small terminal that keeps the characters, their colours and the cursor."""
import re, unicodedata

TOKEN = re.compile(r'\x1b\[([0-?]*)[ -/]*([@-~])|\x1b[\]_P^X].*?(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[^\[\]_P^X()]|[\r\n\b\t]|[^\x00-\x1f\x7f\x1b]+', re.S)
UNFINISHED = re.compile(r'\x1b(?:\[[0-?]*[ -/]*|[\]_P^X](?:(?!\x07|\x1b\\).)*|[()])?$', re.S)
FRAME_START, FRAME_END = '\x1b[?2026h', '\x1b[?2026l'
FLAGS = {1: 'bold', 2: 'dim', 3: 'italic', 4: 'underline', 7: 'inverse', 9: 'strikethrough'}
OFF = {22: ('bold', 'dim'), 23: ('italic',), 24: ('underline',), 27: ('inverse',), 29: ('strikethrough',), 39: ('color',), 49: ('background',)}


def width(c):
    if c < '\u0300':
        return 1
    if unicodedata.category(c) in ('Mn', 'Me', 'Cf'):
        return 0
    return 2 if unicodedata.east_asian_width(c) in 'WF' else 1


class Screen:
    def __init__(self, columns, rows):
        self.columns, self.rows, self.row, self.column = columns, rows, 0, 0
        self.style, self.wrap, self.pending, self.clock = {}, True, [], 0
        self.cells = [self.blank() for _ in range(rows)]  # A character and its style. The second cell of a wide one is empty.
        self.written = [0] * rows  # When each line was last drawn

    def blank(self):
        return [(' ', {})] * self.columns

    def feed(self, text):
        self.pending.append(text)  # Drawing takes time, so it waits until somebody looks.

    def mark(self):
        """Lines drawn from now on are `drawn_since` this mark."""
        self.draw()
        self.clock += 1
        return self.clock

    def drawn_since(self, mark, first, last):
        return any(clock >= mark for clock in self.written[first:last + 1])

    def text(self):
        self.draw()
        return '\n'.join(''.join(c for c, _ in line).rstrip() for line in self.cells)

    def describe(self):
        return dict(lines=self.text().split('\n'), cells=self.cells, cursor=dict(row=self.row, column=self.column))

    def resize(self, columns, rows):
        self.draw()
        self.columns, self.rows = columns, rows
        self.cells = [(line + self.blank())[:columns] for line in self.cells[:rows]] + [self.blank() for _ in range(rows - len(self.cells))]
        self.written = (self.written + [0] * rows)[:rows]
        self.row, self.column = min(self.row, rows - 1), min(self.column, columns - 1)

    def draw(self):
        # Pi clears and draws in one go, between two marks. A person never sees half of that.
        data = ''.join(self.pending)
        end = data.rfind(FRAME_START)
        if end <= data.rfind(FRAME_END):
            cut = UNFINISHED.search(data)
            end = cut.start() if cut else len(data)
        self.pending = [data[end:]]
        for token in TOKEN.finditer(data, 0, end):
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
            self.written = self.written[1:] + [self.clock]

    def put(self, text):
        if text.isascii() and self.column + len(text) <= self.columns:
            self.cells[self.row][self.column:self.column + len(text)] = [(c, self.style) for c in text]
            self.column += len(text)
            self.written[self.row] = self.clock
            return
        for c in text:
            size = width(c)
            if not size:
                self.join(c)
                continue
            if self.column + size > self.columns:
                if self.wrap:
                    self.column = 0
                    self.down()
                else:
                    self.column = self.columns - size
            self.cells[self.row][self.column:self.column + size] = [(c, self.style), ('', self.style)][:size]
            self.written[self.row] = self.clock
            self.column += size

    def join(self, c):
        """Accents, and the mark that makes a symbol such as ⚠️ a wide emoji."""
        line, at = self.cells[self.row], max(0, self.column - 1)
        if c == '\ufe0f' and line[at][0] and self.column < self.columns:
            line[self.column] = ('', self.style)
            self.column += 1
        elif not line[at][0]:
            at -= 1
        line[at] = (line[at][0] + c, line[at][1])

    def control(self, given, final):
        if given == '?7' and final in 'hl':
            self.wrap = final == 'h'
        if given[:1] in ('?', '>', '<', '='):
            return
        if final == 'm':
            return self.paint(given)
        numbers = [int(n) if n.isdigit() else 0 for n in given.split(';')]
        n = max(1, numbers[0])
        if final in 'Hf':
            self.row, self.column = min(self.rows, n) - 1, min(self.columns, max(1, numbers[1]) if len(numbers) > 1 else 1) - 1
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
        """mode 0: from the cursor on. 1: up to the cursor. 2: everything."""
        line, blank, at = self.cells[self.row], self.blank(), self.column
        self.cells[self.row] = line[:at] + blank[at:] if mode == 0 else blank[:at + 1] + line[at + 1:] if mode == 1 else blank
        if final == 'J':
            for row in range(self.row + 1 if mode == 0 else 0, self.row if mode == 1 else self.rows):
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
                rgb = numbers[:1] == [2]
                parts, numbers = numbers[1:4 if rgb else 2], numbers[4 if rgb else 2:]
                style['color' if n == 38 else 'background'] = '#' + ''.join(f'{p:02x}' for p in parts) if rgb else str(*parts)
            elif n // 10 in (3, 4, 9, 10) and n % 10 < 8:
                style['color' if n // 10 in (3, 9) else 'background'] = str(n % 10 + (8 if n >= 90 else 0))
        self.style = style
