"""Synthetic saved sessions. Nothing in them comes from a real one."""
import functools, json, os, shutil, stat, subprocess
from pathlib import Path

from .target import CheckFailed

FIXTURE = Path(__file__).resolve().parents[1] / 'sandbox/fixture.mjs'
# The realistic sessions of --bench, by their number of compactions.
SIZES = {'normal': 0, 'big': 256, 'huge': 1800}
HUGE_ENTRIES, HUGE_HEAP_MIB = 467_000, 8192


def session_file(place):
    """Creates the directories of a test: place/project, where Pi works, and place/sessions, in Pi's own layout."""
    project = place / 'project'
    project.mkdir(parents=True, exist_ok=True)
    file = place / 'sessions' / f"--{str(project)[1:].replace('/', '-').replace(':', '-')}--" / 'session.jsonl'
    file.parent.mkdir(parents=True, exist_ok=True)
    return file


def project_of(file):
    return file.parents[2] / 'project'


def realistic_session(file, size, pi):
    """Long replies, tool results and compactions, as in real use."""
    # It imports Pi's packages, so put it where they resolve.
    place = file.parents[2]
    (place / 'node_modules').symlink_to(pi.modules)
    script = shutil.copy(FIXTURE, place)
    done = subprocess.run([pi.node, script, file, str(SIZES[size]), '0'], cwd=project_of(file), capture_output=True, text=True,
                          env=dict(os.environ, PATH=f"{pi.node.parent}:{os.environ['PATH']}"))
    if done.returncode:
        raise CheckFailed(f'cannot create the test session: {done.stderr[-600:]}')
    return json.loads(done.stdout)


@functools.cache
def small_body(count):
    if not count:
        return ''
    model = dict(api='faux', provider='faux', model='bench',
                 usage=dict(input=1, output=1, cacheRead=0, cacheWrite=0, totalTokens=2,
                            cost=dict(input=0, output=0, cacheRead=0, cacheWrite=0, total=0)))

    def message(i):
        text = [{'type': 'text', 'text': f'sample {i}'}]
        if i == count - 5:  # A tool call that was interrupted. Extensions must not take it for a running one.
            call = {'type': 'toolCall', 'id': 'interrupted', 'name': 'bash', 'arguments': {'command': 'sleep 100'}}
            return dict(role='assistant', content=[call], **model, stopReason='toolUse', timestamp=1)
        if i % 2:
            return dict(role='assistant', content=text, **model, stopReason='stop', timestamp=1)
        return dict(role='user', content=text, timestamp=1)

    clock = '2026-01-01T00:00:00.000Z'
    lines = []
    def write(**entry):
        lines.append(json.dumps({'timestamp': clock, **entry}) + '\n')
    for i in range(count):
        write(id=f'e{i}', parentId=f'e{i - 1}' if i else None, type='message', message=message(i))
    write(id=f'e{count}', parentId=f'e{count - 1}', type='compaction', firstKeptEntryId=f'e{count - 10}', tokensBefore=90000,
          summary='Checked earlier samples.')
    return ''.join(lines)


def small_entries(file, count):
    """Many small entries behind a compaction: long history, tiny context."""
    head = dict(timestamp='2026-01-01T00:00:00.000Z', type='session', version=3, id='00000000-0000-4000-8000-000000000000', cwd=str(project_of(file)))
    file.write_text(json.dumps(head) + '\n' + small_body(count))


def open_session(file, flags=os.O_RDONLY):
    """What ran in the sandbox could write here, so it could have left a link to another file, or a pipe that never answers."""
    if file.parent.is_symlink():
        raise CheckFailed('the extension replaced the session directory')
    try:
        fd = os.open(file, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise CheckFailed(f'the extension replaced the session file: {error.strerror}') from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise CheckFailed('the extension replaced the session file')
    return fd


def rewind(file, length):
    """Forgets what the last run appended."""
    fd = open_session(file, os.O_WRONLY)
    try:
        if os.fstat(fd).st_size < length:
            raise CheckFailed('the extension shortened the session file')
        os.ftruncate(fd, length)
    finally:
        os.close(fd)


def remove(path):
    """Deletes a file or directory, also one that was made read-only. Never follows links."""
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
        return
    try:
        shutil.rmtree(path)
    except PermissionError:
        for place, _, _ in os.walk(path):
            os.chmod(place, 0o700)
        shutil.rmtree(path)
