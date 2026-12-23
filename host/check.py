"""The standard check. It compares amounts of work, not time: an extra pass over the history is a finding at any speed."""
import json, shutil, statistics, tempfile, threading
from concurrent.futures import ThreadPoolExecutor
from functools import cache, cached_property
from pathlib import Path

from .findings import (HISTORY, NOTICEABLE_MS, Sources, Stop, about, added_passes, cost_in_huge_session, history, new_errors, plural,
                       reads_file, stop_if, trouble)
from .sandbox import COMPILED
from .sessions import small_entries

# Longer than any sensible fixed limit an extension puts on its own reads would hide.
SHORT, LONG = 2000, 16000
WHEN = {  # What happens over and over in a session: when, and how much of it one phase contains
    'reply': ('after every reply', 'for one reply'),
    'typing': ('while typing', 'for 13 keys'),
    'tools': ('when tools run', 'for a reply with 3 tool calls'),
    'stream': ('while a reply streams', 'for one long reply'),
    'reply after reload': ('after a reload', 'for one reply'),
    'resize': ('when the window is resized', 'for 2 resizes'),
    'idle': ('while idle', 'in half a second'),
    'call': ('while its tool runs', 'for one call'),
    'idle after call': ('while idle after its tool ran', 'in half a second'),
}
RELOADS = ('reload 1', 'reload 2', 'reload 3')
TESTED = {'startup': 'startup', 'typing': 'typing', 'reply': 'replies', 'tools': 'tool calls', 'stream': 'streaming', 'resize': 'resize',
          'reload 3': 'reload'}
ADVICE = {
    'gate:turn_end': 'Just listening for turn_end makes Pi do this. Use message_end (role "assistant") unless you need saved entry IDs, entries or continue.',
    'gate:agent_before_settle': 'Just listening for agent_before_settle makes Pi do this. Use agent_settled unless you need entries or continue.',
    'getContextUsage': 'ctx.getContextUsage() can rebuild the context. Call it rarely and keep the result.',
}


def merge(tables):
    """Adds up counts."""
    out = {}
    for table in tables:
        for key, n in table.items():
            out[key] = out.get(key, 0) + n
    return out


class Comparison:
    """The extension next to plain Pi or the old version. A second run, in a short session, only happens if a rule needs it."""

    def __init__(self, target, against, new, short, old):
        self.target, self.against, self.sources = target, against, Sources(target, against)
        self.runs, self.run_short = dict(new=new, old=old), short
        self.new, self.old = new['phases'], old['phases']
        # A tool's work can end in any of these phases, so compare versions on their sum.
        self.late = ('call', 'idle after call') if against and 'call' in self.new and 'call' in self.old else ()
        self.subagents = any(self.new[p]['subagents'] for p in self.late if p in self.new)
        if self.subagents:  # The last ones can finish during the next phase.
            self.late += ('resize',)
        self.added = {phase: self.passes(phase) for phase in ('startup', *WHEN, 'reload 3')}

    @cached_property
    def short(self):
        self.runs['short'] = self.run_short()
        return self.runs['short']['phases']

    def confirmed(self, value, threshold):
        """The lower value of both runs, for what can happen once by chance. `value` takes the phases of a run."""
        found = value(self.new)
        return min(found, value(self.short)) if found > threshold else found

    def together(self, phase):
        return (phase,) if phase not in self.late else self.late if phase == self.late[0] else ()

    def rows(self, run, phase):
        return [run[p] for p in self.together(phase) if p in run]

    def history(self, run, phase):
        return merge(history(row['ops']) for row in self.rows(run, phase))

    def passes(self, phase):
        """The passes over the history that the extension adds: {cause: {method: count}}."""
        return added_passes(self.history(self.new, phase), self.history(self.old, phase), self.sources, self.fair_ratio(phase))

    def fair_ratio(self, phase):
        """How much more work is no regression, because chance decides how much there is to do."""
        old, new = ([sum(row[what] for row in self.rows(run, phase)) for what in ('frames', 'requests')] for run in (self.old, self.new))
        # The same animation can draw one frame more. Far more frames are a change of their own.
        ratio = max(1, new[0] / old[0]) if old[0] and new[0] <= 1.5 * old[0] else 1
        if self.subagents and phase in self.late:  # Finished subagents wake the agent more or less often.
            ratio = max(ratio, 1.1, 1.1 * min(2, max(1, new[1]) / max(1, old[1])))
        return ratio

    def cost(self, phase):
        """Milliseconds the added passes would take in a 4 GB session."""
        cost = merge(row['cost'] for row in self.rows(self.new, phase))
        return cost_in_huge_session(self.added[phase], self.history(self.new, phase), cost, LONG)


