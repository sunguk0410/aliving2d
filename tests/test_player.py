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

    def test_lip_sync(self):
        """mouth(): opens at least that far over the expression's mouth, lets go 150 ms after the last call; the
        loudness → mouth mapping keeps silence closed."""
        script = r"""
global.window = global; global.requestAnimationFrame = () => 0; global.cancelAnimationFrame = () => {};
let clock = 1000; global.performance = { now: () => clock };
require(process.argv[1]);
const P = CapsuleV2Player;
const model = { json: { params: [{ id: 'mouthOpen', default: 0 }, { id: 'mouthWide', default: 0 }] },
  params: { mouthOpen: 0.3, mouthWide: 0 },
  set(id, v) { this.params[id] = v; }, step() {}, draw() {} };
const p = new P.Player(model, { blink: false, breath: false, idle: false, autoLook: false });
const out = {};
p.mouth(0.8); p.frame(clock); out.open = model.params.mouthOpen;
p.mouth(0.1); clock += 16; p.frame(clock); out.under = model.params.mouthOpen;   // under the expression's 0.3
out.round = model.params.mouthWide;
for (let i = 0; i < 60; i++) { clock += 16; p.frame(clock); }   // let go: open back to the expression, width to 0
out.released = model.params.mouthOpen; out.wide = model.params.mouthWide;
out.silent = P.mouthLevel(new Float32Array(64).fill(0.01));
out.loud = P.mouthLevel(new Float32Array(64).fill(0.5));
console.log(JSON.stringify(out));
"""
        r = subprocess.run([NODE, '-e', script, str(ROOT / 'engine/player.js')],
                           capture_output=True, text=True, encoding='utf-8', check=True)
        out = json.loads(r.stdout)
        self.assertAlmostEqual(out['open'], 0.8)
        self.assertAlmostEqual(out['under'], 0.3)
        self.assertLess(out['round'], 0)                    # rounding toward 'o' while talking
        self.assertAlmostEqual(out['released'], 0.3)
        self.assertAlmostEqual(out['wide'], 0, places=3)
        self.assertEqual(out['silent'], 0)
        self.assertEqual(out['loud'], 1)


if __name__ == '__main__':
    unittest.main()
