"""Does what a scenario inside Pi asks for: presses keys, watches the screen, and types in between."""
import itertools, re, select
from driver import (BACKSPACE, CLEAR_INPUT, PAGE_UP, SCROLL_TO_END, Failed, Frozen, now, regex, require_life)
from screen import Screen


class Typing:
    """Edits the prompt ten times a second. A long freeze costs every edit that was due in it."""

    def __init__(self, t, scroll):
        self.scroll, self.due, self.count, self.width = scroll, now() + .1, 0, t.width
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

    def finish(self, t):
        self.catch_up()
        if t.width != self.width:
            t.change_size(self.width, t.rows)
        return dict(samples=self.edits, scrolls=self.scrolls, longest=self.edits + self.resizes + self.scrolls + self.delays)


def name_of(pattern):
    return pattern['source'], pattern['flags']


class Wait:
    """Something a scenario waits for. `look` gets the number of new bytes and says whether it's there."""

    def __init__(self, id, look, what, patience, within=None):
        self.id, self.look, self.what, self.within, self.began, self.used = id, look, what, within, now(), None
        self.end = self.began + (within or patience)
        self.check = min(self.end, self.began + 5)


class Stage:
    def __init__(self, t, spec):
        self.t, self.timeout, self.typing, self.shown, self.waits, self.seen = t, spec['timeout'], None, set(), [], set()
        self.unarmed = not spec['extensions']  # --prove: one failure is all it has to show.
        self.freeze = 60 if spec['nodeArgs'] else 5  # A huge session can block Pi for long.
        self.patience = 3 if spec['swallowKeys'] or self.unarmed else min(30, self.timeout)
        self.raw, self.unseen, self.unseen_since = bytearray(), 0, None  # Bytes nobody has looked at yet
        t.screen, t.heard = Screen(t.width, t.rows), self.hear

    def play(self, op, over):
        """Starts a part of the scenario and serves it until `over` returns something."""
        t, end, heartbeat = self.t, now() + self.timeout, now() + 1
        t.send(op)
        while not (result := over()):
            if request := t.take('do'):
                self.answer(request)
                heartbeat = now() + 1
            elif self.typing and now() >= self.typing.due:
                self.typing.edit(t, self.timeout)
            elif now() > end:
                waiting = t.ask('ping', 'pong', self.freeze)['waiting'] + [w.what for w in self.waits]
                raise Failed(f'the scenario did not finish within {self.timeout} seconds' + (f", waiting for {', '.join(waiting)}" if waiting else ''))
            elif not self.typing and not self.waits and now() > heartbeat:  # Typing notices a freeze itself.
                require_life(t, 'It was busy with the scenario', self.freeze)
                heartbeat = now() + 1
                if self.unarmed and t.logged()[1]:
                    raise Failed('the scenario failed without the extension, as it should')
            else:
                t.pump()
            self.lose_patience()
        return result

    def answer(self, request):
        before, typing = now(), self.typing
        try:
            answer = getattr(self, 'do_' + request['do'])(request['id'], **request['args'])
        except Frozen:
            raise
        except Failed as error:
            require_life(self.t, error)
            answer = dict(error=str(error))
        if typing:  # It couldn't type meanwhile. Pi's own clock still notices a freeze.
            typing.due += now() - before
        if answer is not None:
            self.t.send('answer', id=request['id'], **answer)

    # Waiting

    def hear(self, chunk):
        self.raw += chunk
        if len(self.raw) > 8_000_000:
            del self.raw[:4_000_000]
        self.unseen += len(chunk)
        self.unseen_since = self.unseen_since or now()
        # Drawing takes time. Reading late what comes next would make Pi look slow.
        if not self.waits or select.select([self.t.fd], [], [], 0)[0] and now() < self.unseen_since + .05:
            return
        for at in itertools.chain(self.t.screen.frames(), [self.t.heard_at]):
            for wait in self.waits[:]:
                self.look(wait, self.unseen, at)
        self.unseen, self.unseen_since = 0, None

    def look(self, wait, new, at):
        if wait in self.waits and wait.look(new):
            self.waits.remove(wait)
            self.t.send('answer', id=wait.id, ms=max(0, at - wait.began) * 1000)

    def wait(self, wait):
        self.waits.append(wait)

    def lose_patience(self):
        """Gives up on what doesn't come while Pi has nothing to do. If Pi is frozen, there is nothing to wait for."""
        for wait in self.waits[:]:
            if now() < wait.check:
                continue
            error = Failed(f'timed out waiting for {wait.what}. Screen:\n{self.t.screen.text().strip()[-1500:]}')
            require_life(self.t, error)
            idle = wait.used is not None and self.t.used() - wait.used < .6
            if wait in self.waits and (now() >= wait.end or idle and not wait.within):
                self.waits.remove(wait)
                self.t.send('answer', id=wait.id, error=str(error))
            wait.used, wait.check = self.t.used(), min(wait.end, now() + 3)

    def drawn(self, pattern, fresh):
        """Finds text on the screen, if it is drawn from now on."""
        rx, screen, since = regex(pattern), self.t.screen, self.t.screen.mark()
        return lambda: next((m[0] for m in rx.finditer(screen.text())
                             if not (fresh and m[0] in self.shown) and screen.drawn(m.start(), m.end(), since)), None)

    def visible(self, pattern, wanted=True):
        rx = regex(pattern)
        def look(_=0):
            found = bool(rx.search(self.t.screen.text()))
            if found:
                self.seen.add(name_of(pattern))
            return found == wanted
        return look

    # What a scenario can ask for

    def do_prompt(self, _, text):
        # Typing would open completions, and they take the enter key. The probe compares what Pi gets.
        self.t.write(f'\x05\x15\x1b[200~{text}\x1b[201~'.encode())
        self.t.write(b'\r')
        return {}

    def do_write(self, _, data):
        self.t.write(data.encode())
        return {}

    def do_press(self, id, data, shows=None, gone=None, fresh=False, within=None):
        if gone and not self.visible(gone)():
            raise Failed(f"/{gone['source']}/ was not on the screen before the key")
        drawn, left = shows and self.drawn(shows, fresh), gone and self.visible(gone, False)
        def look(_):
            found = drawn() if shows else ''
            if found is None or gone and not left():
                return False
            if shows:
                self.shown.add(found)
                self.seen.add(name_of(shows))
            return True
        what = ' and '.join(f"/{rx['source']}/ {where}" for rx, where in ((shows, 'on the screen'), (gone, 'to disappear')) if rx)
        wait = Wait(id, look, what, self.patience, within)
        self.wait(wait)
        self.t.write(data.encode())

    def do_see(self, id, shows, within=None):
        self.watch(Wait(id, self.visible(shows), f"/{shows['source']}/ on the screen", self.patience, within))

    def do_gone(self, id, pattern, within=None):
        if name_of(pattern) not in self.seen and not self.visible(pattern)():
            raise Failed(f"/{pattern['source']}/ was never on the screen. Wait for it with sees first")
        self.watch(Wait(id, self.visible(pattern, False), f"/{pattern['source']}/ to disappear", self.patience, within))

    def do_output(self, id, pattern, within=None):
        rx, size = regex(pattern), lambda text: len(text.encode('utf-8', 'surrogateescape'))
        def look(new):
            begin = max(0, len(self.raw) - new - 100_000) if new else 0  # The rest was searched before.
            text = self.raw[begin:].decode('utf-8', 'surrogateescape')
            if found := rx.search(text):
                start = begin + size(text[:found.start()])
                del self.raw[start:start + size(found[0])]
            return bool(found)
        self.watch(Wait(id, look, f"/{pattern['source']}/ in the output", self.patience, within))

    def watch(self, wait):
        """It may be there already."""
        self.wait(wait)
        self.look(wait, 0, wait.began)

    def do_screen(self, _):
        while select.select([self.t.fd], [], [], 0)[0]:  # Pi wrote it before it asked.
            self.t.pump()
        return self.t.screen.describe()

    def do_resize(self, _, columns=None, rows=None):
        self.t.change_size(columns or self.t.width, rows or self.t.rows, self.patience)
        return {}

    def do_type(self, _, scroll=None):
        self.typing = Typing(self.t, scroll and regex(scroll))
        return {}

    def do_stop_typing(self, _):
        typing, self.typing = self.typing, None
        return typing.finish(self.t)