def history_passes(c):
    where = {}  # {cause: {phase: {method: count}}}
    for phase in WHEN:
        for cause, methods in c.added[phase].items():
            where.setdefault(cause, {})[phase] = methods
    if not where:
        return
    cost = {phase: c.cost(phase) for phase in WHEN}
    cost['reply'] = statistics.mean((cost['reply'], cost.pop('reply after reload')))
    opened = any(reads_file(c.added[phase]) for phase in WHEN)
    first, worst = next(p for p in WHEN if c.added[p]), max(cost, key=cost.get)
    if opened:
        price = 'Reads the whole session file'
    elif cost[worst] < 1:
        price = 'Takes under 1 ms even in a 4 GB session'
    else:
        shown = [p for p in cost if p in (first, worst) or cost[p] >= NOTICEABLE_MS and (p != 'stream' or cost[p] > 2 * cost['reply'])]
        price = 'In a 4 GB session with 467,000 entries this takes roughly ' + ', '.join(f'{about(cost[p])} {WHEN[p][1]}' for p in shown)

    causes = sorted(where, key=lambda cause: -max(c.new[p]['cost'].get(cause, 0) for p in where[cause]))
    places = []
    for cause in causes[:6]:
        phase, methods = next(iter(where[cause].items()))
        method, n = max(methods.items(), key=lambda m: m[1])
        work = f'{method} {HISTORY[method]}, {plural(n, "time")} {WHEN[phase][1]}'
        if cause.startswith('gate:'):
            event = cause.removeprefix('gate:')
            places.append(f'{", ".join(c.target.listeners(event)[:4]) or "It"} listens for {event}: {work}')
        else:
            places.append(f'{c.sources.short(cause)}: {work}')
    if len(causes) > 6:
        places.append(f'And {len(causes) - 6} more places')
    advice = [ADVICE[cause] for cause in causes if cause in ADVICE]
    if any(cause in c.new[p]['ops'].get('getContextUsage', {}) for cause in causes for p in where[cause]):
        advice.append(ADVICE['getContextUsage'])
    dearest = max(ms / 4 if p == 'tools' else ms for p, ms in cost.items())  # That reply has 4 turns.
    yield 'fail' if opened or dearest >= NOTICEABLE_MS else 'warn', f'Goes through the whole session history {WHEN[first][0]}', price, *places, *advice


def history_at_startup(c):
    for phase, when in (('startup', 'when it starts'), ('reload 3', 'on every reload')):
        found = {cause: max(methods.values()) for cause, methods in c.added[phase].items()}
        n = sum(found.values())
        if not n or phase != 'startup' and c.added['startup'] or c.against and n <= 4:  # Deferred reads can fall into either phase.
            continue
        yield 'warn' if n > 4 else 'note', f'Reads the whole session history {when} ({plural(n, "time")})', 'From ' + ', '.join(map(c.sources.short, list(found)[:3]))


def growing_reads(c):
    """The same action reading more entries in a longer session means a hand-written walk."""
    walks = {}
    for phase in WHEN:
        reads = lambda run: {cause: n for cause, n in run.get(phase, {'ops': {}})['ops'].get('getEntry', {}).items() if cause.startswith('/')}
        new, old = reads(c.new), reads(c.old)
        if max(new.values(), default=0) <= LONG / 4 or sum(new.values()) <= 1.5 * sum(old.values()):
            continue
        if phase not in c.short:
            continue
        short = reads(c.short)
        for cause, n in new.items():
            if n > LONG / 4 and n > 3 * short.get(cause, 0):
                walks.setdefault(cause, []).append((phase, short.get(cause, 0), n))
    for cause, found in walks.items():
        phase, few, many = found[0]
        yield ('fail', 'Reads more entries as the session grows', f'{few:,} lookups with {SHORT:,} entries, {many:,} with {LONG:,}, {WHEN[phase][1]}',
               'Also ' + ', '.join(WHEN[p][0] for p, *_ in found[1:]) if len(found) > 1 else '', f'From {c.sources.short(cause)}')


