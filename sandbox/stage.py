"""Does what a scenario inside Pi asks for: presses keys, watches the screen, and types in between."""
import codecs, io, select
from dataclasses import dataclass
from typing import Callable
from driver import BACKSPACE, CLEAR_INPUT, PAGE_UP, SCROLL_TO_END, Failed, Frozen, now, regex, require_life
from screen import Screen

KEPT = 200_000  # Characters of raw output


class Typing:
    """Edits the prompt ten times a second. A long freeze costs every edit that was due in it."""

    def __init__(self, scroll):
        self.scroll, self.due, self.count = scroll, now() + .1, 0
        self.edits, self.resizes, self.scrolls, self.delays = [], [], [], []

    def catch_up(self):
        end = now()
        while self.due <= end:
            self.delays.append((end - self.due) * 1000)
            self.due += .1

    def edit(self, t, timeout):
        self.count += 1
        text = f'q{self.count:04d}x'
        self.edits += [t.paint(text.encode(), text, timeout), t.paint(BACKSPACE + b'z', text[:-1] + 'z', timeout)]
        t.write(CLEAR_INPUT)
        if self.count % 8 == 2:
            self.resizes.append(t.resize(timeout))
        if self.scroll and self.count % 3 == 1:
            self.scrolls.append(t.timed(lambda: t.write(PAGE_UP), lambda: t.until(
                lambda: self.scroll.search(t.text()), f'/{self.scroll.pattern}/ after paging up', timeout)))
            t.write(SCROLL_TO_END)
        self.catch_up()

    def finish(self):
        self.catch_up()
        return dict(samples=self.edits, scrolls=self.scrolls, longest=self.edits + self.resizes + self.scrolls + self.delays)


@dataclass
class Wait:
    """Something a scenario waits for. The driver goes on typing meanwhile."""
    id: int
    look: Callable
    what: str
    began: float
    end: float


