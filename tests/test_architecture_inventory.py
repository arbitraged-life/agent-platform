"""Generated architecture excludes installed dependencies and build output."""
import json
from pathlib import Path
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/generate_architecture.py'
SPEC = spec_from_loader('architecture', SourceFileLoader('architecture', str(SCRIPT)))
architecture = module_from_spec(SPEC)
with patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]):
    SPEC.loader.exec_module(architecture)


def generate(root, mode):
    with patch.object(sys, 'argv', [str(SCRIPT), mode, '--root', str(root)]):
        architecture.main()


class ArchitectureInventoryTests(unittest.TestCase):
    def test_ignored_dependencies_do_not_become_runtime_nodes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            architecture.git_output(root, 'init', '--quiet')
            (root / '.gitignore').write_text('node_modules/\ndist/\n')
            for relative in (
                'runtime/plugin/connection.mjs',
                'runtime/plugin/node_modules/vendor/index.mjs',
                'runtime/plugin/dist/bundle.mjs',
            ):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('export const value = 1;\n')
            generate(root, '--write')
            document = (root / 'docs/generated/runtime-map.md').read_text()
            self.assertIn('plugin/connection.mjs', document)
            self.assertNotIn('node_modules', document)
            self.assertNotIn('dist/bundle.mjs', document)
            drawing = json.loads((root / 'docs/diagrams/runtime-map.excalidraw').read_text())
            labels = [element.get('text', '') for element in drawing['elements']]
            self.assertTrue(any('plugin' in label and '1 module' in label for label in labels))

    def test_exported_index_snapshot_remains_checkable_without_git_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            module = root / 'runtime/plugin/connection.mjs'
            module.parent.mkdir(parents=True)
            module.write_text('export const value = 1;\n')
            ignored_sources = (
                'node_modules/vendor/index.mjs',
                'dist/bundle.mjs',
                '.venv/lib/vendor.py',
                '.wrangler/tmp/bundle.mjs',
                '__pycache__/generated.py',
            )
            for relative in ignored_sources:
                ignored = module.parent / relative
                ignored.parent.mkdir(parents=True, exist_ok=True)
                ignored.write_text('export const ignored = 1;\n')
            generate(root, '--write')
            document = (root / 'docs/generated/runtime-map.md').read_text()
            self.assertIn('plugin/connection.mjs', document)
            for relative in ignored_sources:
                self.assertNotIn(relative, document)
            generate(root, '--check')
