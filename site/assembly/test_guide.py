#!/usr/bin/env python3
"""
Open every step of the built assembly guide in a browser, on a phone and on a desktop screen.

  python site/assembly/test_guide.py site/_build                        # the site (served on a local port)
  python site/assembly/test_guide.py guide.html                         # a self-contained page
  options: --shots DIR (pictures of each step), --steps g1 g2, --lang it

Fails on any page or console error, on text that overflows sideways and on an empty picture. Needs playwright with chromium.
"""
import argparse
import functools
import http.server
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
FILLED = '''s => { const c = document.querySelector(s); if (!c) return -1; const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let n = 0; for (let i = 3; i < d.length; i += 64) if (d[i] > 20) n++; return n / (d.length / 64); }'''

OWN = ('willReadFrequently', 'GPU stall', 'GL Driver')       # caused by the software renderer and by FILLED itself


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('target', type=Path)
    ap.add_argument('--shots', type=Path)
    ap.add_argument('--steps', nargs='*')
    ap.add_argument('--lang', default='it')
    a = ap.parse_args()
    if a.target.is_dir():
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=str(a.target)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{srv.server_port}/assembly/?lang={a.lang}'
    else:
        url = a.target.resolve().as_uri() + f'?lang={a.lang}'
    if a.shots:
        a.shots.mkdir(parents=True, exist_ok=True)
    errors, n = [], 0
    with sync_playwright() as p:
        b = p.chromium.launch(args=['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'])
        for w, h, tag in ((390, 844, 'phone'), (1200, 900, 'desk')):
            c = b.new_context(viewport=dict(width=w, height=h), is_mobile=tag == 'phone', has_touch=tag == 'phone', color_scheme='light' if tag == 'phone' else 'dark')
            g = c.new_page()
            g.route('https://cdnjs.cloudflare.com/**', lambda r: r.fulfill(path=ROOT / 'site/vendor/three-r128/three.min.js', content_type='application/javascript'))
            g.on('pageerror', lambda e, t=tag: errors.append(f'{t}: {e}'))
            g.on('console', lambda m, t=tag: errors.append(f'{t}: {m.text}') if m.type in ('error', 'warning') and not any(k in m.text for k in OWN) else None)
            g.goto(url)
            g.wait_for_function('window.__g && window.__g.ready()', timeout=120000)
            ids = g.evaluate('window.__g.ids')
            for sid in a.steps or ids:
                g.evaluate(f'window.__g.show({ids.index(sid)})')
                g.wait_for_function('window.__g.ready()', timeout=60000)
                for j in range(g.evaluate('document.querySelectorAll(".seg button").length') or 1):
                    if j:
                        g.evaluate(f'document.querySelector(\'.seg button[data-c="{j}"]\').click()')
                    for t in (0, 0.5, 1):
                        g.evaluate(f'window.__g.seek({t})')
                        for cv in ('#c1', '#c2'):
                            f = g.evaluate(FILLED, cv)
                            if 0 <= f < 0.02:
                                errors.append(f'{tag} {sid} {cv} at {t}: almost empty picture')
                        if a.shots:
                            g.locator('.two > div').first.screenshot(path=a.shots / f'{tag}_{sid}_{j}_{int(t * 10):02d}.png')
                wide = g.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth')
                if wide > 0:
                    errors.append(f'{tag} {sid}: {wide} px too wide')
                n += 1
            g.evaluate('window.__g.shots()')
            g.wait_for_function('!document.querySelector(".gal .ph")', timeout=120000)
            g.evaluate('document.querySelector(".gal button").click()')
            g.wait_for_timeout(300)
            g.keyboard.press('Escape')
            for lang in ('en', 'de', 'it'):
                if g.query_selector(f'#lg button[data-l={lang}]'):
                    g.click(f'#lg button[data-l={lang}]')
                    g.wait_for_function('window.__g.ready()')
                    if g.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth') > 0:
                        errors.append(f'{tag} {lang}: page too wide')
            if a.shots:
                g.evaluate('window.__g.show(0)')
                g.wait_for_timeout(800)
                g.screenshot(path=a.shots / f'{tag}_page.png', full_page=True)
            c.close()
        b.close()
    print(f'{n} step views, {len(errors)} errors')
    for e in errors[:20]:
        print(' ', e)
    raise SystemExit(bool(errors))


if __name__ == '__main__':
    main()
