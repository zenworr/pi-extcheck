"""The command line: reads the arguments, picks the checks and prints the result."""
import argparse, json, os, shutil, sys, tempfile
from pathlib import Path

from . import scenarios, sdk
from .bench import bench
from .check import check
from .findings import Report, Stop
from .sandbox import Sandbox
from .sessions import SIZES
from .show import show
from .watch import watch
from .target import CheckFailed, find_extension, locate


class Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse would exit with 2, which means inconclusive.
        raise CheckFailed(message)


def arguments(argv):
    parser = Parser(prog='pi-extcheck', description='Checks a Pi extension in the real terminal or SDK, without network access.',
                    epilog='Exit codes: 0 nothing found, 1 problems found, 2 inconclusive, 3 the check itself failed.')
    parser.add_argument('extension', help='extension file, package directory or npm:NAME')
    parser.add_argument('--driver', choices=('pty', 'sdk'), default='pty', help='Pi terminal (default) or headless SDK scenarios in extcheck/sdk/')
    parser.add_argument('--against', metavar='OLD', help='compare with an older version instead of plain Pi')
    parser.add_argument('--call', metavar="'TOOL JSON'", help='also run this tool of the extension, in the sandbox. Subagents get a scripted model')
    parser.add_argument('--times', type=int, default=1, metavar='N', help='make N of these calls at once')
    parser.add_argument('--standard-only', action='store_true', help='run only the standard terminal check, without discovering scenarios')
    parser.add_argument('--scenario', metavar='NAME', action='append', help="run only this scenario from the extension's extcheck/ directory. Can be repeated")
    parser.add_argument('--scenarios', metavar='DIR', help='take the scenarios from another directory')
    parser.add_argument('--with', dest='beside', metavar='EXTENSION', action='append', default=[], help='load this extension too in scenarios. Can be repeated')
    parser.add_argument('--list', action='store_true', help='list the scenarios')
    parser.add_argument('--prove', action='store_true', help='also break each scenario on purpose, to show that it notices')
    parser.add_argument('--bench', choices=SIZES, help='measure time instead of counting work: normal, big (583 MB) or huge (4.1 GB) session')
    parser.add_argument('--pairs', type=int, default=3, help='rounds of --bench and scenarios, doubled once if inconclusive (default 3)')
    parser.add_argument('--watch', action='store_true', help='check again after every save, with a first impression at once')
    parser.add_argument('--pi', metavar='CLI', help="Pi's cli.js (default: the installed Pi)")
    parser.add_argument('--json', action='store_true', help='print everything as JSON')
    parser.add_argument('--keep', action='store_true', help='keep the work directory')
    args = parser.parse_args(argv)
    if args.standard_only and (args.driver != 'pty' or args.scenario or args.scenarios is not None or args.list or args.prove
                               or args.bench or args.call is not None or args.beside):
        parser.error('--standard-only cannot be combined with SDK, scenario, benchmark or tool checks')
    if args.driver == 'sdk' and (args.call or args.bench or args.watch or args.beside):
        parser.error('--driver sdk cannot be combined with --call, --bench, --watch or --with')
    if args.pairs < 3:
        parser.error('--pairs must be at least 3')
    if sum(map(bool, (args.scenario, args.bench, args.call))) > 1:
        parser.error('--scenario, --bench and --call cannot be combined')
    if args.watch and (args.bench or args.json or args.extension.startswith('npm:')):
        parser.error('--watch works with local extensions, and without --bench and --json')
    if args.call:
        name, _, given = args.call.partition(' ')
        try:
            args.call = dict(name=name, args=json.loads(given or '{}'), times=max(1, args.times))
        except ValueError as error:
            parser.error(f'--call needs a tool name and JSON arguments: {error}')
    return args


