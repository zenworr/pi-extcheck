"""Finds Pi, and what belongs to an extension."""
import json, os, re, shutil, subprocess, sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

HOME = Path.home().resolve()
SOURCES = ('.ts', '.tsx', '.mts', '.js', '.mjs', '.cjs')
IMPORT = re.compile(r'''(?:\bfrom|\bimport|\brequire\s*\(|\bimport\s*\()\s*["'](\.\.?/[^"']+)["']''')


class CheckFailed(Exception):
    """pi-extcheck can't do its job. This says nothing about the extension."""


@dataclass(frozen=True)
class Pi:
    node: Path
    cli: Path
    modules: Path  # The node_modules directory Pi is installed in
    version: str


@dataclass(frozen=True)
class Target:
    path: Path
    roots: list   # The files and directories that belong to the extension
    binds: list   # What the sandbox has to show
    entries: list  # The files Pi loads, as far as package.json names them

    @cached_property
    def sources(self):
        """Every source file as (name, text). Packages often ship both sources and a build. Only what Pi loads counts."""
        found = []
        for root in self.roots:
            if root.is_file():
                found.append((root.name, root))
                continue
            loaded = {e.relative_to(root).parts[0] for e in self.entries if e.is_relative_to(root) and e.parent != root}
            for file in root.rglob('*'):
                name = file.relative_to(root)
                if file.suffix in SOURCES and (not loaded or name.parts[0] in loaded) and not {'node_modules', 'test', 'tests'} & set(name.parts):
                    found.append((str(name), file))
        return [(name, file.read_text(errors='replace')) for name, file in found[:2000]]

    def listeners(self, event):
        """Lines that seem to register an event."""
        registers, comment = re.compile(rf'''\bon\(\s*["'`]{event}["'`]'''), re.compile(r'\s*(//|\*|/\*)')
        return [f'{name}:{n}' for name, text in self.sources for n, line in enumerate(text.splitlines(), 1)
                if registers.search(line) and not comment.match(line)]


def locate(cli=None):
    """Finds the Node binary and Pi release behind the `pi` command."""
    base = Path(os.environ.get('PI_CODING_AGENT_DIR', HOME / '.pi/agent')) / 'install'
    managed = Path(os.environ.get('XDG_DATA_HOME', HOME / '.local/share')) / 'pi-node/current/bin/node'
    node, current = shutil.which('node'), base / 'current-version'
    if not cli and current.exists() and managed.exists():
        cli, node = base / 'releases' / current.read_text().strip() / 'node_modules/.bin/pi', managed
    cli = cli or shutil.which('pi')
    if not cli:
        raise CheckFailed('cannot find Pi. Pass --pi PATH to its cli.js.')
    cli = Path(cli).resolve()
    if not node or cli.suffix not in ('.js', '.mjs'):
        raise CheckFailed(f"{cli} is not a Node program. Pass --pi PATH to Pi's cli.js.")
    package = next((p for p in cli.parents if p.name == 'pi-coding-agent' and (p / 'package.json').exists()), None)
    if not package:
        raise CheckFailed(f'{cli} is not inside a pi-coding-agent package.')
    modules = next((p for p in reversed(package.parents) if p.name == 'node_modules'), package)
    return Pi(Path(node).resolve(), cli, modules, json.loads((package / 'package.json').read_text())['version'])


def cache_directory():
    return Path(os.environ.get('XDG_CACHE_HOME') or HOME / '.cache') / 'pi-extcheck'


def exposes_home(path):
    return HOME.is_relative_to(path)


def published(name, pi):
    """Downloads a package without running its install scripts."""
    if not re.fullmatch(r'(@[\w.-]+/)?[\w.-]+(@[\w.^~-]+)?', name):
        raise CheckFailed(f'{name} is not a package name')
    place = cache_directory() / name.replace('/', '+')
    place.mkdir(parents=True, exist_ok=True)
    (place / 'package.json').write_text('{"private": true}')
    print(f'Downloading {name}…', file=sys.stderr)
    done = subprocess.run(['npm', 'install', '--ignore-scripts', '--legacy-peer-deps', '--no-audit', '--no-fund', '--loglevel=error', name],
                          cwd=place, env=dict(os.environ, PATH=f"{pi.node.parent}:{os.environ['PATH']}"), capture_output=True, text=True)
    if done.returncode:
        raise CheckFailed(f'cannot download {name}: {done.stderr[-400:]}')
    return place / 'node_modules' / re.sub(r'(?<=.)@.*', '', name)


def find_extension(given, pi):
    given = str(given)
    path = (published(given[4:], pi) if given.startswith('npm:') else Path(given).expanduser()).resolve()
    if not path.exists():
        raise CheckFailed(f'{path} does not exist')
    if not path.is_relative_to(HOME) and any(path.is_relative_to(p) for p in ('/proc', '/sys', '/dev', '/usr', '/etc')):
        raise CheckFailed(f'cannot check an extension in {path.parent}')
    package = path if path.is_dir() else next((p for p in path.parents if (p / 'package.json').is_file() and not exposes_home(p)
                                               and not (p / 'auth.json').exists()), None)
    entries = [path] if path.is_file() else declared_entries(path)
    roots = [package] if package else []
    for entry in entries:
        # A published package has no business outside its own directory. It could name your credentials.
        if not (package and 'node_modules' in package.parts):
            roots += [f for f in imported(entry) if not any(f.is_relative_to(r) for r in roots)]
    return Target(path, roots, outermost([*roots, *dependencies(package or path.parent)]), entries)


def declared_entries(package):
    if not (package / 'package.json').is_file():
        return []
    names = (json.loads((package / 'package.json').read_text()).get('pi') or {}).get('extensions') or []
    paths = [package / name for name in names if name[0] not in '!-+' and '*' not in name]
    if missing := next((p for p in paths if not p.exists()), None):
        raise CheckFailed(f'package.json lists {missing.relative_to(package)}, which does not exist')
    return [p.resolve() for p in paths if p.is_file()]


def imported(entry):
    """The files an extension imports by relative path, without exposing the rest of the directory."""
    found, queue = [], [entry]
    while queue:
        file = queue.pop()
        if file in found:
            continue
        found.append(file)
        if file.suffix != '.json':
            queue += filter(None, (resolve_import(file.parent / name) for name in IMPORT.findall(file.read_text(errors='replace'))))
    return found


def resolve_import(base):
    """TypeScript code can leave out the extension, or say .js for a .ts file."""
    stem = base.with_suffix('') if base.suffix in ('.js', '.mjs', '.cjs') else base
    options = [base, *(Path(f'{stem}{s}') for s in (*SOURCES, '.json')), *(base / f'index{s}' for s in ('.ts', '.js', '.mjs'))]
    return next((o.resolve() for o in options if o.is_file()), None)


def dependencies(base):
    """Dependencies can sit in any node_modules above, and can be links to somewhere else."""
    found = []
    for modules in (p if p.name == 'node_modules' else p / 'node_modules' for p in (base, *base.parents)):
        if not modules.is_dir() or modules.parent == HOME or exposes_home(modules):
            continue
        found.append(modules)
        packages = [*modules.iterdir(), *(p for scope in modules.glob('@*') if scope.is_dir() for p in scope.iterdir())]
        found += [p.resolve() for p in packages if p.is_symlink() and p.exists() and not exposes_home(p.resolve())]
    return found


def outermost(paths):
    """Without what another path already contains."""
    kept = []
    for path in sorted(set(paths)):
        if not any(path.is_relative_to(k) for k in kept):
            kept.append(path)
    return kept
