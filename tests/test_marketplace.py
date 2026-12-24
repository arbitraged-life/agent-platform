import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MarketplaceTests(unittest.TestCase):
    def setUp(self):
        self.marketplace = json.loads((ROOT / '.claude-plugin/marketplace.json').read_text())
        self.catalog = json.loads((ROOT / 'skills/catalog.json').read_text())['skills']

    def test_each_catalog_skill_ships_in_exactly_one_plugin(self):
        listed = sorted(path for plugin in self.marketplace['plugins'] for path in plugin['skills'])
        expected = sorted('./' + row['path'].removesuffix('/SKILL.md') for row in self.catalog)
        self.assertEqual(listed, expected)

    def test_plugins_ship_only_the_listed_skills(self):
        # A root source with strict false loads the listed folders and nothing from the default skills/ scan.
        for plugin in self.marketplace['plugins']:
            self.assertEqual((plugin['source'], plugin['strict']), ('./', False), plugin['name'])
        self.assertFalse((ROOT / '.claude-plugin/plugin.json').exists())
        for component in ('hooks', 'commands', 'agents', 'bin', '.mcp.json', '.lsp.json'):
            self.assertFalse((ROOT / component).exists(), component)


if __name__ == '__main__':
    unittest.main()