def play_scenarios(args, sandbox, target, against, report, found, raw):
    played, skipped, details = {}, [], {}
    if args.driver == 'sdk':
        details.update(driver='sdk', node=str(sandbox.pi.node), sdk=sandbox.pi.version, cli=str(sandbox.pi.cli),
                       against=str(against.path) if against else None)
    beside = [find_extension(given, sandbox.pi) for given in args.beside]
    for name in args.scenario or found:
        try:
            if args.driver == 'sdk':
                scenario = sdk.read(sandbox, name, found[name])
                details['nodeVersion'] = scenario.node_version
            else:
                scenario = scenarios.read(sandbox, name, found[name], target, beside)
        except Stop as stop:
            level, title, *why = stop.args
            report.add(level, f'{name}: {title}', *why)
            played[name] = None
            continue
        if scenario.slow and not args.scenario:
            skipped.append(name)
            continue
        if args.driver == 'sdk':
            raw[name] = []
            played[name] = sdk.play(sandbox, scenario, target, against, report, args.pairs, args.prove, raw[name])
            continue
        # An author may accept a cost for their own users, not for someone who checks the package.
        trusted = not args.extension.startswith('npm:')
        played[name] = scenarios.play(sandbox, scenario, target, against, report, args.pairs, args.prove, trusted)
    if args.driver == 'sdk' and not played:
        report.add('unclear', 'No SDK scenarios ran', 'Select a slow scenario with --scenario' if skipped else 'No SDK scenarios found')
    return dict(details, scenarios=played, skipped=skipped)


def run(args, sandbox, target, against, report, found):
    """Returns the details for the report and the raw results."""
    version = sandbox.pi.version
    if not version.startswith(('1.11.', '1.12.')):
        report.add('note', f'Written for Pi 1.11 and 1.12; this is {version}', 'New expensive paths in Pi may be missing.')
    details, raw = {}, {}
    try:
        if args.bench:
            details, raw = bench(sandbox, target, against, report, args.bench, args.pairs)
        elif args.driver == 'pty' and not args.scenario:
            details, raw = check(sandbox, target, against, report, args.call)
    except Stop as stop:
        report.add(*stop.args)
    return {**details, **play_scenarios(args, sandbox, target, against, report, [] if args.bench or args.call else found, raw)}, raw


def examine(args, pi, target, found):
    """Returns the report, its details and the raw results."""
    report = Report()
    try:
        against = find_extension(args.against, pi) if args.against else None
    except (CheckFailed, OSError, ValueError) as error:
        if args.driver != 'sdk':
            raise
        report.add('unclear', f'Cannot compare with {args.against}', str(error))
        against = None
    work = Path(tempfile.mkdtemp(prefix='pi-extcheck-', dir=os.environ.get('TMPDIR', '/var/tmp')))
    try:
        details, raw = run(args, Sandbox(pi, work, args.keep), target, against, report, found)
    finally:
        if args.keep:
            print(f'Kept {work}', file=sys.stderr)
        else:
            shutil.rmtree(work, ignore_errors=True)
    return against, report, details, raw


def selected_scenarios(args, target):
    return {} if args.standard_only else scenarios.discover(target, args.scenarios, args.driver)


def keep_watching(args, pi):
    against = find_extension(args.against, pi) if args.against else None

    def whole(sandbox, target):
        report = Report()
        details, _ = run(args, sandbox, target, against, report, selected_scenarios(args, target))
        return lambda: show(target, against, pi, report, details, plain_reference=not args.scenario)
    with tempfile.TemporaryDirectory(prefix='pi-extcheck-', dir=os.environ.get('TMPDIR', '/var/tmp'), ignore_cleanup_errors=True) as work:
        watch(Sandbox(pi, Path(work)), args.extension, whole)


def prepare(argv):
    """Returns the arguments, Pi, the extension and its scenarios."""
    args = arguments(argv)
    pi = locate(args.pi)
    target = find_extension(args.extension, pi)
    found = selected_scenarios(args, target)
    if unknown := [name for name in args.scenario or [] if name not in found]:
        raise CheckFailed(f"no scenario named {unknown[0]}. There is: {', '.join(found) or 'none'}")
    return args, pi, target, found


def main(argv):
    """Returns the exit code."""
    if sys.platform != 'linux':
        raise CheckFailed('needs Linux')
    args, pi, target, found = prepare(argv)
    if args.list:
        print('\n'.join(f'{name}  {file}' for name, file in found.items()) or 'No scenarios')
        return 0
    if args.watch:
        return keep_watching(args, pi)
    against, report, details, raw = examine(args, pi, target, found)
    if args.json:
        print(json.dumps(dict(pi=pi.version, extension=str(target.path), findings=report.items, details=details, raw=raw), indent=1))
    else:
        show(target, against, pi, report, details, plain_reference=args.driver == 'pty' and not args.scenario)
    return report.exit_code()