def errors(c):
    for error in new_errors(c.sources, c.runs['new']['errors'], c.runs['old']['errors']):
        yield 'fail', 'Threw an error', error


def changed_requests(c):
    broken = {p: row['broken'] for p, row in c.new.items() if len(row['broken']) > len(c.old.get(p, {'broken': []})['broken'])}
    if broken:
        yield ('fail', 'Changes earlier parts of the conversation between requests',
               f'First difference at {next(iter(broken.values()))[0]}, during: {", ".join(broken)}',
               'Providers can only reuse their prompt cache up to the first difference.')


def leaks(c):
    if RELOADS[-1] not in c.new or RELOADS[-1] not in c.old:
        return
    alive = lambda run, kind: [run[r]['alive'].get(kind, 0) for r in RELOADS]
    for kind in sorted({kind for r in RELOADS for kind in c.new[r]['alive']}):
        first, second, third = alive(c.new, kind)
        before = alive(c.old, kind)
        if first < second < third and third - first > max(0, before[2] - before[0]):
            yield ('warn' if kind == 'process exit listeners' else 'fail', f'Leaves {kind} behind on every reload',
                   f'{first}, {second}, {third} after reloads 1, 2 and 3. Clean up in session_shutdown.')


def repeated_handlers(c):
    first, again = (c.new.get(p, {'handlers': {}})['handlers'] for p in ('reply', 'reply after reload'))
    # How many updates a reply has depends on chance.
    more = [e for e in again if e in first and e != 'message_update' and again[e]['n'] > 2 * first[e]['n']]
    if more:
        yield 'warn', 'Handlers run more often after 3 reloads', ', '.join(f"{e}: {first[e]['n']} → {again[e]['n']}" for e in more)


def busy(c):
    """Time is only used where the difference is far larger than noise, and both runs have to agree."""
    found = {}
    for p in ('typing', 'stream', 'idle', 'resize', 'reply'):
        if p in c.new and p in c.old:
            extra = c.confirmed(lambda run: run[p]['active'] - c.old[p]['active'] if p in run else 0, 120)
            if extra > 120:
                found[p] = extra
    if found:
        worst = max(found, key=found.get)
        yield ('fail' if found[worst] > 300 else 'warn', f'Keeps Pi busy {WHEN[worst][0]}',
               'Extra time in which Pi cannot react: ' + ', '.join(f'{ms:.0f} ms {WHEN[p][1]}' for p, ms in found.items()))


def freezes(c):
    if 'idle after call' not in c.new:
        return
    longest = lambda run: max((run[p]['freeze'] for p in ('call', 'idle after call') if p in run), default=0)
    old = longest(c.old)
    # Once can be the first compilation or a preload. Twice is what users get.
    new = longest(c.new) if c.against else c.confirmed(longest, 100)
    if new > max(100, 1.5 * old) or new > 500 and new > old + 100:
        yield 'fail' if new > 500 else 'warn', f'Freezes Pi for {new:.0f} ms while its tool runs', f'The old version: {old:.0f} ms' if c.against else ''
    elif old > max(100, 1.5 * new):
        yield 'note', f'The longest freeze while its tool runs went from {old:.0f} to {new:.0f} ms'


def redraws(c):
    for phase in ('idle', 'idle after call'):
        if phase not in c.new:
            continue
        usual = c.old.get(phase, c.old['idle'])['frames'] + 1
        frames = c.confirmed(lambda run: run[phase]['frames'] if phase in run else 0, usual)
        if frames > usual:
            yield 'warn', f'Keeps redrawing the screen {WHEN[phase][0]}', f'{frames} redraws {WHEN[phase][1]}. Every redraw runs all render functions again.'


def slow_handlers(c):
    slow = {}
    for row in c.new.values():
        for event, h in row['handlers'].items():
            slow.setdefault(event, []).extend(h['slow'])
    for event, times in slow.items():
        if len(times) > 1 and any(row['handlers'].get(event, {}).get('slow') for row in c.short.values()):
            yield ('warn', f'The {event} handler is slow',
                   f'{plural(len(times), "time")} over 100 ms, typically {statistics.median(times):.0f} ms. Pi waits for it.')


def slow_reload(c):
    if RELOADS[-1] in c.new and RELOADS[-1] in c.old:
        fastest = lambda run: min((run[r]['active'] for r in RELOADS[1:] if r in run), default=0)
        extra = c.confirmed(lambda run: fastest(run) - fastest(c.old), 500)
        if extra > 500:
            yield 'warn', f'Adds {extra:.0f} ms to every reload on this machine'


