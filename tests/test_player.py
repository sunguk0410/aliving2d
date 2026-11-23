"""engine/player.js: the reaction table picks by intensity; the table is the capsule backend's (its expression names
are the capsule expressions in expressions.user.json, by Korean label)."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')

SCRIPT = r"""
global.window = global; global.requestAnimationFrame = () => 0; global.cancelAnimationFrame = () => {};
require(process.argv[1]);
const P = CapsuleV2Player, t = require(process.argv[2]);
const out = {
  away2: P.pickReaction(t, 'AWAY', 2, () => 0).expression,
  greet: P.pickReaction(t, 'GREETING', 3, () => 0).expression,
  none: P.pickReaction(t, 'NOPE', 1),
  curve: P.curveAt([[0, 0], [1, 2]], 0.25),
};
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, 'needs node')
class PlayerTests(unittest.TestCase):
    def test_pick_reaction(self):
        r = subprocess.run([NODE, '-e', SCRIPT, str(ROOT / 'engine/player.js'), str(ROOT / 'engine/reactions.default.json')],
                           capture_output=True, text=True, encoding='utf-8', check=True)
        out = json.loads(r.stdout)
        self.assertEqual(out['away2'], '삐짐')
        self.assertEqual(out['greet'], '웃음')          # no intensity 3 row: the rows without an intensity
        self.assertIsNone(out['none'])
        self.assertAlmostEqual(out['curve'], 0.5)

    def test_reaction_names_exist(self):
        """Every expression the table names is one of the capsule expressions (by label), every motion a kept one."""
        t = json.loads((ROOT / 'engine/reactions.default.json').read_text(encoding='utf-8'))
        user = json.loads((ROOT / 'expressions.user.json').read_text(encoding='utf-8'))['expressions']
        labels = {e['label'] for e in user.values()} | set(user)
        for trig, rows in t['reactions'].items():
            for c in rows:
                for k in ('expression', 'then'):
                    if k in c:
                        self.assertIn(c[k], labels, trig)
                if 'motion' in c:
                    self.assertIn(c['motion'], ('idle', 'talk'), trig)


if __name__ == '__main__':
    unittest.main()