class Stage:
    """Plays one part of a scenario. The terminal tells it what Pi writes, and about a new size."""

    def __init__(self, t, spec):
        self.t, self.timeout, self.typing, self.waits = t, spec['timeout'], None, []
        self.shown, self.seen = set(), set()  # Texts that a press has shown, patterns that were on the screen
        self.observed = False
        self.unarmed = not spec['extensions']  # --prove: one failure is all it has to show.
        huge = bool(spec['nodeArgs'])  # A huge session can block Pi for long.
        self.freeze, self.patience = 60 if huge else 5, 3 if spec['swallowKeys'] or self.unarmed else 60 if huge else 10
        self.screen, self.raw, self.decoder = Screen(t.width, t.rows), io.StringIO(), codecs.getincrementaldecoder('utf-8')('replace')
        t.viewer = self

    def play(self, op, done):
        """Returns what the scenario measured."""
        t, end, heartbeat = self.t, now() + self.timeout, now() + 1
        t.send(op)
        while not (finished := t.take(done)):
            if request := t.take('do'):
                self.answer(request)
                heartbeat = now() + 1
            elif self.typing and now() >= self.typing.due:
                self.typing.edit(t, self.timeout)
            elif now() > end:
                waiting = t.ask('ping', 'pong', self.freeze)['waiting']
                raise Failed(f'the scenario did not finish within {self.timeout} seconds' + (f", waiting for {', '.join(waiting)}" if waiting else ''))
            elif not self.typing and now() > heartbeat:  # Typing notices a freeze itself.
                require_life(t, 'It was busy with the scenario', self.freeze)
                heartbeat = now() + 1
                if self.unarmed and t.logged()[1]:
                    raise Failed('the scenario failed without the extension, as it should')
            else:
                t.pump()
            for wait in [w for w in self.waits if now() > w.end]:
                self.waits.remove(wait)
                t.send('answer', id=wait.id, error=f'timed out waiting for {wait.what}. Screen:\n{self.screen.text().strip()[-1500:]}')
        return finished

    def answer(self, request):
        before, typing = now(), self.typing
        try:
            answer = getattr(self, 'do_' + request['do'])(request['id'], **request['args'])
        except Failed as error:
            require_life(self.t, error)
            answer = dict(error=str(error))
        if typing:  # It couldn't type meanwhile. Pi's own clock still notices a freeze.
            typing.due += now() - before
        if answer is not None:
            self.t.send('answer', id=request['id'], **answer)

    # Waiting

    def hear(self, chunk):
        text = self.decoder.decode(chunk)
        self.screen.feed(text)
        self.raw.write(text)
        if self.raw.tell() > 2 * KEPT:
            self.keep_output(self.raw.getvalue()[-KEPT:])
        # Drawing takes time. Reading late what comes next would make Pi look slow.
        if self.waits and not select.select([self.t.fd], [], [], 0)[0]:
            for wait in self.waits[:]:
                self.look(wait)

    def look(self, wait):
        if wait.look():
            self.observed = True
            self.waits.remove(wait)
            self.t.send('answer', id=wait.id, ms=max(0, self.t.heard_at - wait.began) * 1000)

    def wait(self, id, look, what, within):
        wait = Wait(id, look, what, now(), now() + (within or self.patience))
        self.waits.append(wait)
        return wait

    def on_screen(self, pattern):
        found = bool(regex(pattern).search(self.screen.text()))
        if found:
            self.seen.add(pattern['source'])
        return found

    def drawn(self, pattern, fresh):
        """Finds text in lines that are drawn from now on."""
        rx, mark = regex(pattern), self.screen.mark()
        def look():
            text = self.screen.text()
            for m in rx.finditer(text):
                rows = text.count('\n', 0, m.start()), text.count('\n', 0, m.end())
                if self.screen.drawn_since(mark, *rows) and not (fresh and m[0] in self.shown):
                    self.seen.add(pattern['source'])
                    return m[0]
        return look

    # What a scenario can ask for

    def do_prompt(self, _, text):
        # As a paste, because typing would open completions, and they take the enter key.
        self.t.write(b'\x05' + CLEAR_INPUT + f'\x1b[200~{text}\x1b[201~\r'.encode())
        return {}

    def do_write(self, _, data):
        self.t.write(data.encode())
        return {}

    def do_press(self, id, data, shows=None, gone=None, fresh=False, within=None):
        if gone and not self.on_screen(gone):
            raise Failed(f"/{gone['source']}/ was not on the screen before the key")
        drawn = self.drawn(shows, fresh) if shows else lambda: ''
        def look():
            found = drawn()
            if found is None or gone and self.on_screen(gone):
                return False
            self.shown.add(found)
            return True
        what = ' and '.join(f"/{rx['source']}/ {where}" for rx, where in ((shows, 'on the screen'), (gone, 'to disappear')) if rx)
        self.wait(id, look, what, within)
        self.t.write(data.encode())

    def do_see(self, id, shows, within=None):
        self.look(self.wait(id, lambda: self.on_screen(shows), f"/{shows['source']}/ on the screen", within))

    def do_gone(self, id, shown, within=None):
        if not self.on_screen(shown) and shown['source'] not in self.seen:
            raise Failed(f"/{shown['source']}/ was never on the screen. Wait for it with sees first")
        self.look(self.wait(id, lambda: not self.on_screen(shown), f"/{shown['source']}/ to disappear", within))

    def keep_output(self, text):
        self.raw = io.StringIO()
        self.raw.write(text)

    def do_output(self, id, written, within=None):
        rx = regex(written)
        def look():
            text = self.raw.getvalue()
            found = rx.search(text)
            if found:
                self.keep_output(text[found.end():])
            return found
        self.look(self.wait(id, look, f"/{written['source']}/ in the output", within))

    def do_screen(self, _):
        while select.select([self.t.fd], [], [], 0)[0]:  # Pi wrote it before it asked.
            self.t.pump()
        return self.screen.describe()

    def do_resize(self, _, columns=None, rows=None):
        self.t.change_size(columns or self.t.width, rows or self.t.rows, self.patience)
        return {}

    def do_type(self, _, scroll=None):
        self.typing = Typing(scroll and regex(scroll))
        return {}

    def do_stop_typing(self, _):
        typing, self.typing = self.typing, None
        return typing.finish()


def play(t, spec, result):
    """Every part has its own Pi. They share the home, the project and the session."""
    checked = False
    for part in range(spec['parts']):
        if part:
            t.start(spec, part)
        stage = Stage(t, spec)
        if spec['starting']:
            t.until(lambda: t.link, 'Pi to load extensions')
            stage.play('starting', 'started')
            if t.logged()[1]:
                return
        t.ready()
        t.ask('calm', 'calm', patience=200)
        try:
            finished = stage.play('run', 'finished')
        except Frozen:
            raise
        except Failed as error:
            require_life(t, error)
            t.problem(str(error))
            return
        checked |= stage.observed or finished['checked']
        result.update(inventory=finished['inventory'], after=finished['after'])
        result['outside'] += finished['outside']
        if twice := set(result['windows']) & set(finished['windows']):
            t.problem(f'two measurements are named {min(twice)}')
        result['windows'].update(finished['windows'])
        result['keysMissed'] |= finished['keysMissed']
        if t.logged()[1]:  # Unfinished work could keep Pi from quitting. That wouldn't be a finding.
            return
        spec['session'] = finished['session']
        result['quit'] = t.quit(ask=True)
    if not checked and not result['windows']:
        t.problem('nothing was checked or measured; assert an outcome with t.check, t.sees or a press with shows or gone')