def play(t, spec, result):
    """Every part has its own Pi. They share the home, the project and the session."""
    checks = 0
    for part in range(spec['parts']):
        if part:
            t.start(spec, part)
        stage = Stage(t, spec)
        if spec['starting']:
            t.until(lambda: t.link, 'Pi to load extensions')
            stage.play('starting', lambda: f'XC-READY:{t.width}x' in t.text())
        t.ready()
        t.ask('calm', 'calm', patience=200)
        try:
            finished = stage.play('run', lambda: t.take('finished'))
        except Frozen:
            raise
        except Failed as error:
            require_life(t, error)
            t.problem(str(error))
            return
        result['inventory'] = finished['inventory']
        result['after'] = max(finished['after'], result['after'] or finished['after'], key=lambda row: row['frames'])
        result['outside'] += finished['outside']
        if twice := set(result['windows']) & set(finished['windows']):
            t.problem(f'two measurements are named {min(twice)}')
        result['windows'].update(finished['windows'])
        result['keysMissed'] |= finished['keysMissed']
        if t.logged()[1]:  # Unfinished work could keep Pi from quitting. That wouldn't be a finding.
            return
        spec['session'] = finished['session']
        checks += finished['checks']
        if part == spec['parts'] - 1 and not checks and not result['windows']:
            t.problem('nothing was measured or checked')
        for key in finished['leaving']:
            t.write(key.encode())
            t.rest(.05)
        result['quit'] = max(result['quit'] or 0, t.quit(ask=not finished['leaving'], wait_only=finished['leaving']))
