"""What the checks report, and the rules they share. Nothing here starts a run."""
import re

from .sessions import HUGE_ENTRIES
from .target import CheckFailed

# Work that walks or copies the session's history, however quick it looks in a small one.
HISTORY = {
    'buildSessionProjection': 'rebuilds the context from the session',
    '_buildBoundaryContext': 'copies the session to build the boundary context',
    'getBranch': 'walks the whole branch',
    'getEntries': 'copies the list of all entries',
    'getTree': 'builds the tree of all entries',
    'getChildren': 'searches all entries',
    'readSession': 'reads the session file',
}
NOTICEABLE_MS = 100  # In a 4 GB session


def plural(n, word):
    return f'{n:g} {word}{"" if n == 1 else "s"}'


def about(ms):
    """An estimate, with one significant digit."""
    return f'{float(f"{ms:.1g}"):,.0f} ms'


def finding(level, title, *details):
    """Levels: fail, warn, unclear (it couldn't be measured) and note."""
    return dict(level=level, title=title, details=[d for d in details if d])


class Stop(Exception):
    """Ends a check with one last finding: Stop(level, title, *details)."""


def stop_if(found):
    if found:
        raise Stop(found['level'], found['title'], *found['details'])


class Report:
    def __init__(self):
        self.items = []

    def add(self, level, title, *details):
        self.items.append(finding(level, title, *details))

    def exit_code(self):
        return 1 if self.has('fail') else 2 if self.has('unclear') else 0

    def has(self, *levels):
        return any(item['level'] in levels for item in self.items)


def trouble(result, test, reference=None):
    """A finding if the run can't be used. The reference is 'plain Pi' or 'the old version'."""
    failed, problems = result['failed'], list(dict.fromkeys(f"{p['phase']}: {p['text']}" if p['phase'] else p['text'] for p in result['problems']))
    if result['exhausted']:
        return finding('unclear', f'This machine ran out of memory during {test}', failed)
    if reference == 'plain Pi' and (failed or problems):
        raise CheckFailed(f'{test} does not work with plain Pi: {failed or "; ".join(problems)}')
    if failed:
        return finding('unclear' if reference else 'fail', f'Pi did not get through {test} with {reference or "this extension"}', failed)
    if problems:
        return finding('unclear', f'With {reference or "this extension"}, {test} did not go as planned, so part of it was not measured', *problems[:5])


class Sources:
    """Names of source lines, for people and for comparing versions."""

    def __init__(self, target, against=None):
        roots = [r for t in (target, against) if t for r in t.roots]
        # A nested root comes before the one around it.
        self.prefixes = sorted({f'{r.parent if r.is_file() else r}/' for r in roots}, key=len, reverse=True)

    def short(self, text):
        for prefix in self.prefixes:
            text = text.replace(prefix, '')
        return text

    def place(self, cause):
        """Line numbers move between versions."""
        return re.sub(r':\d+', '', self.short(cause))


def history(ops):
    """How often each place goes through the history: {(method, cause): count}. Pi's own work doesn't count."""
    return {(method, cause): n for method in HISTORY for cause, n in ops.get(method, {}).items() if cause != 'pi'}


def merge(tables):
    """Adds up counts."""
    out = {}
    for table in tables:
        for key, n in table.items():
            out[key] = out.get(key, 0) + n
    return out


def added_passes(new, old, sources, ratio=1):
    """What the extension does beyond `ratio` times the old version's work: {cause: {method: count}}."""
    def total(table, method, place=None):
        return sum(n for (m, cause), n in table.items() if m == method and place in (None, sources.place(cause)))
    added = {}
    for (method, cause), n in new.items():
        place = sources.place(cause)
        here = total(new, method, place)
        # Work that only moved to another place isn't new.
        extra = min(total(new, method) - ratio * total(old, method), here - ratio * total(old, method, place))
        if extra > .01:
            added.setdefault(cause, {})[method] = max(1, round(n * extra / here))
    return added


def cost_in_huge_session(added, counted, cost, entries):
    """Milliseconds the added passes would take in the 4 GB session of --bench huge. Good to about a factor of two."""
    def share(cause):
        return min(1, max(n / counted[method, cause] for method, n in added[cause].items()))
    return sum(share(cause) * cost.get(cause, 0) for cause in added) * max(1, HUGE_ENTRIES / entries)


def passes_of(target, sources, cause, methods, when):
    """One place that goes through the history, in words."""
    method, n = max(methods.items(), key=lambda m: m[1])
    work = f'{method} {HISTORY[method]}, {plural(n, "time")} {when}'
    if cause.startswith('gate:'):
        event = cause.removeprefix('gate:')
        return f'{", ".join(target.listeners(event)[:4]) or "It"} listens for {event}: {work}'
    return f'{sources.short(cause)}: {work}'


def reads_file(added):
    return any('readSession' in methods for methods in added.values())


def new_errors(sources, errors, known):
    known = {sources.short(e) for e in known}
    return [e for e in dict.fromkeys(map(sources.short, errors)) if e not in known][:5]
