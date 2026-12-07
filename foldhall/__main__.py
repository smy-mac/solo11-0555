"""Command-line entry point for the offline benches."""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from . import diagnosis, store
from .input import Problem, dump, identity, integer, load


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Problem('INVALID_ARGUMENTS', message)


def command(args, db):
    if args.command == 'init':
        store.initialize(db)
        return {'status': 'OK'}
    if args.command in ('geometry', 'drive', 'field', 'run'):
        with open(args.input, encoding='utf-8') as stream:
            receipt = store.process(db, args.command, load(stream))
        history = store.report(db, receipt['scene'], receipt['revision'])
        return {**receipt, 'entities': history['entities']}
    if args.command == 'report':
        if args.revision is not None:
            integer(args.revision, 0, 256)
        return store.report(db, identity(args.scene), args.revision)
    if args.command == 'audit':
        return store.audit(db, identity(args.scene))
    if args.command == 'diagnose':
        with open(args.input, encoding='utf-8') as stream:
            return diagnosis.process(db, load(stream))
    if args.command == 'diagnosis':
        return diagnosis.query(db, identity(args.ticket))
    from .demo import demo
    return demo(db, Path(__file__).resolve().parent.parent / 'fixtures')


def main(argv=None):
    parser = Parser(prog='python -m foldhall')
    commands = parser.add_subparsers(dest='command', required=True, parser_class=Parser)
    for name in ('init', 'geometry', 'drive', 'field', 'run', 'report', 'audit', 'demo',
                 'diagnose', 'diagnosis'):
        sub = commands.add_parser(name)
        sub.add_argument('--db', required=True)
        if name in ('geometry', 'drive', 'field', 'run', 'diagnose'):
            sub.add_argument('--input', required=True)
        if name in ('report', 'audit'):
            sub.add_argument('--scene', required=True)
        if name == 'diagnosis':
            sub.add_argument('--ticket', required=True)
        if name == 'report':
            sub.add_argument('--revision', type=int)
    try:
        args = parser.parse_args(argv)
        with closing(store.connect(args.db, read_only=args.command in ('report', 'audit', 'diagnosis'))) as db:
            result = command(args, db)
        status = 3 if result.get('status') == 'AUDIT_DIFFERENCE' else 0
    except Problem as exc:
        result, status = {'error': exc.args[0]}, 2
        if len(exc.args) > 1:
            result['detail'] = exc.args[1]
    except (sqlite3.Error, OSError, UnicodeError) as exc:
        busy = isinstance(exc, sqlite3.Error) and getattr(exc, 'sqlite_errorcode', 0) & 255 in (5, 6)
        result = {'error': 'DB_BUSY' if busy else 'IO_ERROR', 'detail': str(exc)}
        status = 3
    print(dump(result))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
