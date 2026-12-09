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
        J("Promise.all([caches.open('receipts-live-2026.01.01-1'),caches.open('receipts-2026.01.01-1')]).then(()=>1)")
        swp = os.path.join(tmp, 'staging', 'sw.js')
        src = open(swp).read()
        open(swp, 'w').write(src.replace("const VERSION = '", "const VERSION = 'next-"))
        J("navigator.serviceWorker.getRegistration().then(r=>r.update())"); pg.wait_for_timeout(1800)
        check(J("document.getElementById('upd').classList.contains('on')"), 'a new version shows "New version ready"')
        with pg.expect_navigation(timeout=6000):
            pg.tap('#updGo')
        pg.wait_for_timeout(800)
        check(J("caches.keys().then(k=>k.some(x=>x.includes('next-')))"), 'tapping Update swaps to the new version')
        ck = J("caches.keys()")
        check('receipts-live-2026.01.01-1' in ck and 'receipts-2026.01.01-1' not in ck and all(k.startswith('receipts-staging-') or k.startswith('receipts-live-') for k in ck),
              'the test copy clears only its own old caches, never the live app’s: %s' % ck)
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

        # ---------- history: dates, calendar, cycles, moving lifts ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(900)
        J = pg.evaluate
        J("S.day=days()[2].id; S.idx=0; S.week=3; S.tab='train'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("fillRow(nextOpenRow(-1),205,8,true)"); pg.wait_for_timeout(200)
        check(J("CUR.e.d===localDate(Date.now())"), 'a logged lift is dated today')
        check(J("Object.values(S.logs[S.pid]).every(W=>Object.values(W).every(D=>Object.values(D).every(e=>!hasData(e)||!!e.d)))"), 'every logged lift has a date (demo back-filled)')
        J("delete S.logs[S.pid]['1'][days()[0].id][days()[0].exercises[0].id].d; save(); location.reload();"); pg.wait_for_timeout(1000)
        check(J("!!S.logs[S.pid]['1'][days()[0].id][days()[0].exercises[0].id].d"), 'old entries without a date get one from when they were saved')
        # calendar
        J("S.tab='weeks'; S.wkView='cal'; S.calM=null; save(); renderAll();"); pg.wait_for_timeout(300)
        check(J("allSessions().length")>=13, 'calendar sees every demo session: %d' % J("allSessions().length"))
        first = J("allSessions()[allSessions().length-1].date")
        J("(d)=>{S.calM=d.slice(0,7); S.calD=d; save(); renderCalendar();}", first); pg.wait_for_timeout(300)
        check(J("document.querySelectorAll('.cal-c.on').length")>=1 and J("document.querySelectorAll('.cal-s .cal-l').length")>=1, 'calendar marks training days and lists the lifts for a day')
        check(not J("document.documentElement.scrollWidth>innerWidth+1"), 'calendar fits the screen')
        # PB across cycles + next cycle
        J("S.tab='train'; S.week=12; S.day=days()[days().length-1].id; S.idx=0; save(); renderAll();"); pg.wait_for_timeout(300)
        J("fillRow(nextOpenRow(-1),100,10,true)"); pg.wait_for_timeout(200)
        J("showSummary()"); pg.wait_for_timeout(400)
        check(J("document.getElementById('sumDone').textContent")=='Cycle 1 doneNext cycle', 'the last day of week 12 offers the next cycle')
        J("document.getElementById('sumDone').click()"); pg.wait_for_timeout(300)
        check(J("document.getElementById('dlg').classList.contains('on')"), 'starting a cycle asks first')
        pg.tap('#dlgYes'); pg.wait_for_timeout(500)
        check(J("cycleNo()===2 && S.week===1 && !!archOf()[1] && Object.keys(archOf()[1].logs).length>=3 && Object.values(S.logs[S.pid]).every(W=>Object.values(W).every(D=>Object.values(D).every(e=>!hasData(e))))"), 'cycle 1 is filed and cycle 2 starts with nothing logged, at week 1')
        check(J("document.getElementById('wkA').textContent").startswith('C2'), 'header shows cycle 2')
        J("S.day=days()[0].id; S.idx=0; save(); renderAll();"); pg.wait_for_timeout(300)
        check(J("CUR.rd.head")!='Baseline it.' and J("!!(CUR.rd.last&&CUR.rd.last.cyc===1)"), 'week 1 of cycle 2 has a real call from cycle 1')
        check(J("CUR.rd.last.week")==3, 'the carried-over numbers come from the last full week, not a deload')
        check('C1' in J("document.getElementById('gL').textContent"), 'the gauge says it is comparing against cycle 1')
        best1 = J("bestBefore(days()[0].id, days()[0].exercises[0].id, 1)")
        check(best1 > 0, 'personal bests reach back into cycle 1')
        # weeks: browse the finished cycle
        J("S.tab='weeks'; S.wkView='cycle'; S.wkCyc=1; save(); renderAll();"); pg.wait_for_timeout(300)
        check('READ ONLY' in J("document.querySelector('#main .count').textContent") and J("document.querySelectorAll('.wkval.on').length")>0, 'Weeks shows the finished cycle, read only')
        J("document.querySelector('.wkval.on').click()"); pg.wait_for_timeout(200)
        check(J("S.tab")=='weeks', 'a finished cycle cannot be edited from Weeks')
        # sync across cycles
        J("""(()=>{ const r=JSON.parse(JSON.stringify(S)); r.t=1; r.cyc={}; r.cyc[S.pid]=1; r.arch={}; r.logs={}; r.logs[S.pid]={'6':{}};
           r.logs[S.pid]['6'][days()[0].id]={}; r.logs[S.pid]['6'][days()[0].id][days()[0].exercises[0].id]={sets:[{w:300,r:5}],t:5,d:'2026-01-01'};
           mergeState(r); })()""")
        check(J("!!archOf()[1].logs['6'] && !S.logs[S.pid]['6']"), 'sync: a phone still on cycle 1 files its sets into cycle 1, not cycle 2')
        J("""(()=>{ const r=JSON.parse(JSON.stringify(S)); r.t=1; r.cyc={}; r.cyc[S.pid]=3; r.logs={}; r.logs[S.pid]={'2':{}};
           r.logs[S.pid]['2'][days()[0].id]={}; r.logs[S.pid]['2'][days()[0].id][days()[0].exercises[0].id]={sets:[{w:200,r:8}],t:9,d:'2026-02-01'};
           window.__c2=JSON.stringify(S.logs[S.pid]); mergeState(r); })()""")
        check(J("cycleNo()===3 && !!S.logs[S.pid]['2'] && JSON.stringify(archOf()[2].logs)===window.__c2"), 'sync: a phone that started cycle 3 wins, and this phone files its cycle 2')
        # move a lift with its history
        J("S.tab='program'; S.progTab='edit'; S.editDay=days()[0].id; save(); renderAll();"); pg.wait_for_timeout(300)
        xid = J("days()[0].exercises[0].id")
        J("(x)=>{ const L=S.logs[S.pid]; L['1']=L['1']||{}; L['1'][days()[0].id]=L['1'][days()[0].id]||{}; L['1'][days()[0].id][x]={sets:[{w:135,r:10}],t:Date.now(),d:localDate(Date.now())}; save(); }", xid)
        J("document.querySelector('button[data-ed=move]').click()"); pg.wait_for_timeout(300)
        check(J("document.querySelectorAll('#dlg .opt').length")==J("days().length-1"), 'Move offers every other day')
        to = J("days()[1].id")
        J("document.querySelector('#dlg .opt').click()"); pg.wait_for_timeout(300)
        check(J("(x)=>getDay(days()[1].id).exercises.some(e=>e.id===x) && !getDay(days()[0].id).exercises.some(e=>e.id===x)", xid), 'the lift moves to the chosen day')
        check(J("(x)=>!!S.logs[S.pid]['1'][days()[1].id][x] && !S.logs[S.pid]['1'][days()[0].id][x]", xid), 'its logged numbers move with it')
        check(not errors, 'no JS errors (history): %s' % errors[:3])
        ctx.close()

        # ---------- exercise library, history across plans, kg ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        check(J("LIB.length")>=90, 'the library knows 90+ lifts')
        check(J("S.programs['heavy-rotation'].days[0].exercises[0].lib")=='bench-bb', 'plan lifts link to the library by name')
        check(J("libMatch('Pull Ups')==='pullup' && libMatch('Pec Deck Fly')==='fly-pec-deck' && libMatch('Shoulder Press')===null && libMatch('Barbell or DB Bench Press')===null"), 'clear names link, unclear names stay unlinked instead of guessing')
        check(J("Object.values(PRESETS).filter(P=>!P.by).reduce((n,P)=>n+P.days.reduce((m,d)=>m+d.exercises.filter(x=>!x.lib).length,0),0)")<=2, 'all but two built-in lifts are linked')
        # one plan's pulldowns carry into another plan
        J("""(()=>{ switchPlan('heavy-rotation'); const d=days().find(x=>x.exercises.some(e=>e.id==='latPulldown'));
            const L=S.logs['heavy-rotation']; L['2']=L['2']||{}; L['2'][d.id]=L['2'][d.id]||{};
            L['2'][d.id].latPulldown={sets:[{w:150,r:10},{w:150,r:10},{w:150,r:9}],t:Date.now()-86400000,d:localDate(Date.now()-86400000)};
            switchPlan('booty-buster'); S.week=1; S.day=days().find(x=>x.exercises.some(e=>e.name==='Lat Pulldown')).id; S.idx=0; save(); renderAll(); })()""")
        pg.wait_for_timeout(300)
        rd = J("(()=>{ const r=readout(S.day,lift(),S.week); return {head:r.head, plan:r.last&&r.last.plan, wt:r.action&&r.action.wt, reps:r.action&&r.action.reps}; })()")
        check(rd['plan']=='heavy-rotation' and rd['head'].startswith('Carried'), 'a lift new to this plan picks up its history from another plan: %s' % rd)
        check(rd['wt']==145 and rd['reps']==10, 'the carried call is rebuilt for this plan\'s reps (150x10 at 10-12 -> 145x10): %s' % rd)
        check('Heavy Rotation' in J("document.querySelector('.read-lbl').textContent"), 'Last time names the plan it came from')
        check(J("prevEntry(S.day,lift().id,1,1)===null"), 'the stall check never reads another plan')
        AGE = """(ms)=>{ const L=S.logs['heavy-rotation']; window.__aged=window.__aged||[];
            Object.keys(L).forEach(w=>Object.keys(L[w]).forEach(d=>Object.keys(L[w][d]).forEach(x=>{ const ex=exIn('heavy-rotation',x), e=L[w][d][x];
              if(ex&&ex.lib==='pulldown'&&hasData(e)){ if(ms){ window.__aged.push([e,e.t,e.d]); e.t=Date.now()-ms; e.d=localDate(e.t); } } })));
            if(!ms){ window.__aged.forEach(([e,t,d])=>{ e.t=t; e.d=d; }); window.__aged=[]; } save(); }"""
        J(AGE, 200*86400000)
        check(J("readout(S.day,lift(),S.week).head")=='Baseline it.', 'months-old numbers from another plan are not carried over')
        J(AGE, 0)
        check(J("readout(S.day,lift(),S.week).head").startswith('Carried'), 'recent ones are')
        check(J("bestBefore(S.day,lift().id,S.week)")>=200, 'personal bests count the other plan too')
        # the lift sheet
        pg.tap('#liftTitle'); pg.wait_for_timeout(450)
        check(J("document.getElementById('shLift').classList.contains('on')"), 'tapping the lift name opens its sheet')
        sheet = J("document.getElementById('shLift').textContent")
        check('Every time' in sheet and 'Heavy Rotation' in sheet and 'Lean back slightly' in sheet, 'the sheet has the cue and every time, across plans')
        check(J("document.querySelectorAll('#shLift .lh:not(.lh-h)').length")>=1, 'the sheet lists the logged sessions')
        J("closeS()"); pg.wait_for_timeout(300)
        check(J("!!document.querySelector('.call-safe')"), 'the call carries the safety note')
        check(J("!!document.getElementById('histAll')"), 'Previous links to the full history')
        # kilos
        J("S.tab='program'; S.progTab='data'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("document.querySelector('#segUnit button[data-u=kg]').click()"); pg.wait_for_timeout(250)
        check(J("S.unit")=='kg', 'Data has an lb / kg switch')
        J("""(()=>{ switchPlan('heavy-rotation'); S.tab='train'; S.week=6; S.day=days()[0].id; S.idx=0;
            const L=S.logs['heavy-rotation']; L['5']=L['5']||{}; L['5'][S.day]=L['5'][S.day]||{};
            L['5'][S.day].bench={sets:[{w:100*LB,r:6},{w:100*LB,r:6},{w:100*LB,r:5}],t:Date.now()-86400000,d:localDate(Date.now()-86400000)};
            delete (L['6']||{})[S.day]; save(); renderAll(); })()""")
        pg.wait_for_timeout(300)
        check(J("document.querySelector('input[data-i=\"1\"][data-f=\"w\"]').placeholder")=='100', 'last week shows in kilos')
        pg.tap('input[data-i="1"][data-f="w"]'); pg.wait_for_timeout(300)
        check('kg' in J("document.getElementById('padLbl').textContent"), 'the keypad says which unit it is typing')
        for k in ['1','0','2','.','5']: pg.tap('#padGrid [data-k="%s"]' % k)
        pg.tap('#padGrid [data-k="next"]'); pg.wait_for_timeout(120)
        pg.tap('#padGrid [data-k="6"]'); pg.tap('#padGrid [data-k="next"]'); pg.wait_for_timeout(400)
        check(J("Math.abs(CUR.e.sets[1].w-102.5*LB)<0.001"), 'kilos typed are stored as pounds underneath')
        check(J("document.querySelector('input[data-i=\"1\"][data-f=\"w\"]').value")=='102.5', 'and shown back in kilos')
        pl = J("document.getElementById('plateSlot').textContent")
        check('kg' in pl and '25' in pl and '15' in pl and '1.25' in pl, 'plates in kilos on a 20 kg bar: %s' % pl)
        check(J("Math.round(increment(100*LB,{bar:45})/LB*100)/100")==5 and J("Math.round(increment(60*LB,{bar:45})/LB*100)/100")==2.5, 'kilo jumps: 5 kg heavy barbell, 2.5 lighter')
        check(J("Math.round(loadable(101*LB)/LB*100)/100")==100, 'calls round to weights you can load in kilos')
        check(J("fmtW(225)")=='102.1' and J("(()=>{ S.unit='lb'; const v=fmtW(102.5*LB); S.unit='kg'; return v; })()")=='226', 'pounds and kilos print cleanly both ways')
        J("S.unit='lb'; save();")
        # add a lift from the library
        J("S.tab='program'; S.progTab='edit'; S.editDay=days()[0].id; save(); renderAll();"); pg.wait_for_timeout(300)
        n0 = J("getDay(S.editDay).exercises.length")
        J("document.querySelector('button[data-ed=add]').click()"); pg.wait_for_timeout(300)
        check(J("document.querySelectorAll('#llist .opt').length")>=90, 'Add opens the library')
        pg.fill('#lsearch', 'hip thr'); pg.wait_for_timeout(150)
        check(J("document.querySelector('#llist .opt span').textContent")=='Barbell Hip Thrust', 'search narrows the list')
        J("document.querySelector('#llist .opt').click()"); pg.wait_for_timeout(300)
        x = J("(()=>{ const a=getDay(S.editDay).exercises; return a[a.length-1]; })()")
        check(J("getDay(S.editDay).exercises.length")==n0+1 and x['lib']=='hip-thrust' and x['m'].get('glutes')==1 and x.get('bar')==45, 'a library lift comes in linked, with its muscles and bar: %s' % {k:x.get(k) for k in ('name','lib','bar')})
        J("document.querySelector('button[data-ed=add]').click()"); pg.wait_for_timeout(300)
        pg.fill('#lsearch', 'Zercher Squat'); pg.wait_for_timeout(150)
        J("document.querySelector('#llist .opt-own').click()"); pg.wait_for_timeout(300)
        x = J("(()=>{ const a=getDay(S.editDay).exercises; return a[a.length-1]; })()")
        check(x['name']=='Zercher Squat' and not x.get('lib'), 'a lift that is not on the list can still be added')
        J("""(()=>{ const a=getDay(S.editDay).exercises, x=a[a.length-1]; const i=document.querySelector('input[data-ed=name][data-id="'+x.id+'"]');
            i.value='Leg Press'; i.dispatchEvent(new Event('input',{bubbles:true})); })()""")
        check(J("(()=>{ const a=getDay(S.editDay).exercises; return a[a.length-1].lib; })()")=='leg-press', 'renaming a lift re-links it')
        check(not errors, 'no JS errors (library, kg): %s' % errors[:3])
        ctx.close()

        # ---------- set types, bodyweight and timed lifts, supersets ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        J("""(()=>{ switchPlan('heavy-rotation'); S.tab='train'; S.week=6; S.day=days()[0].id; S.idx=1; S.timerMode='auto';
            const L=S.logs['heavy-rotation']; delete (L['6']||{})[S.day]; save(); renderAll(); })()""")
        pg.wait_for_timeout(300)
        # set types
        J("document.querySelector('[data-sk=\"2\"]').click()"); pg.wait_for_timeout(150)
        check(J("CUR.e.sets[2].k")=='f' and J("document.querySelector('[data-sk=\"2\"]').textContent")=='F', 'tapping a set number marks it to failure')
        J("document.querySelector('[data-sk=\"2\"]').click()"); pg.wait_for_timeout(150)
        check(J("CUR.e.sets[2].k")=='d', 'again marks it a drop set')
        J("document.querySelector('[data-sk=\"2\"]').click()"); pg.wait_for_timeout(150)
        check(J("CUR.e.sets[2].k===undefined && document.querySelector('[data-sk=\"2\"]').textContent==='02'"), 'and again puts it back')
        rd = J("""(()=>{ const ex=days()[0].exercises[1], d=days()[0].id, L=S.logs['heavy-rotation'];
            L['5']=L['5']||{}; L['5'][d]=L['5'][d]||{};
            L['5'][d][ex.id]={x:ex.id,sets:[{w:60,r:10},{w:60,r:10},{w:60,r:10},{w:40,r:6,k:'d'}],t:Date.now()-86400000,d:localDate(Date.now()-86400000)};
            const r=readout(d,ex,6); return {tone:r.tone,wt:r.action&&r.action.wt}; })()""")
        check(rd['tone']=='up' and rd['wt']>60, 'a drop set under the range does not hold back the jump: %s' % rd)
        # bodyweight
        r = J("""(()=>{ S.bw=200; const ex=days()[1].exercises.find(x=>x.id==='pullUp'); ex.kind='bw'; const d=days()[1].id, L=S.logs['heavy-rotation'];
            L['5'][d]=L['5'][d]||{}; L['5'][d].pullUp={x:'pullUp',sets:[{w:0,r:10},{w:0,r:10},{w:0,r:10}],t:Date.now()-86400000,d:localDate(Date.now()-86400000)};
            S.day=d; S.idx=days()[1].exercises.indexOf(ex); save(); renderAll();
            const rr=readout(d,ex,6); return {wt:rr.action.wt, call:document.querySelector('.call-v').textContent, head:document.querySelector('.sethead').textContent,
              est:bestSet(L['5'][d].pullUp).est, ton:tonnage({x:'pullUp',sets:[{w:25,r:8}]})}; })()""")
        pg.wait_for_timeout(200)
        check(r['wt']==2.5 and r['call'].startswith('+2.5'), 'bodyweight lift: topping the range adds a little weight: %s' % r)
        check('Added' in r['head'] and r['est']==267, 'bodyweight lift logs what is added and scores bodyweight plus it')
        check(r['ton']==200, 'its volume counts only the added weight')
        check(J("document.querySelector('.read-sets').textContent").startswith('BW'), 'last time reads BW, not 0')
        # timed
        r = J("""(()=>{ const ex=days()[4].exercises.find(x=>x.id==='hangingLegRaise')||days()[4].exercises[days()[4].exercises.length-1];
            ex.kind='time'; ex.reps='30-60'; const d=days()[4].id, L=S.logs['heavy-rotation'];
            L['5'][d]=L['5'][d]||{}; L['5'][d][ex.id]={x:ex.id,sets:[{w:0,r:60},{w:0,r:60},{w:0,r:60}],t:Date.now()-86400000,d:localDate(Date.now()-86400000)};
            S.day=d; S.idx=days()[4].exercises.indexOf(ex); save(); renderAll();
            const rr=readout(d,ex,6); return {wt:rr.action.wt, reps:rr.action.reps, why:rr.why, call:document.querySelector('.call-v').textContent,
              head:document.querySelector('.sethead').textContent, count:document.querySelector('.count').textContent}; })()""")
        pg.wait_for_timeout(200)
        check(r['reps']==30 and r['call']=='+2.5 × 30s', 'timed lift: a full hold adds weight and drops to the bottom: %s' % r['call'])
        check('Secs' in r['head'] and 'seconds' in r['why'] and ' reps' not in r['why'] and '30-60s' in r['count'], 'timed lift talks in seconds')
        pg.tap('input[data-i="1"][data-f="w"]'); pg.wait_for_timeout(250)
        check('Added' in J("document.getElementById('padLbl').textContent"), 'the keypad says Added on a timed lift')
        J("closePad(true)")
        J("fillRow(1,0,45,true)"); pg.wait_for_timeout(300)
        check('best hold' in J("document.getElementById('gL').textContent"), 'the gauge scores a timed lift as a hold: %s' % J("document.getElementById('gL').textContent"))
        # supersets
        J("""(()=>{ stopTimer(); S.day=days()[0].id; const d=days()[0]; d.exercises[1].ss=true; S.idx=1;
            const L=S.logs['heavy-rotation']; delete (L['6']||{})[S.day]; save(); renderAll(); })()""")
        pg.wait_for_timeout(300)
        check(J("document.querySelectorAll('#lifts .lp.ss').length")==1 and 'SUPERSET 1 OF 2' in J("document.querySelector('.count').textContent"), 'a superset shows on the pills and the lift')
        pg.tap('input[data-i="1"][data-f="w"]'); pg.wait_for_timeout(250)
        for k in '50': pg.tap('#padGrid [data-k="%s"]' % k)
        pg.tap('#padGrid [data-k="next"]'); pg.wait_for_timeout(120)
        pg.tap('#padGrid [data-k="1"]'); pg.tap('#padGrid [data-k="0"]'); pg.tap('#padGrid [data-k="next"]'); pg.wait_for_timeout(700)
        check(J("S.idx")==2 and not J("document.body.classList.contains('timing')"), 'a set on the first lift goes straight to its partner, no rest')
        check(J("PAD.on && PAD.f==='w'"), 'and the keypad stays open on the partner')
        for k in '30': pg.tap('#padGrid [data-k="%s"]' % k)
        pg.tap('#padGrid [data-k="next"]'); pg.wait_for_timeout(120)
        pg.tap('#padGrid [data-k="1"]'); pg.tap('#padGrid [data-k="2"]'); pg.tap('#padGrid [data-k="next"]'); pg.wait_for_timeout(700)
        check(J("S.idx")==1 and J("document.body.classList.contains('timing')"), 'the partner sends you back with the rest clock running')
        # edit: type and superset
        J("stopTimer(); S.tab='program'; S.progTab='edit'; S.editDay=days()[0].id; save(); renderAll();"); pg.wait_for_timeout(300)
        check('Superset with' in J("document.querySelector('.edss').textContent"), 'Edit names the superset partner')
        xid = J("days()[0].exercises[2].id")
        J("(x)=>document.querySelector('button[data-ed=kind][data-id=\"'+x+'\"]').click()", xid); pg.wait_for_timeout(300)
        check(J("document.querySelectorAll('#dlg .opt').length")==4, 'Type offers weight, bodyweight, assisted and timed')
        J("[...document.querySelectorAll('#dlg .opt')][1].click()"); pg.wait_for_timeout(300)
        check(J("(x)=>getDay(days()[0].id).exercises.find(e=>e.id===x).kind", xid)=='bw', 'choosing Bodyweight sets it')
        J("(x)=>document.querySelector('button[data-ed=ss][data-id=\"'+x+'\"]').click()", xid); pg.wait_for_timeout(250)
        check(J("(x)=>!!getDay(days()[0].id).exercises.find(e=>e.id===x).ss", xid), 'Superset links a lift to the next one')
        check(J("[...document.querySelectorAll('.edrow')].pop().querySelector('button[data-ed=ss]').disabled"), 'the last lift cannot superset with nothing')
        # a timed lift from the library
        J("document.querySelector('button[data-ed=add]').click()"); pg.wait_for_timeout(300)
        pg.fill('#lsearch', 'plank'); pg.wait_for_timeout(150)
        J("document.querySelector('#llist .opt').click()"); pg.wait_for_timeout(300)
        x = J("(()=>{ const a=getDay(S.editDay).exercises; return a[a.length-1]; })()")
        check(x['kind']=='time' and x['reps']=='30-60', 'a plank comes in timed, 30-60 seconds')
        check(not errors, 'no JS errors (set types, kinds, supersets): %s' % errors[:3])
        ctx.close()

        # ---------- your own plans, days, chaining, first run ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        check(J("!!S.programs['heavy-rotation'] && !S.programs['booty-buster']"), 'a built-in plan is only copied into your data once you pick it')
        check(J("!!document.getElementById('tipTrain')"), 'the first train screen explains the three moves')
        J("document.getElementById('tipOk').click()"); pg.wait_for_timeout(150)
        J("renderAll()"); pg.wait_for_timeout(200)
        check(J("!document.getElementById('tipTrain') && S.tips.train===1"), 'and stays gone once dismissed')
        # new plan
        J("S.tab='program'; S.progTab='plan'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("document.querySelector('[data-pact=new]').click()"); pg.wait_for_timeout(300)
        pg.fill('#pfName', 'Leg Day Club'); J("document.querySelector('#pfDays [data-n=\"2\"]').click()"); J("document.getElementById('pfGo').click()"); pg.wait_for_timeout(400)
        mine = J("S.pid")
        check(mine.startswith('my-') and J("days().length")==2 and J("S.progTab")=='edit' and J("preset().name")=='Leg Day Club', 'New plan makes your own plan with the days you picked')
        J("S.tab='train'; save(); renderAll();"); pg.wait_for_timeout(300)
        check(J("!!document.querySelector('.empty-p') && document.getElementById('dNext').textContent==='Add lifts'"), 'an empty day says so instead of breaking')
        J("document.getElementById('dNext').click()"); pg.wait_for_timeout(300)
        check(J("S.tab==='program' && S.progTab==='edit'"), 'and sends you to add lifts')
        J("document.querySelector('button[data-ed=add]').click()"); pg.wait_for_timeout(300)
        pg.fill('#lsearch', 'back squat'); pg.wait_for_timeout(150)
        J("document.querySelector('#llist .opt').click()"); pg.wait_for_timeout(300)
        J("S.tab='train'; S.day=days()[0].id; S.idx=0; save(); renderAll();"); pg.wait_for_timeout(300)
        check(J("CUR && CUR.ex.name")=='Barbell Back Squat', 'lifts you add show up ready to log')
        # days
        J("S.tab='program'; S.progTab='edit'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("document.querySelector('button[data-ed=addday]').click()"); pg.wait_for_timeout(300)
        check(J("days().length")==3 and J("S.editDay")==J("days()[2].id"), '+ Day adds a day')
        J("(()=>{ const i=document.querySelector('input[data-ed=dayname]'); i.value='Glutes'; i.dispatchEvent(new Event('input',{bubbles:true})); })()")
        check(J("days()[2].tab")=='Glutes', 'days can be renamed')
        J("document.querySelector('button[data-ed=delday]').click()"); pg.wait_for_timeout(250)
        pg.tap('#dlgYes'); pg.wait_for_timeout(300)
        check(J("days().length")==2, 'Remove day asks, then removes it')
        J("S.progTab='guide'; save(); renderAll();"); pg.wait_for_timeout(250)
        g = J("document.querySelector('.view').textContent")
        check('Day 1' in g and 'Barbell Back Squat' in g and 'Your rules' not in g and 'Set types' in g, 'your plan gets its own guide')
        # copy a built-in plan
        J("switchPlan('heavy-rotation'); S.tab='program'; S.progTab='plan'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("document.querySelector('[data-pact=copy][data-id=\"heavy-rotation\"]').click()"); pg.wait_for_timeout(300)
        check(J("document.getElementById('pfName').value")=='My Heavy Rotation', 'Copy offers a name')
        J("document.getElementById('pfGo').click()"); pg.wait_for_timeout(400)
        cp = J("S.pid")
        check(cp.startswith('my-') and cp!=mine and J("days().length")==J("S.programs['heavy-rotation'].days.length") and J("S.programs[S.pid].from")=='heavy-rotation', 'Copy makes your own version of the plan')
        J("S.programs[S.pid].days[0].exercises[0].sets=5; save();")
        check(J("S.programs['heavy-rotation'].days[0].exercises[0].sets")!=5, 'changing the copy leaves the original alone')
        rd = J("(()=>{ const ex=days()[0].exercises[0]; const r=readout(days()[0].id,ex,1); return {plan:r.last&&r.last.plan}; })()")
        check(rd['plan']=='heavy-rotation', 'the copy starts from your numbers in the original')
        # chaining
        J("switchPlan('heavy-rotation'); S.progTab='plan'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("document.querySelector('[data-pact=after]').click()"); pg.wait_for_timeout(300)
        opts = J("[...document.querySelectorAll('#dlg .opt')].map(x=>x.textContent)")
        check(opts[0]=='Run it again' and any('My Heavy Rotation' in o for o in opts), 'When it ends offers run it again or any other plan')
        J("[...document.querySelectorAll('#dlg .opt')].find(x=>x.textContent.includes('My Heavy Rotation')).click()"); pg.wait_for_timeout(300)
        check(J("S.after['heavy-rotation']")==cp and J("!!document.querySelector('.plan-next')"), 'the next plan is set and marked Up next')
        J("(()=>{ S.tab='train'; S.week=12; S.day=days()[days().length-1].id; S.idx=0; save(); renderAll(); })()"); pg.wait_for_timeout(300)
        J("fillRow(nextOpenRow(-1),100,10,true)"); pg.wait_for_timeout(200)
        J("stopTimer(); showSummary()"); pg.wait_for_timeout(500)
        check('My Heavy Rotation' in J("document.getElementById('sumDone').textContent"), 'finishing week 12 offers the next plan')
        J("document.getElementById('sumDone').click()"); pg.wait_for_timeout(300)
        pg.tap('#dlgYes'); pg.wait_for_timeout(500)
        check(J("S.pid")==cp and J("S.week")==1 and J("cycleNo('heavy-rotation')")==2 and J("!!archOf('heavy-rotation')[1]"), 'it files the plan as a finished cycle and starts the next at week 1')
        # delete
        J("S.tab='program'; S.progTab='plan'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("(x)=>document.querySelector('[data-pact=del][data-id=\"'+x+'\"]').click()", cp); pg.wait_for_timeout(300)
        pg.tap('#dlgYes'); pg.wait_for_timeout(400)
        check(J("(x)=>!S.programs[x] && !S.logs[x] && S.pid!==x && !S.after['heavy-rotation']", cp), 'Delete removes your plan, its log and anything pointing at it')
        check(J("!document.querySelector('[data-pact=del][data-id=\"heavy-rotation\"]')"), 'built-in plans cannot be deleted')
        # first run
        J("showChooser()"); pg.wait_for_timeout(300)
        check(J("!!document.querySelector('#gUnit') && !!document.querySelector('[data-own]')"), 'first run asks lb or kg and offers your own plan')
        J("document.querySelector('#gUnit [data-u=kg]').click()"); pg.wait_for_timeout(100)
        check(J("S.unit")=='kg', 'and the unit sticks')
        J("S.unit='lb'; hideGate(); save();")
        check(not errors, 'no JS errors (plans, chaining, first run): %s' % errors[:3])
        ctx.close()

        # ---------- programs from the pros ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        pros = J("Object.keys(PRESETS).filter(id=>PRESETS[id].by)")
        check(pros == ['cbum-ppl','nippard-ppl','sulek-rotation','ethier-ppl','cela-split','oceane-athlete','arnold-split','gzclp'], 'the eight programs are in: %s' % pros)
        bad = J("""(()=>{ const out=[], MK=new Set(MUSCLES.map(m=>m[0]));
          Object.values(PRESETS).filter(P=>P.by).forEach(P=>{ const ids=new Set(), dids=new Set();
            P.days.forEach(d=>{ if(dids.has(d.id)) out.push(P.id+' day '+d.id); dids.add(d.id);
              d.exercises.forEach(x=>{
                if(ids.has(x.id)) out.push(P.id+' dup '+x.id); ids.add(x.id);
                if(!x.name||!(x.sets>0)||!repRange(x.reps)||!/\\d/.test(x.rest)) out.push(P.id+' '+x.id+' fields');
                if(x.lib!==null&&!LIBX[x.lib]) out.push(P.id+' '+x.id+' lib '+x.lib);
                Object.keys(x.m||{}).forEach(k=>{ if(!MK.has(k)) out.push(P.id+' '+x.id+' muscle '+k); });
                if(x.amrap&&x.amrap!=='last'&&x.amrap!=='all') out.push(P.id+' '+x.id+' amrap');
              }); }); }); return out; })()""")
        check(not bad, 'every program lift has a name, sets, readable reps, rest, real muscles and a real library link or none: %s' % bad[:4])
        check(J("Object.values(PRESETS).filter(P=>P.by).every(P=>/Not (his|her) official program/.test(P.guide) && /href=\"https:/.test(P.guide))"), 'every program guide credits its sources and says it is not the official program')
        check(J("Object.values(PRESETS).filter(P=>P.by).every(P=>!S.programs[P.id] && !S.logs[P.id])"), 'programs stay out of your saved data until you start one')
        # the plan list
        J("S.tab='program'; S.progTab='plan'; save(); renderAll();"); pg.wait_for_timeout(300)
        secs = J("[...document.querySelectorAll('.plan-sec')].map(x=>x.textContent)")
        check(secs == ['Your plans','Originals','From the pros'], 'Plan splits your plans from the rest: %s' % secs)
        card = J("document.querySelector('[data-plan=\"gzclp\"]').closest('.plan').textContent")
        check(J("document.querySelector('[data-plan=\"gzclp\"]').textContent")=='Start this' and 'Based on Cody Lefever' in card, 'a program you have not used says Start this and who it is based on')
        check(J("!PRESETS['booty-buster'].owner && !document.querySelector('[data-plan=\"booty-buster\"]').closest('.plan').querySelector('.plan-own')"), 'Booty Buster carries no name on its card')
        J("S.programs['booty-buster']=Object.assign(clone(PRESETS['booty-buster']),{owner:'Yada'}); renderAll();"); pg.wait_for_timeout(200)
        check('Yada' not in J("document.querySelector('.view').textContent") and J("S.programs['booty-buster'].owner")=='Yada', 'a saved copy that still has the old name keeps its data but never shows the name')
        J("delete S.programs['booty-buster']; renderAll();"); pg.wait_for_timeout(200)
        J("document.querySelector('[data-pact=peek][data-id=\"gzclp\"]').click()"); pg.wait_for_timeout(200)
        pk = J("[...document.querySelector('[data-pact=peek][data-id=\"gzclp\"]').closest('.plan').querySelectorAll('.pd-l')].map(x=>x.textContent)")
        check(len(pk)==12 and pk[0]=='Barbell Back Squat5×3+' and J("S.pid")=='heavy-rotation', 'Preview lists every day and lift without switching: %s' % pk[:2])
        J("document.querySelector('[data-pact=peek][data-id=\"gzclp\"]').click()"); pg.wait_for_timeout(150)
        check(J("!document.querySelector('[data-pact=peek][data-id=\"gzclp\"]').closest('.plan').querySelector('.plan-days')"), 'Hide closes it')
        J("document.querySelector('[data-plan=\"gzclp\"]').click()"); pg.wait_for_timeout(400)
        check(J("S.pid==='gzclp' && !!S.programs.gzclp && S.week===1 && S.day==='a1'"), 'Start this switches to the program at week 1')
        check(J("document.querySelector('.plan.on .plan-name').textContent")=='GZCLP' and J("document.querySelectorAll('.plan-sec')[0].nextElementSibling.classList.contains('on')"), 'and it moves up to your plans')
        # AMRAP sets
        J("S.tab='train'; S.week=1; S.day='a1'; S.idx=0; save(); renderAll();"); pg.wait_for_timeout(400)
        ks = J("workSets(CUR.e).map(s=>s.k||'')")
        check(ks == ['','','','','f'], 'tier 1 arrives as 5 sets with the last one tagged F: %s' % ks)
        check('5×3+' in J("document.querySelector('.count').textContent"), 'the count line reads 5×3+')
        J("S.week=4; S.idx=0; save(); renderAll();"); pg.wait_for_timeout(300)
        check(J("workSets(CUR.e).length===3 && workSets(CUR.e).every(s=>!s.k)"), 'a deload week cuts the sets and tags none to failure')
        check(J("increment(185,exIn('gzclp','squatT1'))")==10 and J("increment(95,exIn('gzclp','ohpT1'))")==5, 'GZCLP jumps: 10 lb on squat even under 225, 5 on the press')
        J("S.unit='kg';")
        check(abs(J("increment(185,exIn('gzclp','squatT1'))/LB")-5)<1e-6, 'and 5 kg in kg')
        J("S.unit='lb'; S.week=1; save();")
        # pyramids
        check(J("JSON.stringify(repRange('10/6/4'))")=='{"low":4,"high":4,"pyr":true}' and J("repRange('10 /leg').low")==10, 'a 10/6/4 pyramid targets the heavy set; per-leg reps still read')
        rd = J("""(()=>{ switchPlan('arnold-split'); const d=days()[0], ex=d.exercises.find(x=>x.id==='deadlift');
            const L=S.logs['arnold-split']; L['1']={}; L['1'][d.id]={deadlift:{sets:[{w:225,r:10},{w:275,r:6},{w:315,r:4}],t:Date.now()-86400000,d:localDate(Date.now()-86400000)}};
            const r=readout(d.id,ex,2); return {head:r.head, why:r.why, wt:r.action&&r.action.wt, reps:r.action&&r.action.reps}; })()""")
        check(rd['head']=='Add weight.' and rd['wt']==325 and rd['reps']==4 and 'pyramid' in rd['why'], 'finishing the pyramid adds weight to the heavy set: %s' % rd)
        # to failure
        rd = J("""(()=>{ switchPlan('sulek-rotation'); const d=days()[0], ex=d.exercises[0];
            const L=S.logs['sulek-rotation']; L['1']={}; L['1'][d.id]={}; L['1'][d.id][ex.id]={sets:[{w:70,r:10},{w:75,r:9},{w:75,r:8}],rpe:10,t:Date.now()-86400000,d:localDate(Date.now()-86400000)};
            return readout(d.id,ex,2).head; })()""")
        check(rd!='Same weight. Make it easier.', 'RPE 10 on a to-failure plan is on target, not too heavy: %s' % rd)
        check(J("(()=>{ const d=days()[0], ex=Object.assign({},d.exercises[0],{rpe:8}); return readout(d.id,ex,2).head; })()")=='Same weight. Make it easier.', 'RPE 10 against a target of 8 still holds the weight')
        ks = J("(()=>{ switchPlan('cbum-ppl'); S.tab='train'; S.week=1; S.day='pushA'; S.idx=days()[0].exercises.findIndex(x=>x.id==='dipA'); save(); renderAll(); return workSets(CUR.e).map(s=>s.k||''); })()")
        check(ks == ['f','f','f'], 'every set of a to-failure lift arrives tagged F: %s' % ks)
        check(J("(()=>{ const id=copyPlan('cbum-ppl','Mine'); return !S.programs[id].by && S.programs[id].custom; })()"), 'a copy of a program is yours, not credited to them')
        # first run groups them the same way
        J("showChooser()"); pg.wait_for_timeout(300)
        g = J("[...document.querySelectorAll('#gate .plan-sec')].map(x=>x.textContent)")
        check(g == ['Originals','From the pros'] and J("document.querySelectorAll('#gate [data-pick]').length")==J("Object.keys(PRESETS).filter(canSee).length"), 'first run lists every plan, grouped: %s' % g)
        J("hideGate()")
        check(J("libMatch('Rack Pull')==='rack-pull' && libMatch('Nordic Curl')==='nordic-curl' && libMatch('Shoulder Press')===null"), 'new library lifts link by name, unclear names still do not')
        check(not errors, 'no JS errors (programs): %s' % errors[:3])
        ctx.close()

        # ---------- the Lifts page ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        J("S.tab='program'; S.progTab='lifts'; save(); renderAll();"); pg.wait_for_timeout(300)
        check(J("document.querySelectorAll('.lib-row').length===LIB.length") and J("!!document.querySelector('[data-seg=\"lifts\"][aria-pressed=\"true\"]')"), 'Program has a Lifts page with every library lift')
        pg.fill('#libQ', 'rack'); pg.wait_for_timeout(150)
        check(J("[...document.querySelectorAll('.lib-n')].map(x=>x.textContent)")==['Rack Pull'], 'search finds a lift by name')
        pg.fill('#libQ', 'nordics'); pg.wait_for_timeout(150)
        check(J("[...document.querySelectorAll('.lib-n')].map(x=>x.textContent)")==['Nordic Ham Curl'], 'and by another name for it')
        pg.fill('#libQ', ''); pg.wait_for_timeout(100)
        J("document.querySelector('#libM [data-m=\"hams\"]').click()"); pg.wait_for_timeout(150)
        check(J("document.querySelectorAll('.lib-row').length===LIB.filter(L=>(L.m.hams||0)>=1).length") and J("document.querySelectorAll('.lib-row').length")>3, 'a muscle chip filters to lifts that work it')
        J("document.querySelector('#libM [data-m=\"mine\"]').click()"); pg.wait_for_timeout(150)
        check(J("document.querySelectorAll('.lib-row').length===myLibIds().size") and J("myLibIds().size")>10, 'In my plans shows only lifts in your plans')
        J("document.querySelector('.lib-row[data-lib=\"bench-bb\"]').click()"); pg.wait_for_timeout(400)
        sheet = J("document.getElementById('shLiftIn').textContent")
        check(J("document.getElementById('shLift').classList.contains('on')") and 'Shoulder blades' in sheet and 'Watch form videos' in sheet and 'In your plans' in sheet and 'Best ever' in sheet,
              'a lift opens its card: how to, form videos, your plans, your best')
        check(J("document.querySelector('.lsh-link').href.startsWith('https://www.youtube.com/results?search_query=')"), 'form videos open a search for that lift')
        check(J("!!document.querySelector('.lib-row[data-lib=\"bench-bb\"] .lib-b')"), 'a lift you have logged shows your best in the list')
        check(not errors, 'no JS errors (lifts page): %s' % errors[:3])
        ctx.close()

        # ---------- password reset ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        J("""window.__reset=[]; window.__resetErr=null; pull=async()=>{};
            sb={auth:{
              resetPasswordForEmail:async(e,o)=>{ window.__reset.push({e:e,o:o}); return {error:window.__resetErr}; },
              updateUser:async(o)=>{ window.__reset.push({pw:o.password}); return {data:{},error:null}; } }};""")
        J("showGate('up')"); pg.wait_for_timeout(150)
        check('no reset email' not in J("document.getElementById('gate').textContent") and not J("!!document.getElementById('gForgot')"), 'making an account no longer says there is no reset, and has no Forgot link')
        J("showGate('in')"); pg.wait_for_timeout(150)
        check(J("!!document.getElementById('gForgot')"), 'sign in has Forgot password')
        J("document.getElementById('gForgot').click()"); pg.wait_for_timeout(200)
        check('Type your email' in J("document.getElementById('gErr').textContent") and not J("window.__reset.length"), 'Forgot password asks for the email first')
        J("document.getElementById('gEmail').value='me@example.com'; document.getElementById('gForgot').click()"); pg.wait_for_timeout(300)
        rs = J("window.__reset")
        check(len(rs)==1 and rs[0]['e']=='me@example.com' and rs[0]['o']['redirectTo'].endswith('/staging/') and 'on its way' in J("document.getElementById('gNote').textContent"),
              'it sends the reset email with a link back to the app: %s' % rs[:1])
        J("window.__resetErr={message:'Email address not authorized'}; document.getElementById('gForgot').click()"); pg.wait_for_timeout(300)
        check('not switched on' in J("document.getElementById('gErr').textContent"), 'if the server cannot send email yet, it says so plainly')
        J("window.__resetErr=null; window.__reset.length=0; showGate('reset')"); pg.wait_for_timeout(150)
        check(J("!!document.getElementById('gNew') && !!document.getElementById('gKeep')"), 'the reset link opens Set a new password')
        J("document.getElementById('gNew').value='abc'; document.getElementById('gSave').click()"); pg.wait_for_timeout(200)
        check('six characters' in J("document.getElementById('gErr').textContent") and not J("window.__reset.length"), 'a short new password is refused')
        J("document.getElementById('gNew').value='newpass1'; document.getElementById('gSave').click()"); pg.wait_for_timeout(400)
        check(J("window.__reset.length===1 && window.__reset[0].pw==='newpass1'") and J("!document.getElementById('gate').classList.contains('on')") and 'Password updated' in J("document.getElementById('toast').textContent"),
              'saving sets the new password and lets you in')
        rh = J("[readAuthHash('#access_token=x&refresh_token=y&type=recovery'), readAuthHash('#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired'), readAuthHash('')]")
        check(rh[0]['recovery'] and not rh[0]['error'] and not rh[1]['recovery'] and rh[1]['expired'] and rh[1]['error'] and not rh[2]['recovery'] and not rh[2]['error'],
              'the app reads a reset link, and an old one: %s' % rh)
        J("showGate('in','That reset link has run out')"); pg.wait_for_timeout(150)
        check('run out' in J("document.getElementById('gErr').textContent"), 'an old link says so on the sign-in screen')
        J("hideGate()")
        check(not errors, 'no JS errors (password reset): %s' % errors[:3])
        ctx.close()

        # ---------- lock-screen alerts, usage stats, crash reports ----------
        SPY = """(()=>{ window.__sent=[]; const of=window.fetch;
            window.fetch=(u,o)=>{ const s=String(u);
              if(/posthog|sentry|rest-alert/.test(s)){ window.__sent.push({u:s,b:(o&&o.body)||'',h:(o&&o.headers)||null}); return Promise.resolve(new Response(window.__fail?'{"error":"down"}':'{"ok":true}',{status:window.__fail?500:200})); }
              return of(u,o); };
            let sub=null;
            const pm={ getSubscription:async()=>sub, subscribe:async(o)=>{ window.__subOpts=o;
              sub={endpoint:'https://push.example/abc', toJSON(){ return {endpoint:'https://push.example/abc',keys:{p256dh:'BPtest',auth:'authtest'}}; }, unsubscribe:async()=>{ sub=null; return true; }};
              return sub; } };
            Object.defineProperty(ServiceWorkerRegistration.prototype,'pushManager',{configurable:true,get(){ return pm; }});
            Notification.requestPermission=async()=>'granted'; })()"""
        RA = "window.__sent.filter(x=>x.u.includes('rest-alert')).map(x=>JSON.parse(x.b))"
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(900)
        J = pg.evaluate
        J(SPY)
        J("track('should_not_send'); flushTrack(); setTimeout(()=>{ throw new Error('quiet boom') },0);"); pg.wait_for_timeout(400)
        check(J("window.__sent.filter(x=>/posthog|sentry/.test(x.u)).length")==0, 'the test link sends no usage stats or crash reports unless asked to')
        # alerts
        J("S.tab='program'; S.progTab='data'; save(); renderAll();"); pg.wait_for_timeout(300)
        check('Lock-screen alerts' in J("document.querySelector('.view').textContent"), 'Data has the lock-screen alerts switch')
        J("document.querySelector('#segAlert [data-a=\"1\"]').click()"); pg.wait_for_timeout(700)
        check(J("Store.get(RA_KEY)==='1' && window.__subOpts.userVisibleOnly===true && window.__subOpts.applicationServerKey.length===65"), 'turning alerts on subscribes this phone with the app key')
        J("stopTimer(); window.__sent.length=0; startTimer(90,'Barbell Bench Press')"); pg.wait_for_timeout(500)
        ra = J(RA)
        ok = len(ra)==1 and ra[0]['action']=='schedule' and abs(ra[0]['at']-J("Date.now()")-90000)<4000 and ra[0]['sub']['endpoint']=='https://push.example/abc' and ra[0]['body']=='Barbell Bench Press' and len(ra[0]['device'])==24
        check(ok, 'starting the rest clock books the alert for when it ends: %s' % (ra[:1],))
        check(J("window.__sent.filter(x=>x.u.includes('rest-alert')).every(x=>!x.h)"), 'the booking is a plain request with no preflight (iPhone Safari)')
        J("window.__sent.length=0; plusTimer()"); pg.wait_for_timeout(400)
        ra2 = J(RA)
        check(len(ra2)==1 and ra2[0]['action']=='schedule' and 25000<ra2[0]['at']-ra[0]['at']<35000, '+30 moves the alert')
        J("window.__sent.length=0; stopTimer()"); pg.wait_for_timeout(400)
        check([x['action'] for x in J(RA)]==['cancel'], 'stopping the clock cancels the alert')
        J("window.__sent.length=0; startTimer(3,'Row')"); pg.wait_for_timeout(1600)
        check([x['action'] for x in J(RA)]==['schedule','cancel'], 'watching the app when the clock ends calls the push off (the chime does it)')
        J("stopTimer(); S.tab='program'; S.progTab='data'; save(); renderAll();"); pg.wait_for_timeout(300)
        check(J("!!document.getElementById('raTest')"), 'with alerts on, Data offers Send a test')
        J("window.__sent.length=0; document.getElementById('raTest').click()"); pg.wait_for_timeout(500)
        rt = J(RA)
        check(len(rt)==1 and rt[0]['action']=='schedule' and 7000<rt[0]['at']-J("Date.now()")<11000 and 'Lock your phone' in J("document.getElementById('toast').textContent"), 'Send a test books one alert about 10 seconds out: %s' % rt[:1])
        J("window.__fail=true; window.__sent.length=0; S.tab='train'; save(); renderAll(); startTimer(90,'Bench')"); pg.wait_for_timeout(600)
        check('Could not book' in J("document.getElementById('toast').textContent"), 'a booking that fails says so')
        J("window.__fail=false; stopTimer(); S.tab='program'; S.progTab='data'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("document.querySelector('#segAlert [data-a=\"0\"]').click()"); pg.wait_for_timeout(500)
        J("window.__sent.length=0; startTimer(90,'Bench')"); pg.wait_for_timeout(400)
        check(J("Store.get(RA_KEY)")=='0' and not J(RA), 'with alerts off, nothing is booked')
        J("stopTimer()")
        check(not [e for e in errors if 'quiet boom' not in e], 'no JS errors (alerts): %s' % errors[:3])
        ctx.close()
        # usage stats and crash reports, opted in on the test link
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url + '?track=1'); pg.wait_for_timeout(900)
        J = pg.evaluate
        J(SPY)
        J("track('test_event',{a:1}); flushTrack();"); pg.wait_for_timeout(300)
        ph = J("window.__sent.filter(x=>x.u.includes('posthog')).map(x=>({u:x.u,b:JSON.parse(x.b)}))")
        ev = ph[0]['b']['batch'][-1] if ph else {}
        check(bool(ph) and ph[0]['u'].endswith('/batch/') and ph[0]['b']['api_key'].startswith('phc_') and ev.get('event')=='test_event'
              and ev['properties']['env']=='staging' and ev['properties']['distinct_id'], 'usage events go to PostHog in batches, tagged staging')
        J("window.__sent.length=0; S.tab='train'; S.day=days()[2].id; S.idx=0; save(); renderAll();"); pg.wait_for_timeout(300)
        J("fillRow(nextOpenRow(-1),135,8,true); stopTimer(); flushTrack();"); pg.wait_for_timeout(300)
        body = J("window.__sent.filter(x=>x.u.includes('posthog')).map(x=>x.b).join(' ')")
        check('"set_logged"' in body and '135' not in body and '@' not in body, 'a logged set is counted without its numbers or any email')
        J("window.__sent.length=0; setTimeout(()=>{ throw new Error('boom test') },0);"); pg.wait_for_timeout(500)
        sn = J("window.__sent.filter(x=>x.u.includes('sentry')).map(x=>({u:x.u,b:x.b}))")
        check(bool(sn) and 'sentry_key=' in sn[0]['u'] and 'boom test' in sn[0]['b'] and '"environment":"staging"' in sn[0]['b'] and '"release":"receipts@' in sn[0]['b'],
              'a crash goes to Sentry with the release and where it happened')
        J("S.tab='program'; S.progTab='data'; save(); renderAll();"); pg.wait_for_timeout(300)
        J("document.querySelector('#segStats [data-s=\"0\"]').click()"); pg.wait_for_timeout(300)
        J("window.__sent.length=0; track('after_off'); flushTrack(); setTimeout(()=>{ throw new Error('boom two') },0);"); pg.wait_for_timeout(500)
        check(J("S.stats")==0 and J("window.__sent.filter(x=>/posthog|sentry/.test(x.u)).length")==0, 'turning usage stats off stops both')
        check(not [e for e in errors if 'boom' not in e], 'no JS errors (stats): %s' % errors[:3])
        ctx.close()

        # ---------- the calm pass: quiet until something happens ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        J("S.tips={train:1}; S.tab='train'; S.week=3; S.day=days()[2].id; S.idx=0; save(); renderAll();"); pg.wait_for_timeout(450)
        check(J("$('gauge').classList.contains('idle') && getComputedStyle($('gauge')).display==='none'"), 'the gauge stays out of the way until a set is logged')
        cl = J("document.querySelector('.view .count').textContent")
        check(cl.startswith('1/') and '×' in cl and 'RPE' in cl and 'SUPERSET' not in cl, 'the count line reads 1/N, sets×reps, RPE, rest: %s' % cl)
        check(J("!!$('noteAdd') && $('inN').hidden"), 'an empty note folds into Add a note')
        J("$('noteAdd').click()"); pg.wait_for_timeout(150)
        check(J("!$('noteAdd') && !$('inN').hidden && document.activeElement===$('inN')"), 'Add a note opens the box with the cursor in it')
        PRINT = """new Promise(res=>{ lastCallKey=''; renderAll(); const el=$('callBtn').querySelector('.call-v'); const end=el.textContent;
            requestAnimationFrame(()=>requestAnimationFrame(()=>{ const mid=el.textContent; setTimeout(()=>res([end,mid,el.textContent]),520); })); })"""
        pr = J(PRINT)
        check(pr[0] != pr[1] and pr[2] == pr[0], 'the call prints in: digits run, then land on the real numbers: %s' % pr)
        J("$('fx').innerHTML=''; fillRow(nextOpenRow(-1),95,10,true); stopTimer();"); pg.wait_for_timeout(60)
        check(J("$('fx').children.length")>0, 'a best yet throws a small burst')
        pg.wait_for_timeout(500)
        check(J("!!document.querySelector('#liftTitle .pbtag')") and J("$('liftTitle').classList.contains('beat')"), 'a best yet lands the gold tag on the name')
        check(J("!$('gauge').classList.contains('idle')") and J("$('dL').textContent").startswith('over '), 'the gauge shows up and says what it beat, not best yet twice: %s' % J("$('dL').textContent"))
        check(J("document.querySelectorAll('.setrow.done').length")==1, 'the logged set is marked done')
        pg.wait_for_timeout(1700)
        check(J("getComputedStyle($('liftTitle'),'::after').opacity")=='0', 'the line under the name sweeps in, then gets out of the way')
        # reduce motion: the same news, no movement
        pg.emulate_media(reduced_motion='reduce')
        J("S.idx=1; save(); renderAll();"); pg.wait_for_timeout(300)
        pr = J(PRINT)
        check(pr[0] == pr[1] == pr[2], 'with Reduce Motion on, the call just appears: %s' % pr)
        J("""$('fx').innerHTML=''; const bb=bestBefore(S.day,CUR.ex.id,S.week)||100;
             fillRow(nextOpenRow(-1),Math.ceil(bb/5)*5+20,10,true); stopTimer();"""); pg.wait_for_timeout(60)
        check(J("$('fx').children.length")==0 and J("!!document.querySelector('#liftTitle .pbtag')"), 'with Reduce Motion on, a best yet still shows the tag, without the burst')
        check(J("getComputedStyle(document.querySelector('.view .count')).animationName")=='none', 'with Reduce Motion on, nothing animates')
        pg.emulate_media(reduced_motion='no-preference')
        check(not errors, 'no JS errors (calm pass): %s' % errors[:3])
        ctx.close()

        # ---------- release rehearsal: the live copy and the test copy side by side ----------
        for f_ in os.listdir(os.path.join(tmp, 'staging')):
            src_, dst_ = os.path.join(tmp, 'staging', f_), os.path.join(tmp, f_)
            (shutil.copytree(src_, dst_, dirs_exist_ok=True) if os.path.isdir(src_) else shutil.copy(src_, dst_))
        live_html = os.path.join(tmp, 'index.html')
        html_ = open(live_html).read().replace('<title>', '<title data-live="1">', 1)
        open(live_html, 'w').write(html_)
        ctx = b.new_context(viewport={'width': 393, 'height': 852}, is_mobile=True, has_touch=True)
        ctx.route('**/*', lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
        pg = ctx.new_page(); errors = []; pg.on('pageerror', lambda e: errors.append(str(e)))
        J = pg.evaluate
        pg.goto(base + '/'); pg.wait_for_timeout(1500); pg.reload(); pg.wait_for_timeout(1200)
        check(J("!!navigator.serviceWorker.controller && STAGE===false && !!document.querySelector('title[data-live]')"), 'release rehearsal: the live copy runs its own worker, not as the test copy')
        pg.goto(url); pg.wait_for_timeout(1500)
        check(J("STAGE===true && !document.querySelector('title[data-live]')"), 'the live worker leaves the test copy alone: /staging/ is the test copy, never the live page from cache')
        pg.reload(); pg.wait_for_timeout(1500)
        ck = J("caches.keys()")
        check(any(k.startswith('receipts-live-') for k in ck) and any(k.startswith('receipts-staging-') for k in ck), 'the live app and the test copy keep separate caches side by side: %s' % ck)
        pg.goto(base + '/'); pg.wait_for_timeout(1000)
        check(J("!!navigator.serviceWorker.controller && !!document.querySelector('title[data-live]')"), 'and the live copy still opens from its own cache')
        check(not errors, 'no JS errors (release rehearsal): %s' % errors[:3])
        ctx.close()

        # ---------- the Story receipt and the share sheet ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        J("S.tips={train:1}; S.tab='train'; S.week=3; S.day=days()[0].id; S.idx=0; save(); renderAll(); showSummary();"); pg.wait_for_timeout(1800)
        check(J("!!$('sumShare') && !$('sumCopy')"), 'the receipt foot is Share and the next day, Copy moved into the share sheet')
        check(J("!!(receiptFiles.story&&receiptFiles.post) && receiptFiles.story.type==='image/png' && /-story\\.png$/.test(receiptFiles.story.name)"), 'both share images are built while the receipt prints')
        dims = J("Promise.all([createImageBitmap(receiptFiles.story),createImageBitmap(receiptFiles.post)]).then(a=>a.map(x=>[x.width,x.height]))")
        check(dims[0] == [1080, 1920], 'the Story is 1080 x 1920, the size Instagram Stories fill: %s' % dims[0])
        check(dims[1][0] == 1080 and dims[1][1] > 1000, 'the plain receipt is 1080 wide: %s' % dims[1])
        px = J("""createImageBitmap(receiptFiles.story).then(bm=>{ const c=document.createElement('canvas'); c.width=1080; c.height=1920; const x=c.getContext('2d'); x.drawImage(bm,0,0);
            const at=(a,b)=>Array.from(x.getImageData(a,b,1,1).data).slice(0,3);
            const band=x.getImageData(200,1430,680,90).data; let lime=0; for(let i=0;i<band.length;i+=4){ if(band[i]>200&&band[i+1]>230&&band[i+2]<80) lime++; }
            return {corner:at(4,4), mid:at(540,800), lime:lime}; })""")
        check(px['corner'] == [11, 11, 11] and min(px['mid']) > 200 and px['lime'] > 2000, 'the Story is paper on ink with the app name in lime under it: %s' % px)
        check('staging' not in J("SHARE_LINK"), 'the link on shared images never points at the test copy: %s' % J("SHARE_LINK"))
        J("window.__shared=[]; navigator.canShare=()=>true; navigator.share=d=>{ window.__shared.push(d.files?d.files[0].name:'text'); return Promise.resolve(); }; void 0")
        J("$('sumShare').click()"); pg.wait_for_timeout(300)
        check(J("$('dlg').classList.contains('on') && document.querySelectorAll('#dlg .shr').length===2 && document.querySelectorAll('#dlg .shr img').length===2"), 'Share opens a sheet with a preview of the Story and of the receipt')
        J("document.querySelector('#dlg .shr[data-k=\"story\"]').click()"); pg.wait_for_timeout(200)
        check(J("window.__shared.length===1 && /-story\\.png$/.test(window.__shared[0]) && !$('dlg').classList.contains('on')"), 'Story goes straight to the share sheet, inside the tap: %s' % J("window.__shared"))
        J("window.__copied=''; navigator.clipboard.writeText=t=>{ window.__copied=t; return Promise.resolve(); }; void 0")
        J("$('sumShare').click()"); pg.wait_for_timeout(250); J("document.querySelector('#dlg .opt[data-k=\"copy\"]').click()"); pg.wait_for_timeout(200)
        check('Logged with Receipts' in J("window.__copied") and J("SHARE_LINK") in J("window.__copied"), 'Copy as text signs off with the app name and link')
        edge = J("""(()=>{ const c=drawReceipt({sets:9,beat:2,tons:4200,rows:[{name:'Hack Squat',ex:days()[2].exercises[0],wt:95,reps:10,n:3,diff:12,pb:false}],lifts:1,total:4},dayObj(),'Great work','Up on 2 lifts.','Dec 9, 2026');
            const d=c.getContext('2d').getImageData(1040,120,40,220).data; let dark=0; for(let i=0;i<d.length;i+=4){ if(d[i]<90&&d[i+1]<90&&d[i+2]<90) dark++; } return dark; })()""")
        check(edge == 0, 'a long headline like Great work stays inside the receipt image (%d dark pixels at the edge)' % edge)
        check(not errors, 'no JS errors (Story receipt): %s' % errors[:3])
        ctx.close()

        # ---------- import from Strong and Hevy ----------
        import datetime as _dt
        def _ago(n, h=18, m=5):
            return _dt.datetime.now().replace(hour=h, minute=m, second=12, microsecond=0) - _dt.timedelta(days=n)
        rows = ['Date,Workout Name,Duration,Exercise Name,Set Order,Weight,Reps,Distance,Seconds,Notes,Workout Notes,RPE']
        for n_, bw_ in [(40, 185), (33, 190), (26, 195), (12, 200)]:
            t_ = _ago(n_).strftime('%Y-%m-%d %H:%M:%S')
            rows += [f'{t_},"Push Day",1h 5m,"Bench Press (Barbell)",W,135,10,0,0,"","",',
                     f'{t_},"Push Day",1h 5m,"Bench Press (Barbell)",1,{bw_},8,0,0,"felt strong, smooth","",8',
                     f'{t_},"Push Day",1h 5m,"Bench Press (Barbell)",2,{bw_},7,0,0,"","",8.5',
                     f'{t_},"Push Day",1h 5m,"Bench Press (Barbell)",D,{bw_-50},12,0,0,"","",',
                     f'{t_},"Push Day",1h 5m,"Hip Thrust (Barbell)",1,225,10,0,0,"","",',
                     f'{t_},"Push Day",1h 5m,"Hip Thrust (Barbell)",2,245,8,0,0,"","",9',
                     f'{t_},"Push Day",1h 5m,"Plank",1,0,0,0,60,"","",',
                     f'{t_},"Push Day",1h 5m,"Running",1,0,0,3.1,1500,"","",',
                     f'{t_},"Push Day",1h 5m,"Zercher Carry Thing",1,95,5,0,0,"","",',
                     f'{t_},"Push Day",1h 5m,"Bench Press (Barbell)",Rest Timer,0,0,0,180,"","",']
        f_strong = os.path.join(tmp, 'strong.csv'); open(f_strong, 'w').write('\n'.join(rows) + '\n')
        rows = ['"Workout #";"Date";"Workout Name";"Duration (sec)";"Exercise Name";"Set Order";"Weight (kg)";"Reps";"RPE";"Distance (meters)";"Seconds";"Notes";"Workout Notes"']
        for i_, n_ in enumerate([20, 13, 6]):
            t_ = _ago(n_).strftime('%Y-%m-%d %H:%M:%S')
            rows += [f'"{i_+1}";"{t_}";"Legs";"3600";"Squat (Barbell)";"W";"60";"8";"";"";"";"";""',
                     f'"{i_+1}";"{t_}";"Legs";"3600";"Squat (Barbell)";"1";"{100+i_*2.5}";"5";"8,5";"";"";"";""',
                     f'"{i_+1}";"{t_}";"Legs";"3600";"Squat (Barbell)";"Rest Timer";"0";"0";"";"";"180";"";""',
                     f'"{i_+1}";"{t_}";"Legs";"3600";"Leg Press";"1";"61.23492";"12";"";"";"";"";""']
        f_strong2 = os.path.join(tmp, 'strong_new.csv'); open(f_strong2, 'w', newline='').write('\r\n'.join(rows) + '\r\n')
        rows = ['"title","start_time","end_time","description","exercise_title","superset_id","exercise_notes","set_index","set_type","weight_lbs","reps","distance_miles","duration_seconds","rpe"']
        for i_, n_ in enumerate([16, 9, 2]):
            d0 = _ago(n_, 7, 30); t_ = '%d %s' % (d0.day, d0.strftime('%b %Y, %H:%M'))
            rows += [f'"Pull","{t_}","{t_}","","Lat Pulldown (Cable)",,"",0,"warmup",70,12,,,',
                     f'"Pull","{t_}","{t_}","","Lat Pulldown (Cable)",,"slow negatives",1,"normal",{140+i_*5},10,,,8',
                     f'"Pull","{t_}","{t_}","","Lat Pulldown (Cable)",,"",2,"failure",{140+i_*5},9,,,10',
                     f'"Pull","{t_}","{t_}","","Pull Up (Assisted)",,"",0,"normal",40,8,,,',
                     f'"Pull","{t_}","{t_}","","Bicep Curl (Dumbbell)",,"",1,"dropset",20,10,,,']
        f_hevy = os.path.join(tmp, 'hevy.csv'); open(f_hevy, 'w').write('\n'.join(rows) + '\n')
        f_fr = os.path.join(tmp, 'hevy_fr.csv'); open(f_fr, 'w').write(rows[0] + '\n"Pull","30 juin 2025, 19:56","","","Lat Pulldown (Cable)",,"",1,"normal",140,10,,,\n')
        f_json = os.path.join(tmp, 'backup.json'); open(f_json, 'w').write('{"logs":{}}')

        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(700)
        J = pg.evaluate
        check(J("impWhen('30 Jun 2025, 19:56').ymd==='2025-06-30' && impWhen('30 Jun 2025, 19:56').min===1196 && impWhen('2024-05-03 18:22:10').ymd==='2024-05-03' && impWhen('Jun 3, 2025, 7:56 PM').min===1196 && impWhen('30 juin 2025')===null"),
              'their dates read: 30 Jun 2025, 19:56 (Hevy), 2024-05-03 18:22:10 (Strong), Jun 3, 2025 7:56 PM')
        check(J("JSON.stringify(csvRead('a;b\\r\\n\"x;1\";\"he said \"\"hi\"\"\\nok\"\\r\\n'))")=='[["a","b"],["x;1","he said \\"hi\\"\\nok"]]', 'the CSV reader handles semicolons, quotes, doubled quotes and line breaks in a field')
        check(J("[impMatch('Bench Press (Dumbbell)'),impMatch('Lat Pulldown - Close Grip (Cable)'),impMatch('Triceps Pushdown (Cable - Straight Bar)'),impMatch('Incline Chest Press (Machine)'),impMatch('Running')].join()")=='bench-db,pulldown-close,pushdown-bar,,',
              'lift names match by equipment and variant, and leave alone what is not ours')
        J("S.tips={train:1}; S.tab='program'; S.progTab='data'; save(); renderAll();"); pg.wait_for_timeout(300)
        check(J("!!$('actImpCsv') && !!$('impIn')"), 'Program > Data has Import from Strong or Hevy')
        pg.set_input_files('#impIn', f_json); pg.wait_for_timeout(500)
        check(J("$('dlg').classList.contains('on') && $('dlgT').textContent==='Not a Strong or Hevy file'"), 'a file that is not an export says so')
        J("$('dlgNo').click()"); pg.wait_for_timeout(250)
        pg.set_input_files('#impIn', f_fr); pg.wait_for_timeout(500)
        check(J("$('dlgT').textContent==='Could not read the dates' && /English/.test($('dlgB').textContent)"), 'an export in another language asks for English, not a broken import')
        J("$('dlgNo').click()"); pg.wait_for_timeout(250)
        pg.set_input_files('#impIn', f_strong); pg.wait_for_timeout(600)
        rv = J("({open:$('shImp').classList.contains('on'), ask:IMPV.askUnit, unit:IMPV.unit, w:IMPV.plan.workouts, names:IMPV.plan.names.map(n=>n.name+'>'+n.lib).join('|'), skip:IMPV.plan.skip})")
        check(rv['open'] and rv['w'] == 4, 'a Strong file opens the review: %s workouts' % rv['w'])
        check(rv['ask'] and rv['unit'] == 'lb' and J("!!$('impUnit')"), 'Strong’s classic file has no unit, so the review asks kg or lb')
        check('Bench Press (Barbell)>bench-bb' in rv['names'] and 'Zercher Carry Thing>' in rv['names'] and 'Running' not in rv['names'], 'the review matches known lifts and lists the rest: %s' % rv['names'])
        check(rv['skip']['warmup'] == 4 and rv['skip']['rest'] == 4 and rv['skip']['cardio'] == 4, 'warm-ups, rest timers and cardio stay out and are counted: %s' % rv['skip'])
        J("document.querySelector('.imp-row .imp-pick').closest('.imp-row').click()"); pg.wait_for_timeout(300)
        check(J("!!document.querySelector('#llist .opt[data-id=\"__skip\"]') && !document.querySelector('#llist .opt[data-id=\"__own\"]')"), 'picking a lift for an unmatched name offers Leave it out, not a new lift')
        J("document.querySelector('#llist .opt[data-id=\"deadlift\"]').click()"); pg.wait_for_timeout(300)
        check(J("IMPV.plan.names.find(n=>n.name==='Zercher Carry Thing').lib")=='deadlift', 'a picked lift takes the unmatched name')
        J("document.querySelector('.imp-row[data-n=\"Zercher Carry Thing\"]').click()"); pg.wait_for_timeout(300)
        J("document.querySelector('#llist .opt[data-id=\"__skip\"]').click()"); pg.wait_for_timeout(300)
        J("$('impGo').click()"); pg.wait_for_timeout(500)
        I = J("S.imp.strong")
        check(I['n'] == 4 and sorted(I['lifts'].keys()) == ['bench-bb', 'hip-thrust', 'plank'] and I['map']['Zercher Carry Thing'] == '-', 'Bring in stores the matched lifts and remembers what was left out')
        check(I['lifts']['bench-bb'][-1][1] == '200x8,x7,150x12d' and I['lifts']['plank'][0][1] == '0x60', 'sets are stored compactly: drop sets flagged, timed sets as seconds: %s' % I['lifts']['bench-bb'][-1])
        check(I['lifts']['bench-bb'][-1][2] == 8.5 and I['lifts']['bench-bb'][-1][3] == 'felt strong, smooth', 'RPE and notes come along')
        check('Brought in 4 workouts from Strong' in J("$('toast').textContent"), 'a toast says what came in')
        h0 = J("libHistory('bench-bb').filter(h=>h.imp==='strong').map(h=>[h.pid,h.e.d,h.e.sets.length,h.e.sets[2].k])")
        check(len(h0) == 4 and h0[0][0] == '@strong' and h0[0][2] == 3 and h0[0][3] == 'd', 'imported sessions are history on the library lift: %s' % h0[:1])
        check(J("document.querySelectorAll('[data-impdel=\"strong\"]').length")==1 and '4 workouts' in J("document.querySelector('[data-impdel=\"strong\"]').closest('.srow').textContent"), 'Data lists the Strong history with a Remove button')
        J("showLift(libEx(LIBX['bench-bb']))"); pg.wait_for_timeout(300)
        check(J("[...document.querySelectorAll('#shLiftIn .lh-p')].some(x=>x.textContent==='Strong')"), 'the lift sheet lists imported sessions as Strong')
        J("closeS()")
        check(J("allSessions().filter(x=>x.imp==='strong').length")==4, 'the calendar shows the imported days')
        # a lift new to a plan starts from its last imported session
        J("switchPlan('booty-buster'); S.tab='train'; S.week=1; S.day=days().find(d=>d.exercises.some(x=>x.lib==='hip-thrust')).id; S.idx=dayObj().exercises.findIndex(x=>x.lib==='hip-thrust'); save(); renderAll();"); pg.wait_for_timeout(400)
        check(J("CUR.rd.head")=='Carried over. Start here.' and 'Strong' in J("CUR.rd.why") and J("CUR.prev.plan")=='@strong', 'a lift new to the plan starts from its last Strong session: %s' % J("CUR.rd.why"))
        check(J("document.querySelector('.read-lbl')?document.querySelector('.read-lbl').textContent:''").startswith('Last time / Strong · '), 'its last time is labelled with the app and the date')
        check(J("bestBefore(S.day,CUR.ex.id,1)")>0, 'imported bests count toward Best yet')
        J("fillRow(nextOpenRow(-1),225,10,true); stopTimer();"); pg.wait_for_timeout(150)
        no_pb = J("isPB(S.day,CUR.ex.id,1)")
        J("fillRow(nextOpenRow(-1),255,10,true); stopTimer();"); pg.wait_for_timeout(150)
        check(not no_pb and J("isPB(S.day,CUR.ex.id,1)"), 'Best yet means beating the imported best too')
        J("switchPlan('heavy-rotation'); S.tab='program'; S.progTab='data'; save(); renderAll();"); pg.wait_for_timeout(300)
        # importing from the same app again replaces it
        pg.set_input_files('#impIn', f_strong2); pg.wait_for_timeout(600)
        check(J("!IMPV.askUnit && IMPV.unit==='kg' && !!IMPV.prev && /replaces/.test($('shImpIn').textContent)"), 'Strong’s newer file says kg itself, and the review says it replaces the last import')
        J("$('impGo').click()"); pg.wait_for_timeout(400)
        I = J("S.imp.strong")
        check(sorted(I['lifts'].keys()) == ['leg-press', 'squat-bb'] and I['lifts']['leg-press'][0][1] == '135x12' and I['lifts']['squat-bb'][0][2] == 8.5, 'kg is converted to lb like every log (61.23 kg is 135 lb), decimal commas read: %s' % I['lifts']['leg-press'][0])
        pg.set_input_files('#impIn', f_hevy); pg.wait_for_timeout(600)
        J("$('impGo').click()"); pg.wait_for_timeout(400)
        H = J("S.imp.hevy")
        check(H and H['n'] == 3 and H['lifts']['pulldown'][-1][1] == '150x10,x9f' and H['lifts']['curl-db'][0][1] == '20x10d' and 'pullup-assisted' in H['lifts'], 'a Hevy file comes in with failure and drop sets: %s' % (H and H['lifts']['pulldown'][-1]))
        check(J("impLive().join()")=='strong,hevy', 'both apps can be imported side by side')
        # sync: the newest record per app wins, removals included
        J("mergeState({t:1, imp:{hevy:{at:S.imp.hevy.at+1000, gone:true}, strong:{at:1, gone:true}}})")
        check(J("S.imp.hevy.gone===true && !S.imp.strong.gone"), 'sync takes a newer removal from another device and ignores an older one')
        J("renderAll();"); pg.wait_for_timeout(200)
        J("document.querySelector('[data-impdel=\"strong\"]').click()"); pg.wait_for_timeout(300)
        check(J("$('dlg').classList.contains('on') && /Remove your Strong history/.test($('dlgT').textContent)"), 'Remove asks first')
        J("$('dlgYes').click()"); pg.wait_for_timeout(300)
        check(J("S.imp.strong.gone===true && !libHistory('squat-bb').some(h=>h.imp) && !document.querySelector('[data-impdel]')"), 'removing an import takes it out of history and off the list')
        check(not errors, 'no JS errors (import): %s' % errors[:3])
        ctx.close()

        # ---------- personal plan stays account-only ----------
        ctx, pg, errors, _ = new_page(b)
        pg.goto(url); pg.wait_for_timeout(600)
        J = pg.evaluate
        J("S.tab='program'; S.progTab='plan'; save(); renderAll();"); pg.wait_for_timeout(300)
        names = J("[...document.querySelectorAll('.plan:not(.plan-new) .plan-name')].map(x=>x.textContent)")
        check(len(names) == J("Object.keys(PRESETS).filter(id=>!PRESETS[id].onlyFor).length") and J("PRESETS['six-day-ppl'].name") not in names, 'signed out: only the shared plans are listed')
        check(not errors, 'no JS errors (plans): %s' % errors[:3])
        ctx.close()
        b.close()
    httpd.shutdown(); shutil.rmtree(tmp, ignore_errors=True)
    print('\n%d failure(s)' % len(FAILS))
    sys.exit(1 if FAILS else 0)

if __name__ == '__main__':
    main()
