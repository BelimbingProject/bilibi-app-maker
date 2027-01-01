#!/usr/bin/env python3
"""Read an application's nightly profile: the choices a scheduled build makes that are its own.

    nightly_profile.py <application root> check            validate nightly.toml and print it
    nightly_profile.py <application root> shell            the same values as shell assignments
    nightly_profile.py <application root> tag              the tag of a build that starts now
    nightly_profile.py <application root> check-tag TAG    refuse a tag that is not this minute's
                                         [--delivered]     ...or only one dated ahead of now

The profile is nightly.toml in the application root, reviewed like setup.toml.
It holds no secrets and nothing the operator decides on the build host: the
schedule, signing keys and identity, where a build is delivered, and database
backup and rollback stay out of it. Every value has a closed form, so a
password, token or URL has no field to go in.
"""
import argparse
from datetime import datetime
from pathlib import Path
import re
import shlex
import sys
import time
import tomllib
import zoneinfo

NAME = 'nightly.toml'
FORMAT = 1
# A hand-given tag may be this many seconds old when the build starts.
GRACE = 300
STAMP = '%Y-%m-%d-%H%M'
OPERATOR = frozenset({
    'schedule', 'timer', 'signing', 'key', 'keys', 'identity', 'destination', 'deliver', 'delivery',
    'host', 'database', 'backup', 'backups', 'rollback', 'secret', 'secrets', 'token', 'password',
})
REPOSITORY = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}')
PREFIX = re.compile(r'[a-z][a-z0-9]{0,23}')
TIMEZONE = re.compile(r'[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+){0,2}')
# The label build history files these runs under (build_history.LABEL_RE).
HISTORY = re.compile(r'[a-z][a-z0-9-]{0,47}')
IMAGE = re.compile(r'[a-z0-9][a-z0-9._/-]{0,127}:[A-Za-z0-9_][A-Za-z0-9._-]{0,127}@sha256:[0-9a-f]{64}')


def _text(pattern, what):
    def check(value):
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError(f'{what} is not valid: {value!r}')
        return value
    return check


def _count(low, high, what):
    def check(value):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f'{what} must be a whole number from {low} to {high}')
        return value
    return check


def _timezone(value):
    _text(TIMEZONE, 'tag.timezone')(value)
    try:
        zoneinfo.ZoneInfo(value)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f'tag.timezone is not a known time zone: {value!r}') from None
    return value


# section -> key -> (check, required). The empty section is the top of the file.
SCHEMA = {
    '': {'repository': (_text(REPOSITORY, 'repository'), True)},
    'tag': {'prefix': (_text(PREFIX, 'tag.prefix'), True), 'timezone': (_timezone, True)},
    'build': {'history': (_text(HISTORY, 'build.history'), True),
              'keep': (_count(1, 99, 'build.keep'), True),
              'jobs': (_count(1, 512, 'build.jobs'), False)},
    'check': {'postgres_image': (_text(IMAGE, 'check.postgres_image'), False)},
}
REQUIRED_SECTIONS = ('tag', 'build')


def _refuse_unknown(names, allowed, where):
    for name in sorted(set(names) - set(allowed)):
        if name.lower() in OPERATOR:
            raise ValueError(f'{where}{name} stays under operator control on the build host; '
                             f'keep it out of {NAME}')
        raise ValueError(f'Unknown {NAME} key: {where}{name}')


def validate(data):
    """Return the profile as {section: {key: value}}, or raise ValueError naming the first fault."""
    if data.get('format') != FORMAT:
        raise ValueError(f'Use format = {FORMAT} in {NAME}')
    sections = [name for name in SCHEMA if name]
    _refuse_unknown(data, ['format', *SCHEMA[''], *sections], '')
    profile = {}
    for section, keys in SCHEMA.items():
        table = data if not section else data.get(section)
        where = f'{section}.' if section else ''
        if table is None:
            if section in REQUIRED_SECTIONS:
                raise ValueError(f'{NAME} needs a [{section}] section')
            continue
        if not isinstance(table, dict):
            raise ValueError(f'{section} must be a section in {NAME}')
        if section:
            _refuse_unknown(table, keys, where)
        values = {}
        for key, (check, required) in keys.items():
            if key in table:
                values[key] = check(table[key])
            elif required:
                raise ValueError(f'{NAME} needs {where}{key}')
        profile[section] = values
    return profile


def load(root):
    path = Path(root) / NAME
    try:
        with path.open('rb') as stream:
            data = tomllib.load(stream)
    except FileNotFoundError:
        raise ValueError(f'No {NAME} in {Path(root)}; this application has no nightly profile') from None
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f'{NAME} is not valid TOML: {error}') from None
    return validate(data)


def flat(profile):
    """The profile as (dotted name, value) pairs, in schema order."""
    return [(f'{section}.{key}' if section else key, profile[section][key])
            for section, keys in SCHEMA.items() if section in profile
            for key in keys if key in profile[section]]


def shell(profile):
    """Assignments a build script can evaluate: BILIBI_NIGHTLY_TAG_PREFIX=nightly, and so on."""
    return '\n'.join(f"BILIBI_NIGHTLY_{name.replace('.', '_').upper()}={shlex.quote(str(value))}"
                     for name, value in flat(profile))


def tag_for(profile, now=None):
    """The tag of a build that starts now: the prefix and the minute, in the profile's time zone."""
    zone = zoneinfo.ZoneInfo(profile['tag']['timezone'])
    moment = datetime.fromtimestamp(time.time() if now is None else now, zone)
    return f"{profile['tag']['prefix']}-{moment.strftime(STAMP)}"


def check_tag(profile, tag, now=None, delivered=False):
    """Refuse a tag that does not name the current minute.

    A tag dated ahead of real time would make the next real build look already
    done. A build accepts a tag up to five minutes old; with `delivered`, a
    finished build of any age is accepted and only a future one is refused.
    """
    prefix, zone = profile['tag']['prefix'], profile['tag']['timezone']
    form = f'{prefix}-YYYY-MM-DD-HHMM'
    if not isinstance(tag, str) or not re.fullmatch(re.escape(prefix) + r'-\d{4}-\d{2}-\d{2}-\d{4}', tag):
        raise ValueError(f'The tag must be {form}')
    try:
        named = datetime.strptime(tag[len(prefix) + 1:], STAMP)
    except ValueError:
        raise ValueError(f'{tag} is not a real date and time') from None
    tz = zoneinfo.ZoneInfo(zone)
    # A repeated local minute has two possible instants.
    instants = [named.replace(tzinfo=tz, fold=fold).timestamp() for fold in (0, 1)]
    current = time.time() if now is None else now
    past = [instant for instant in instants if instant <= current]
    if not past:
        raise ValueError(f'{tag} is dated ahead of the current {zone} time; refusing it')
    age = current - max(past)
    if not delivered and age >= GRACE:
        raise ValueError(f'{tag} is not the current {zone} time; refusing it')
    return tag


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('root', type=Path)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('check', 'shell', 'tag'):
        commands.add_parser(name)
    tagged = commands.add_parser('check-tag')
    tagged.add_argument('tag')
    tagged.add_argument('--delivered', action='store_true')
    args = parser.parse_args(argv)
    try:
        profile = load(args.root)
        if args.command == 'check':
            print('\n'.join(f'{name} = {value}' for name, value in flat(profile)))
        elif args.command == 'shell':
            print(shell(profile))
        elif args.command == 'tag':
            print(tag_for(profile))
        else:
            print(check_tag(profile, args.tag, delivered=args.delivered))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
