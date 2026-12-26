#!/usr/bin/env python3
"""
test_start_quality.py – the size the browser player starts on (auto):
480p on any device, 360p on a line known to be slow, the lightest on data
saver or 2G/3G; a smaller one when the computer can't keep up.  Runs startQuality/topIndex/slowLine out of web/player.js
in node, with made-up screens and lines.

    python3 utilities/test_start_quality.py      Exit code 0 = all pass.
"""
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = open(os.path.join(ROOT, "web", "player.js"), encoding="utf-8").read()


def func(name: str) -> str:
    return re.search(rf"^function {name}\(.*?^}}", JS, re.S | re.M).group(0)


def consts(*names: str) -> str:
    return "\n".join(re.search(rf"^const {n} = .*$", JS, re.M).group(0) for n in names)


CASES = r"""
let store = {}, MOBILE, screen, devicePixelRatio, navigator, S;
const stGet = (k) => store[k] ?? null, stSet = (k, v) => { store[k] = v; };
const wallNow = () => Date.now() / 1000, LOG = () => {};
const L = (...n) => n.map((x) => ({ name: x, height: x === 'source' ? null : +x }));
const ALL = L('720', '480', '360', '180');
let fails = 0;
function at(o = {}) {
  store = o.store || {}; MOBILE = !!o.phone; devicePixelRatio = o.phone ? 2 : 1;
  const [w, h] = o.phone || [1920, 1080]; screen = { width: w, height: h };
  navigator = { connection: o.line }; S = { qAuto: true, q: o.q, sched: { qualities: o.list || ALL }, stalls: [] };
  return startQuality(S.sched.qualities);
}
function check(what, got, want) {
  if (got !== want) fails++;
  console.log(`  ${got === want ? 'ok  ' : 'FAIL'} ${what}  (${got})`);
}
const top = () => S.sched.qualities[topIndex(S.sched.qualities)].name, now = Date.now();
check('a computer', at(), '480');                         check('… goes up to', top(), '720');
check('a small phone', at({ phone: [320, 568] }), '480'); check('… goes up to', top(), '480');
check('a larger phone', at({ phone: [390, 844] }), '480'); check('… goes up to', top(), '480');
check('a tablet', at({ phone: [810, 1080] }), '480');     check('… goes up to', top(), '720');
check('Chrome says 8 Mbit/s', at({ line: { downlink: 8, effectiveType: '4g' } }), '480');
check('Chrome says 2 Mbit/s', at({ line: { downlink: 2, effectiveType: '4g' } }), '360');
check('Chrome says 0.5 Mbit/s', at({ line: { downlink: 0.5, effectiveType: '4g' } }), '180');
check('data saver', at({ line: { saveData: true, downlink: 10 } }), '180');
check('3G', at({ line: { effectiveType: '3g', downlink: 5 } }), '180');
check('480p was too much an hour ago', at({ store: { 'pytv.qslow': `${now - 3.6e6}` } }), '360');
check('… 25 hours ago', at({ store: { 'pytv.qslow': `${now - 9e7}` } }), '480');
check('720p proved 5 min ago', at({ store: { 'pytv.qgood': `720@${now - 3e5}` } }), '720');
check('480p froze just now', at({ store: { 'pytv.qcap': `360@${now}@30` } }), '360');
check('no 480p copies: not the originals', at({ list: L('source', '360', '180') }), '360');
check('… on a small phone too', at({ list: L('source', '360', '180'), phone: [320, 568] }), '360');
check("the site's best is 360p", at({ list: L('360', '180') }), '360');
check('only a 720p copy', at({ list: L('720') }), '720');
at({ q: '480' }); slowLine('test', false);
check('480p struggles: 360p now', S.q, '360'); check('… remembered', startQuality(ALL), '360');
at({ q: '720' }); slowLine('test', false);
check('720p struggles: 480p now', S.q, '480'); check('… not taken for a slow line', startQuality(ALL), '480');
// a computer that can't keep up (lagSpan: the share dropped in one 5 s span)
const spans = (size, ...x) => x.forEach((y) => lagSpan(y, size));
at({ q: '720' }); spans('720', .05, .1, .05);             check('a few pictures dropped: 720p stays', S.q, '720');
spans('720', .4, .05, .4);                                check('one bad moment, twice: stays', S.q, '720');
at({ q: '720' }); spans('720', .5, .5);                   check('half of them dropped: 480p', S.q, '480');
check('… in the clip playing now', S.upNow, '480');        check('… no higher for now', top(), '480');
check('… the next visit starts there too', startQuality(ALL), '480');
spans('720', .5, .5, .5);                                 check('… 720p still on screen: waits for it', S.q, '480');
spans('480', .02, .02);                                   check('480p is smooth: stays', S.q, '480');
const held = () => Number(store['pytv.qlag'].split('@')[2]);
check('720p tried again after 10 min', held(), 600);
store['pytv.qlag'] = `480@${Date.now() - 601e3}@600`;     check('… then it may go up', top(), '720');
S.q = '720'; spans('720', .5, .5);                        check('too much again: held for an hour', held(), 3600);
at({ q: '720' }); spans('720', .8, .8); spans('480', .3, .3);
check('480p better, not good: 360p', S.q, '360');          spans('360', .2, .2, .2, .2);
check('360p better, the smallest for this: stays', S.q, '360');
at({ q: '720' }); spans('720', .5, .5); spans('480', .5, .5); spans('360', .45, .45);
check('no size is smoother: back to 720p', S.q, '720');    check('… allowed again', top(), '720');
spans('720', .5, .5, .5, .5);                             check('… and left alone', S.q, '720');
at({ q: '480', list: L('480') }); spans('480', .9, .9, .9); check('only one size: stays', S.q, '480');
process.exit(fails ? 1 : 0);
"""

node = shutil.which("node")
if not node:
    print("node not found: skipped")
    sys.exit(0)
src = "\n".join([consts("START_H", "SLOW_H", "SLOW_FOR", "GOOD_FOR", "CAP_FIRST", "LAG_BAD", "LAG_FIRST"),
                 *map(func, ("atMost", "capInfo", "capSet", "lagInfo", "lagSet", "lagSpan", "topIndex", "startQuality", "slowLine")), CASES])
r = subprocess.run([node, "-e", src], capture_output=True, text=True, timeout=30)
print(r.stdout + r.stderr[-1500:])
print("PASS" if r.returncode == 0 else "FAIL")
sys.exit(r.returncode)
