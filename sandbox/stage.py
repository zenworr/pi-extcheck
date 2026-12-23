"""Does what a scenario inside Pi asks for: presses keys, watches the screen, and types in between."""
import re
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
            t.resize()
        return dict(samples=self.edits, scrolls=self.scrolls, longest=self.edits + self.resizes + self.scrolls + self.delays)


class Wait:
    """Something a scenario waits for. `look` gets each piece of output and says whether it's there."""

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
        self.raw = bytearray()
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
        for wait in self.waits[:]:
            self.look(wait, chunk)

    def look(self, wait, chunk):
        if wait in self.waits and wait.look(chunk):
            self.waits.remove(wait)
            self.t.send('answer', id=wait.id, ms=max(0, self.t.heard_at - wait.began) * 1000)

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
        """Text that is drawn from now on."""
        rx, output = regex(pattern), bytearray()
        def look(chunk):
            nonlocal output
            output += chunk
            found = next((m[0] for m in rx.finditer(self.t.plain(output)) if not fresh or m[0] not in self.shown), None)
            if found is not None:
                self.shown.add(found)
            return found is not None
        return look

    def visible(self, pattern, wanted=True):
        rx = regex(pattern)
        return lambda _=b'': bool(rx.search(self.t.screen.text())) == wanted

    # What a scenario can ask for

    def do_prompt(self, _, text):
        self.t.fill_prompt(text, self.patience, paste=True)  # Typing would open completions, and they take the enter key.
        self.t.write(b'\r')
        return {}

    def do_write(self, _, data):
        self.t.write(data.encode())
        return {}

    def do_press(self, id, data, shows=None, gone=None, fresh=False, within=None):
        looks = [self.drawn(shows, fresh)] if shows else []
        if gone:
            if not self.visible(gone)():
                raise Failed(f"/{gone['source']}/ was not on the screen before the key")
            looks.append(self.visible(gone, False))
        left = looks[:]
        def look(chunk):
            left[:] = [look for look in left if not look(chunk)]
            return not left
        what = ' and '.join(f"/{rx['source']}/ {where}" for rx, where in ((shows, 'on the screen'), (gone, 'to disappear')) if rx)
        if shows:
            self.seen.add(shows['source'])
        wait = Wait(id, look, what, self.patience, within)
        self.wait(wait)
        self.t.write(data.encode())

    def do_see(self, id, shows, within=None):
        self.seen.add(shows['source'])
        self.watch(Wait(id, self.visible(shows), f"/{shows['source']}/ on the screen", self.patience, within))

    def do_gone(self, id, pattern, within=None):
        if pattern['source'] not in self.seen and not self.visible(pattern)():
            raise Failed(f"/{pattern['source']}/ was never on the screen. Wait for it with sees first")
        self.watch(Wait(id, self.visible(pattern, False), f"/{pattern['source']}/ to disappear", self.patience, within))

    def do_output(self, id, pattern, within=None):
        rx = regex(pattern)
        def look(_):
            text = self.raw.decode('utf-8', 'surrogateescape')
            if found := rx.search(text):
                del self.raw[:len(text[:found.end()].encode('utf-8', 'surrogateescape'))]
            return bool(found)
        self.watch(Wait(id, look, f"/{pattern['source']}/ in the output", self.patience, within))

    def watch(self, wait):
        """It may be there already."""
        self.t.heard_at = now()
        self.wait(wait)
        self.look(wait, b'')

    def do_screen(self, _):
        self.t.rest(.04)  # What Pi has just drawn may still be on its way.
        return self.t.screen.describe()

    def do_resize(self, _, columns=None, rows=None):
        return dict(ms=self.t.change_size(columns or self.t.width, rows or self.t.rows, self.patience))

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
        for key in ('after', 'inventory'):
            result[key] = finished[key]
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
