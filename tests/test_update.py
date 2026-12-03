import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from graph_loop.common import SOURCE, git, load, save


class Update(unittest.TestCase):
    def test_fast_forward_and_reapply_saved_settings(self):
        with tempfile.TemporaryDirectory(prefix='graph loop update ') as tmp:
            base = Path(tmp).resolve()
            origin = base / 'origin'
            origin.mkdir()
            git(origin, 'init', '-qb', 'main')
            git(origin, 'config', 'user.name', 'test')
            git(origin, 'config', 'user.email', 'test@example.invalid')
            for name in ('graph_loop', 'adapters', 'prompts', 'skills', 'scripts'):
                shutil.copytree(SOURCE / name, origin / name, ignore=shutil.ignore_patterns('__pycache__'))
            for name in ('gl.py', 'README.md'):
                shutil.copy2(SOURCE / name, origin)
            git(origin, 'add', '.')
            git(origin, 'commit', '-qm', 'initial bundle')
            repo = base / 'installed source'
            git(base, 'clone', '-q', str(origin), str(repo))
            original = git(repo, 'rev-parse', 'HEAD')
            home = base / 'isolated home'
            state = home / 'custom state'
            skills = home / 'custom skills'
            harness = home / 'custom claude'
            settings = harness / 'settings.json'
            save(settings, {'model': 'user-model', 'hooks': {'Stop': [{'hooks': [
                {'type': 'command', 'command': 'echo user'}
            ]}]}})
            provider = {'provider': 'litellm', 'gateway': 'https://gateway.example.invalid/v1',
                        'main_model': 'exact-model', 'workers': {'bulk-reader': {'model': 'reader'}}}
            config_file = base / 'provider.json'
            save(config_file, provider)
            graphify = os.environ.get('GRAPH_LOOP_GRAPHIFY') or shutil.which('graphify')
            common = ['--home', str(home), '--state-dir', str(state)]
            env = {**os.environ, 'CLAUDE_CONFIG_DIR': str(harness)}
            subprocess.run([sys.executable, str(repo / 'gl.py'), *common, 'install', '--platform', 'claude',
                            '--config', str(config_file), '--skills-dir', str(skills), '--graphify', graphify,
                            '--skip-deps'], env=env, check=True, capture_output=True)
            workspace = state / 'workspaces/example/workspace.json'
            save(workspace, {'name': 'example', 'members': []})
            installed = (state / 'config.json').read_bytes()
            before = settings.read_bytes()
            instructions = harness / 'CLAUDE.md'
            installer = origin / 'graph_loop/install.py'
            marker = 'Workflow instructions from the next revision.'
            installer.write_text(installer.read_text().replace('For coding tasks, use the graph-loop skill.', marker))
            git(origin, 'add', 'graph_loop/install.py')
            git(origin, 'commit', '-qm', 'update workflow')
            env['CLAUDE_CONFIG_DIR'] = str(home / 'another folder')
            command = [sys.executable, str(repo / 'scripts/update.py'), *common]

            preview = subprocess.run([*command, '--dry-run'], env=env, check=True, capture_output=True, text=True)
            self.assertEqual(json.loads(preview.stdout)['actions'], [])
            self.assertEqual(git(repo, 'rev-parse', 'refs/remotes/origin/main'), original)
            self.assertEqual(settings.read_bytes(), before)
            readme = repo / 'README.md'
            original_readme = readme.read_bytes()
            readme.write_text('Local changes')
            rejected = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('local changes', rejected.stderr)
            self.assertEqual(readme.read_text(), 'Local changes')
            self.assertEqual(git(repo, 'rev-parse', 'HEAD'), original)
            readme.write_bytes(original_readme)

            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            self.assertEqual(git(repo, 'rev-parse', 'HEAD'), git(origin, 'rev-parse', 'HEAD'))
            self.assertIn(marker, instructions.read_text())
            self.assertEqual((state / 'config.json').read_bytes(), installed)
            self.assertEqual(settings.read_bytes(), before)
            self.assertEqual(load(workspace), {'name': 'example', 'members': []})
            self.assertFalse((home / 'another folder').exists())
            self.assertTrue((skills / 'graph-loop').is_symlink())

            git(repo, 'config', 'user.name', 'test')
            git(repo, 'config', 'user.email', 'test@example.invalid')
            git(repo, 'commit', '--allow-empty', '-qm', 'local revision')
            git(origin, 'commit', '--allow-empty', '-qm', 'remote revision')
            local_head = git(repo, 'rev-parse', 'HEAD')
            diverged = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertNotEqual(diverged.returncode, 0)
            self.assertIn('fast-forward', diverged.stderr)
            self.assertEqual(git(repo, 'rev-parse', 'HEAD'), local_head)
            self.assertEqual(settings.read_bytes(), before)