def slow_quit(c):
    new, old = c.runs['new']['quit'], c.runs['old']['quit']
    if None not in (new, old) and new > old + 1:
        yield 'warn', f'Delays quitting by {new - old:.0f} seconds'


def programs(c):
    found = {p: c.new[p]['programs'] for p in ('typing', 'reply', 'stream', 'idle') if c.new.get(p, {}).get('programs')}
    if not found:
        return
    phase, started = next(iter(found.items()))
    places = {}
    for table in found.values():
        for name, causes in table.items():
            places.setdefault(name, {}).update(dict.fromkeys(map(c.sources.short, causes)))
    yield ('warn', f'Starts programs {WHEN[phase][0]}', f'{plural(sum(sum(causes.values()) for causes in started.values()), "program")} {WHEN[phase][1]}',
           *(f'{name} from {", ".join(causes)}' for name, causes in list(places.items())[:3]))


def blocking_files(c):
    for phase, limit in (('typing', 10), ('stream', 50)):  # 13 keys, and over 90 updates
        calls = {(method, cause): n for method, causes in c.new.get(phase, {'ops': {}})['ops'].items() if method.endswith('Sync') and method != 'openSync'
                 for cause, n in causes.items()}
        if sum(calls.values()) > limit:
            method, cause = max(calls, key=calls.get)
            yield ('warn', f'Reads or writes files synchronously {WHEN[phase][0]}',
                   f'{sum(calls.values())} calls, most from {c.sources.short(cause)} ({method})')


def network(c):
    attempts = merge(row['network'] for row in c.new.values())
    if attempts:
        yield ('note', f'Tried to use the network {plural(sum(attempts.values()), "time")} (blocked here)',
               'From ' + ', '.join(map(c.sources.short, list(attempts)[:3])))


def prompt_size(c):
    if 'reply after reload' not in c.new:
        return
    grown = max(row['footprint'] for row in c.new.values()) - max(row['footprint'] for row in c.old.values())
    if abs(grown) <= 200:
        return
    parts = lambda run: {name: max(row['parts'].get(name, 0) for row in run.values()) for row in run.values() for name in row['parts']}
    before = parts(c.old)
    largest = sorted(((n - before.get(name, 0), name) for name, n in parts(c.new).items()), reverse=True)[:3]
    yield ('warn' if grown > 20_000 else 'note', f'Changes the system prompt and tool definitions by {grown:+,} characters',
           f'Roughly {round(grown / 4):+,} tokens in every request', 'Largest: ' + ', '.join(f'{name} {n:+,}' for n, name in largest if n > 200))


# Each takes a Comparison and yields findings: level, title, details.
RULES = (history_passes, history_at_startup, growing_reads, errors, changed_requests, leaks, repeated_handlers, busy, freezes, redraws,
         slow_handlers, slow_reload, slow_quit, programs, blocking_files, network, prompt_size)


def judge(comparison, report):
    for rule in RULES:
        for found in rule(comparison):
            report.add(*found)


def start_times(sandbox, target, against):
    """Returns findings about the time to the first screen."""
    def launch(side, **options):
        file = sandbox.work / f'sessions/launch-{side}/session.jsonl'
        small_entries(file, 200)
        extensions = [target] if side == 'new' else [against] if against else []
        result = sandbox.run('launch', file, extensions, cache=sandbox.work / f'cache-launch-{side}', **options)
        if result['failed']:
            raise Stop('unclear', 'The time to the first screen could not be measured', result['failed'])
        return result['metrics']['launch']

    times = []
    with ThreadPoolExecutor(2) as pool:  # Both sides at once, so that other load on the machine slows both.
        if not against:
            plain_run(sandbox)  # Has compiled Pi
        list(pool.map(lambda side: launch(side, prime=True), ('old', 'new') if against else ('new',)))
        while len(times) < 3:
            times.append(tuple(pool.map(launch, ('old', 'new'))))
            if abs(times[0][1] - times[0][0]) < 30:  # Far from the limit below.
                return []
    extra = sorted(new - old for old, new in times)
    if extra[0] > 50:
        return [('warn' if extra[1] > 300 or against else 'note', f'Adds {extra[1]:.0f} ms to every start',
                 f'From {min(old for old, _ in times):.0f} to {min(new for _, new in times):.0f} ms on this machine, once compiled')]
    if against and extra[2] < -50:
        return [('note', f'Starts {-extra[1]:.0f} ms faster')]
    return []


