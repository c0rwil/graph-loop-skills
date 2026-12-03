#!/usr/bin/env python3
"""Update the installed Graph Loop checkout and reapply its saved settings."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from graph_loop.common import Context, git, load
from graph_loop.install import install


def check_clean():
    if git(ROOT, '--no-optional-locks', 'status', '--porcelain', '--untracked-files=normal'):
        raise ValueError('The source checkout has local changes. Preserve them before updating, or use --local-only to apply the current files.')


def update():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', help='Use the specified installation home')
    parser.add_argument('--state-dir', help='Use the specified Graph Loop state directory')
    parser.add_argument('--local-only', action='store_true', help='Apply the current source without fetching')
    parser.add_argument('--dry-run', action='store_true', help='Preview the current source without writing or fetching')
    args = parser.parse_args()
    ctx = Context(args.state_dir, args.home)
    config = ctx.config()
    manifest = load(ctx.state / 'install.json', {})
    if not manifest:
        raise ValueError('No existing Graph Loop installation in this state directory. Run gl.py install first or select --state-dir.')
    if manifest.get('source') != str(ROOT) or config.get('source') != str(ROOT):
        raise ValueError('Run the update script from your installed Graph Loop source checkout.')
    if config.get('home') != str(ctx.home):
        raise ValueError('Select the original installation home with --home.')

    settings = dict(skills_dir=config['skills_dir'], graphify_path=config['graphify'],
                    config_dirs=config['locations'], skip_deps=True, isolated=bool(args.home))
    plan = install(ctx, config['platforms'], config['provider'], **settings, dry_run=True)
    if args.dry_run or plan['conflicts']:
        print(json.dumps(plan, indent=2))
        return int(bool(plan['conflicts']))
    if args.local_only:
        result = install(ctx, config['platforms'], config['provider'], **settings)
        print(json.dumps(result, indent=2))
        return 0

    if not (ROOT / '.git').exists():
        raise ValueError('This source has no Git checkout. Use --local-only to apply these files.')
    check_clean()
    upstream = git(ROOT, 'rev-parse', '--symbolic-full-name', '@{upstream}').decode().strip()
    git(ROOT, 'fetch', '--no-tags', '--no-recurse-submodules')
    check_clean()
    git(ROOT, 'merge', '--ff-only', '--no-autostash', '--no-overwrite-ignore', upstream)

    # Apply the installer from the updated revision, including any new migration.
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/update.py'), *sys.argv[1:], '--local-only'])
    if result.returncode:
        print('The source update succeeded. After resolving the installer error, rerun with --local-only.', file=sys.stderr)
    return result.returncode


if __name__ == '__main__':
    try:
        raise SystemExit(update())
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(f'graph-loop update: {exc}', file=sys.stderr)
        raise SystemExit(1)
