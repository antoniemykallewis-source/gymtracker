"""Receipts end-to-end checks.

Runs the test copy (staging/) in headless Chromium at iPhone size, served
from localhost so the service worker, offline mode and updates can be
tested for real. Usage:  python tests/test_app.py   (exit code 1 on failure)
Needs:  pip install playwright  &&  python -m playwright install chromium
"""
import functools, http.server, os, shutil, socketserver, sys, tempfile, threading
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []

def check(cond, msg):
    print(('PASS ' if cond else 'FAIL ') + msg)
    if not cond:
        FAILS.append(msg)

class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

def serve(directory):
    handler = functools.partial(Quiet, directory=directory)
    httpd = socketserver.ThreadingTCPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, 'http://127.0.0.1:%d' % httpd.server_address[1]

def new_page(browser, w=393, h=852):
    ctx = browser.new_context(viewport={'width': w, 'height': h}, device_scale_factor=1, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    errors, external = [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('request', lambda r: external.append(r.url) if not r.url.startswith(('http://127.0.0.1', 'data:', 'blob:')) else None)
    return ctx, page, errors, external

def main():
    tmp = tempfile.mkdtemp()
    shutil.copytree(os.path.join(ROOT, 'staging'), os.path.join(tmp, 'staging'))
    httpd, base = serve(tmp)
    url = base + '/staging/'
    with sync_playwright() as p:
        b = p.chromium.launch()

        # ---------- first visit: test copy, demo data, nothing external ----------
        ctx, pg, errors, external = new_page(b)
        pg.goto(url); pg.wait_for_timeout(900)
        J = pg.evaluate
        check(J("STAGE===true && KEY==='vaBlockTracker-staging'"), 'test copy uses its own storage key')
        check(J("!!document.querySelector('.stagepill')"), 'test copy is labelled')
        check(J("SYNC_ON===false"), 'test copy never syncs to real accounts')
        check(J("Object.keys(S.logs[S.pid]||{}).length")>=3, 'test copy starts on demo data')
        check(J("document.fonts.check(\"900 20px 'Archivo'\") && document.fonts.check(\"500 12px 'Martian Mono'\")"), 'bundled fonts load')
        check(not external, 'nothing loads from other sites: %s' % external[:3])

        # ---------- core train flow (regression) ----------
        J("S.day=days()[2].id; S.idx=0; S.week=3; save(); renderAll();")   # first unlogged day in the demo; pg.wait_for_timeout(300)
        pg.tap('input[data-i="1"][data-f="w"]'); pg.wait_for_timeout(350)
        keys = J("[...document.querySelectorAll('#padGrid .pk')].map(b=>b.dataset.k||'blank')")
        check(keys == ['next', 'rep', '1', '2', '3', '4', '5', '6', '7', '8', '9', '.', '0', 'bs'], 'keypad in phone order with Done and Repeat')
        for k in '235': pg.tap('#padGrid [data-k="%s"]' % k)
        pg.tap('#padGrid [data-k="next"]'); pg.wait_for_timeout(120)
        pg.tap('#padGrid [data-k="8"]'); pg.tap('#padGrid [data-k="next"]'); pg.wait_for_timeout(350)
        check(J("setDone(CUR.e.sets[1]) && CUR.e.sets[1].w===235"), 'a filled set logs itself on Done')
        check(J("document.body.classList.contains('timing')"), 'rest clock starts on log')
        J("showSummary()"); pg.wait_for_timeout(400)
        nxt = J("document.getElementById('sumDone').textContent")
        J("document.getElementById('sumDone').click()"); pg.wait_for_timeout(400)
        check(nxt.startswith('Next up') and J("S.day")==J("days()[3].id"), 'receipt hands off to the next day')

        # ---------- in-app dialogs ----------
        J("S.tab='program'; S.progTab='edit'; save(); renderAll();"); pg.wait_for_timeout(350)
        before = J("days().find(d=>d.id===S.editDay).exercises.length")
        J("document.querySelector('button[data-ed=del]').click()"); pg.wait_for_timeout(250)
        check(J("document.getElementById('dlg').classList.contains('on')"), 'removing a lift asks in-app, not with a browser popup')
        pg.tap('#dlgNo'); pg.wait_for_timeout(250)
        check(J("days().find(d=>d.id===S.editDay).exercises.length")==before, 'Cancel keeps the lift')
        J("document.querySelector('button[data-ed=del]').click()"); pg.wait_for_timeout(250)
        pg.tap('#dlgYes'); pg.wait_for_timeout(250)
        check(J("days().find(d=>d.id===S.editDay).exercises.length")==before-1, 'Remove takes it off')

        # ---------- per-plan versions ----------
        check(J("Object.values(PRESETS).every(p=>p.version!==undefined)"), 'every plan carries its own version')

        # ---------- offline ----------
        pg.reload(); pg.wait_for_timeout(1200)
        check(J("!!navigator.serviceWorker.controller"), 'service worker controls the page')
        ctx.set_offline(True)
        pg.reload(); pg.wait_for_timeout(900)
        check(J("!!document.getElementById('liftTitle') || !!document.getElementById('main').children.length"), 'app opens with no signal')
        check(J("document.fonts.check(\"900 20px 'Archivo'\")"), 'fonts still there offline')
        ctx.set_offline(False)

        # ---------- update hand-off ----------
        swp = os.path.join(tmp, 'staging', 'sw.js')
        src = open(swp).read()
        open(swp, 'w').write(src.replace("const VERSION = '", "const VERSION = 'next-"))
        J("navigator.serviceWorker.getRegistration().then(r=>r.update())"); pg.wait_for_timeout(1800)
        check(J("document.getElementById('upd').classList.contains('on')"), 'a new version shows "New version ready"')
        with pg.expect_navigation(timeout=6000):
            pg.tap('#updGo')
        pg.wait_for_timeout(800)
        check(J("caches.keys().then(k=>k.some(x=>x.includes('next-')))"), 'tapping Update swaps to the new version')
        check(not errors, 'no JS errors: %s' % errors[:3])
        ctx.close()

        # ---------- small phones: sets above the dock, keypad over the tabs ----------
        for (w, h) in [(375, 667), (393, 659)]:
            ctx, pg, errors, _ = new_page(b, w, h)
            pg.goto(url); pg.wait_for_timeout(900)
            J = pg.evaluate
            J("S.day=days()[2].id; S.idx=0; S.week=3; S.tab='train'; save(); location.reload();"); pg.wait_for_timeout(1200)
            gap = J("(()=>{const r=rowEl(nextOpenRow(-1)).getBoundingClientRect();return Math.round(document.getElementById('dock').getBoundingClientRect().top-r.bottom);})()")
            check(gap >= 0, '%dx%d: the next open set is above the dock on open (%dpx clear)' % (w, h, gap))
            J("document.getElementById('dNext').click()"); pg.wait_for_timeout(800)
            gap = J("(()=>{const r=rowEl(nextOpenRow(-1)).getBoundingClientRect();return Math.round(document.getElementById('dock').getBoundingClientRect().top-r.bottom);})()")
            check(gap >= 0 and J("document.getElementById('callBtn').getBoundingClientRect().top>=document.getElementById('bar').offsetHeight-1"),
                  '%dx%d: after Save + next, the call and the next set are both on screen' % (w, h))
            n = J("nextOpenRow(-1)")
            pg.tap('input[data-i="%d"][data-f="w"]' % n); pg.wait_for_timeout(600)
            check(J("document.getElementById('tabs').getBoundingClientRect().top>=innerHeight-1"), '%dx%d: the keypad covers the tab bar' % (w, h))
            check(J("rowEl(PAD.i).getBoundingClientRect().bottom<=document.getElementById('pad').getBoundingClientRect().top"), '%dx%d: the active set stays above the keypad' % (w, h))
            pg.tap('#padX'); pg.wait_for_timeout(300)
            small = J("""(()=>{const ok=new Set(['lp','pad-fill','padX','hapSwitch']);return [...document.querySelectorAll('button,a,input')].filter(e=>{if(!e.offsetParent)return false;const r=e.getBoundingClientRect();if(!r.width||r.bottom<0||r.top>innerHeight)return false;if([...e.classList].some(c=>ok.has(c))||ok.has(e.id))return false;return Math.min(r.width,r.height)<44;}).map(e=>e.id||e.className)})()""")
            check(not small, '%dx%d: every control on the train screen is at least 44px: %s' % (w, h, small))
            check(not J("document.documentElement.scrollWidth>innerWidth+1"), '%dx%d: nothing runs off the side' % (w, h))
            check(not errors, '%dx%d: no JS errors: %s' % (w, h, errors[:3]))
            ctx.close()

        # ---------- text size ----------
        ctx, pg, errors, _ = new_page(b, 375, 667)
        pg.goto(url); pg.wait_for_timeout(900)
        J = pg.evaluate
        check(J("getComputedStyle(document.documentElement).getPropertyValue('--ts').trim()") != '', 'text scale is wired to the page')
        J("document.documentElement.style.setProperty('--ts','1.35');document.documentElement.style.setProperty('--ts2','1.15');"); pg.wait_for_timeout(300)
        check(not J("document.documentElement.scrollWidth>innerWidth+1"), 'largest text size: nothing runs off the side')
        ctx.close()

        # ---------- personal plan stays account-only ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(600)
        J = pg.evaluate
        J("S.tab='program'; S.progTab='plan'; save(); renderAll();"); pg.wait_for_timeout(300)
        names = J("[...document.querySelectorAll('.plan .plan-name')].map(x=>x.textContent)")
        check(len(names) == 2, 'signed out: only the shared plans are listed')
        check(not errors, 'no JS errors (plans): %s' % errors[:3])
        ctx.close()
        b.close()
    httpd.shutdown(); shutil.rmtree(tmp, ignore_errors=True)
    print('\n%d failure(s)' % len(FAILS))
    sys.exit(1 if FAILS else 0)

if __name__ == '__main__':
    main()