def describe_call(call, rows, report):
    agents = {session for row in rows for session in row['subagents']}
    answer = ' '.join(rows[0]['answer'].split())[:160]
    report.add('note', f"{call['name']} ran {plural(call['times'], 'time')} and started {plural(len(agents), 'subagent') if agents else 'no subagents'}",
               f'It answered: {answer}' if answer else '')


def usable(run, session, report, reference=None):
    """Reports what went wrong. What did happen is still judged."""
    found = trouble(run, 'the standard check', reference)
    if not found:
        return True
    if run['exhausted']:
        stop_if(found)
    if run['failed']:
        found['details'].insert(0, f"Stopped at: {run['reached']} ({session} session)")
        if 'waiting for settled' in run['failed']:
            found['details'].append('It may be waiting for input. Dialogs are not answered.')
    if found not in report.items:
        report.items.append(found)
    return not run['failed']


def run_one(sandbox, name, extensions, entries, call=None):
    file = sandbox.work / 'sessions' / name / 'session.jsonl'  # Its own copy: Pi appends to the session it opens.
    small_entries(file, entries)
    return sandbox.run('check', file, extensions, count=True, call=call, cache=sandbox.work / f'cache-{name}')


PLAIN = threading.Lock()


def plain_run(sandbox):
    """What plain Pi does in the standard check. It's always the same, so one run per version of Pi and of this check is enough."""
    with PLAIN:
        if sandbox.saved.exists():
            return json.loads((sandbox.saved / 'result.json').read_text())
        result = run_one(sandbox, 'plain', [], LONG)
        if not trouble(result, 'the standard check', 'plain Pi'):
            sandbox.saved.parent.mkdir(parents=True, exist_ok=True)
            draft = Path(tempfile.mkdtemp(prefix='draft-', dir=sandbox.saved.parent))
            for name in COMPILED:
                shutil.copytree(sandbox.work / 'cache-plain' / name, draft / name)
            (draft / 'result.json').write_text(json.dumps(result))
            try:
                draft.rename(sandbox.saved)
            except OSError:  # Another check was faster.
                shutil.rmtree(draft)
        return result


EAGER = True  # The test suite has other work for the processor.


def check(sandbox, target, against, report, call=None):
    """Returns the details for the report and the raw results."""
    # The group ends first, so that the pool doesn't wait for what nobody needs.
    with ThreadPoolExecutor(4) as pool, sandbox.group() as sandbox:
        # Everything starts now, even what most checks turn out not to need. That costs work, but no time.
        extra = (lambda work: pool.submit(work).result) if EAGER else cache
        new = pool.submit(run_one, sandbox, 'new', [target], LONG, call)
        old = pool.submit(run_one, sandbox, 'old', [against], LONG, call) if against else pool.submit(plain_run, sandbox)
        starts = extra(lambda: start_times(sandbox, target, against))
        again = extra(lambda: run_one(sandbox, 'short', [target], SHORT, call))
        new, old = new.result(), old.result()

        def short():
            usable(again(), 'short', report)
            return again()
        finished, comparison = usable(new, 'long', report), None
        # Also when both versions have the same problem: what didn't run can't be compared.
        if usable(old, 'long', report, 'the old version' if against else 'plain Pi'):
            comparison = Comparison(target, against, new, short, old)
            judge(comparison, report)
        if call and 'call' in new['phases']:
            describe_call(call, [new['phases'][p] for p in ('call', 'idle after call') if p in new['phases']], report)
        if finished and comparison:
            try:
                for finding in starts():
                    report.add(*finding)
            except Stop as stop:
                report.add(*stop.args)
        return coverage(new, call), comparison.runs if comparison else dict(new=new, old=old)


def coverage(new, call):
    skipped = {p['phase'] for p in new['problems']}
    tested = [name for phase, name in TESTED.items() if phase in new['phases'] and phase not in skipped]
    unused = {kind: new['inventory'].get(kind, []) for kind in ('commands', 'tools', 'events')}
    unused['tools'] = [t for t in unused['tools'] if t != 'bash' and not (call and t == call['name'])]
    return dict(tested=tested + (['quit'] if not new['failed'] else []), **unused)
