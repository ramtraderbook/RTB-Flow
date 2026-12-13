'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {createRequire} = require('node:module');
const {pathToFileURL} = require('node:url');
const assert = require('node:assert/strict');
const ROOT = path.resolve(__dirname, '../..');
const FRONTEND = path.join(ROOT, 'frontend');
const QA = path.join(ROOT, 'results/b12-engineering-ui/r4');
const BUNDLE = path.join(QA, 'bundle.json');
const DEPS = path.join(QA, 'vite-cache', 'deps');
let phase = 'validation';
function safeDiagnostic(currentPhase, error) {
  const phases = new Set(['validation','imports','server','browser','routing','navigation','assertions','screenshot','cleanup']);
  const names = new Set(['Error','TypeError','AssertionError','TimeoutError','SyntaxError']);
  const codes = new Set(['ERR_ASSERTION','ENOENT','EADDRINUSE','MODULE_NOT_FOUND','ERR_MODULE_NOT_FOUND']);
  const stack = typeof error?.stack === 'string' ? error.stack : '';
  const match = stack.match(/(?:^|[\\/])_playwright_campaign_r4\.cjs:(\d+):\d+\)?(?:\n|$)/m);
  return {phase: phases.has(currentPhase) ? currentPhase : 'unknown', name: names.has(error?.name) ? error.name : 'Error', code: codes.has(error?.code) ? error.code : 'unknown', line: match ? Number(match[1]) : null};
}
const CAMPAIGN = 'b12-engfix-r4', CANDIDATE = 'b12-engfix-long-r4';
const GATES = ['optimization','static_validation','smoke','semantic_verification','cribado','replay','wfo','true_wfo','sensitivity','monte_carlo','scenarios','latency'];
const ENDPOINTS = ['report','run-report','transitions'];
const PAGE = `/campaigns/${CAMPAIGN}/candidates/${CANDIDATE}/report`;
const PREFIX = `/api/campaigns/${CAMPAIGN}/candidates/${CANDIDATE}/`;
function validateOrigin(value) {
  assert.ok(value === 'http://127.0.0.1:15249' || value === 'http://127.0.0.1:15249/', 'invalid origin');
  return 'http://127.0.0.1:15249';
}
function validateBundle(b) {
  assert.equal(b.proof_class, 'trusted-r4-snapshot-unavailable-funding');
  assert.equal(b.campaign_id, CAMPAIGN); assert.equal(b.candidate_id, CANDIDATE);
  assert.deepEqual(Object.keys(b.responses).sort(), [...ENDPOINTS].sort());
  const parsed = {};
  for (const name of ENDPOINTS) {
    const entry = b.responses[name]; assert.equal(entry.status, 200); assert.equal(typeof entry.body, 'string');
    parsed[name] = JSON.parse(entry.body);
  }
  const report = parsed.report, run = parsed['run-report'], transitions = parsed.transitions;
  for (const item of [report,run]) { assert.equal(item.campaign_id,CAMPAIGN); assert.equal(item.candidate_id,CANDIDATE); }
  assert.equal(report.current_state,'LATENCY_PASSED');
  assert.ok(Array.isArray(report.stages));
  const stages = new Map(report.stages.map(s => [s.gate_id,s]));
  assert.equal(stages.size, report.stages.length);
  for (const gate of GATES) { const s=stages.get(gate); assert.ok(s && s.present === true && s.verdict === 'PASS'); }
  assert.equal(stages.get('scenarios').details.accept_caution_opt_in,true);
  for (const gate of ['oos','approved_for_paper','paper','testnet','approved_for_real']) {
    const stage=stages.get(gate); assert.ok(!stage || (!stage.present && stage.verdict == null));
  }
  assert.ok(stages.get('optimization').details.winner.point_id);
  assert.equal(run.minted_yaml_sha256,'f9956cdc5f96fea78f608f13bce5e7fc9f5469cbebc24aa5116b8519ddd9e350');
  assert.ok(Array.isArray(transitions) && transitions.some(t=>t.from_state==='SCENARIOS_PASSED' && t.to_state==='LATENCY_PASSED'));
  return {report,run,transitions,stages,responses:b.responses};
}
function validateStress(s) {
  assert.equal(s.scenarios.gate_verdict,'PASS'); assert.equal(s.scenarios.receipt_verdict,'CAUTION'); assert.equal(s.scenarios.accept_caution_opt_in,true);
  for (const [name,rounded] of [['fee_shock',8524],['slippage_5x',7970]]) {
    const rows=s.scenarios.rows.filter(row=>row.name===name); assert.equal(rows.length,1); assert.equal(Math.round(rows[0].retention_ratio*10000),rounded);
  }
  assert.equal(s.latency.gate_verdict,'PASS'); assert.equal(s.latency.exit_model,'bar_close_heuristic'); assert.equal(s.latency.judged_tier_ms,80);
  assert.deepEqual(s.latency.cells.map(c=>c.latency_ms),[0,30,80]); assert.ok(s.latency.cells.every(c=>c.total_trades===133));
  return s;
}
function allowedAsset(url) {
  let decoded; try { decoded=decodeURIComponent(url.pathname); } catch { return false; }
  if (decoded.includes('%') || decoded.includes('\\') || decoded.split('/').includes('..')) return false;
  if ([PAGE,'/@react-refresh','/vite.svg','/favicon.ico'].includes(decoded)) return true;
  if (['/src/','/@vite/','/@id/','/node_modules/','/assets/'].some(p=>decoded.startsWith(p))) return true;
  if (decoded.startsWith('/@fs/')) {
    try {
      const target=fs.realpathSync(decoded.slice(5));
      if (!fs.statSync(target).isFile()) return false;
      const inside = base => target.startsWith(fs.realpathSync(base)+path.sep);
      if (inside(path.join(FRONTEND,'node_modules'))) return true;
      return target.endsWith('.js') && inside(DEPS);
    } catch { return false; }
  }
  return false;
}
async function exercise(browser, origin, data) {
  const {expect}=require('playwright/test');
  const served=new Set(), blocked=new Set(), unexpected=[], errors=[];
  const context=await browser.newContext({serviceWorkers:'block',viewport:{width:1600,height:1000}});
  let page;
  try {
    phase='routing';
    await context.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url()), local=u.origin===origin;
      const endpoint=u.pathname.startsWith(PREFIX) ? u.pathname.slice(PREFIX.length) : '';
      if (req.method()==='GET' && local && !u.search && ENDPOINTS.includes(endpoint)) {
        served.add(endpoint); const e=data.responses[endpoint]; await route.fulfill({status:e.status,contentType:'application/json',body:e.body});
      } else if (req.method()==='GET' && local && !u.search && endpoint==='stress-details') {
        served.add(endpoint); await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data.stress)});
      } else if (req.method()==='GET' && local && !u.search && endpoint==='performance') {
        blocked.add('performance'); await route.abort();
      } else if (req.method()==='GET' && local && allowedAsset(u)) {
        try { const response=await route.fetch({maxRedirects:0}); if(response.status()>=300 && response.status()<400) { unexpected.push('asset redirect'); await route.abort(); } else await route.fulfill({response}); }
        catch { unexpected.push('asset fetch'); await route.abort(); }
      } else { if (['fonts.googleapis.com','fonts.gstatic.com'].includes(u.hostname)) blocked.add('external fonts'); else unexpected.push('http'); await route.abort(); }
    });
    await context.routeWebSocket('**/*',ws=>{blocked.add('websocket'); ws.close();});
    page=await context.newPage(); page.on('pageerror',()=>errors.push('page error'));
    phase='navigation';
    await page.goto(origin+PAGE,{waitUntil:'domcontentloaded',timeout:15000});
    phase='assertions';
    await expect(page.getByRole('heading',{name:`Informe de ${CANDIDATE}`,exact:true})).toBeVisible();
    await expect(page.locator('.report-hero')).toContainText(`Campaña: ${CAMPAIGN} · Solo lectura`);
    await expect(page.locator('#report-summary strong')).toHaveText('LATENCY_PASSED');
    await expect(page.locator('.report-verdict').first()).toHaveText('No disponible');
    await expect(page.locator('#report-balance')).toHaveCount(0);
    const history=page.locator('#report-history');
    for (const title of ['Reporte de estado y etapas','Reporte de run (IS)','Trazabilidad: transiciones']) await history.getByText(title,{exact:true}).click();
    const observations={};
    for (const gate of GATES) {
      const stage=page.getByTestId(`stage-${gate}`); await expect(stage.getByText('PASS',{exact:true}).first()).toBeVisible();
      const badge=data.stages.get(gate).integrity_checked ? '✓ RE-VERIFICADO' : '⚠ SIN RE-VERIFICAR';
      await expect(stage.getByTestId(`integrity-badge-${gate}`)).toHaveText(badge);
      observations[gate]=await stage.innerText();
    }
    await expect(page.getByTestId('stage-optimization')).toContainText(`Ganador: ${data.stages.get('optimization').details.winner.point_id}`);
    const run=history.locator('details').filter({has:page.getByText('Reporte de run (IS)',{exact:true})});
    await expect(run.getByText(data.run.minted_yaml_sha256,{exact:true})).toBeVisible();
    await expect(page.getByTestId('unsatisfiable-risk-skips')).toHaveText(data.run.unsatisfiable_risk_skips);
    const rows=history.locator('details').filter({has:page.getByText('Trazabilidad: transiciones',{exact:true})}).locator('tbody tr');
    await expect(rows).toHaveCount(data.transitions.length);
    for (let i=0;i<data.transitions.length;i++) for(const [col,key] of [[0,'id'],[1,'from_state'],[2,'to_state'],[6,'gate_result_id']]) await expect(rows.nth(i).locator('td').nth(col)).toHaveText(data.transitions[i][key]==null?'—':String(data.transitions[i][key]));
    const scenarios=page.locator('#report-scenarios'), latency=page.locator('#report-latency');
    await expect(scenarios).toContainText('CAUTION'); await expect(latency).toContainText('bar_close_heuristic');
    phase='screenshot'; await scenarios.scrollIntoViewIfNeeded();
    const a=await scenarios.boundingBox(), b=await latency.boundingBox(), scroll=await page.evaluate(()=>({x:window.scrollX,y:window.scrollY}));
    assert.ok(a && b); await page.screenshot({path:path.join(QA,'campaign-r4-stress.png'),clip:{x:Math.min(a.x,b.x)+scroll.x,y:a.y+scroll.y,width:Math.max(a.x+a.width,b.x+b.width)-Math.min(a.x,b.x),height:b.y+b.height-a.y}});
    phase='assertions';
    await expect(scenarios).toContainText('Veredicto del gate: PASS'); await expect(scenarios).toContainText('Veredicto del recibo: CAUTION');
    await expect(scenarios).toContainText('Aceptación explícita de CAUTION: Sí');
    for (const [name,value] of [['fee_shock','85,24%'],['slippage_5x','79,70%']]) await expect(scenarios.locator('tbody tr').filter({hasText:name})).toContainText(value);
    await expect(latency).toContainText('Modelo de salida: bar_close_heuristic'); await expect(latency).toContainText('Nivel evaluado: 80 ms');
    for (const [i,tier] of [0,30,80].entries()) { const cells=latency.locator('tbody tr').nth(i).locator('td'); await expect(cells.nth(0)).toHaveText(String(tier)); await expect(cells.nth(2)).toHaveText('133'); }
    assert.deepEqual([...served].sort(),[...ENDPOINTS,'stress-details'].sort()); assert.ok(blocked.has('performance')); assert.deepEqual(unexpected,[]); assert.deepEqual(errors,[]);
    console.log(JSON.stringify({visible_gates:observations,blocked:[...blocked]}));
  } finally {
    try { if(page) await page.screenshot({path:path.join(QA,'campaign-r4.png'),fullPage:true}); } finally { await context.close(); }
  }
}
async function main(args) {
  assert.equal(args.length,4); assert.equal(args[0],'--bundle'); assert.equal(args[2],'--base-url');
  const origin=validateOrigin(args[3]); assert.equal(path.resolve(args[1]),BUNDLE);
  const data=validateBundle(JSON.parse(fs.readFileSync(BUNDLE,'utf8')));
  data.stress=validateStress(JSON.parse(fs.readFileSync(path.join(QA,'stress-details.json'),'utf8')));
  assert.ok(process.env.CHROMIUM_PATH,'CHROMIUM_PATH required');
  phase='imports';
  const frontendRequire=createRequire(path.join(FRONTEND,'package.json'));
  const load=async name=>import(pathToFileURL(frontendRequire.resolve(name)).href);
  const [{createServer},react,tailwind] = await Promise.all([load('vite'),load('@vitejs/plugin-react'),load('@tailwindcss/vite')]);
  const envDir=path.join(QA,'empty-env'); fs.mkdirSync(envDir,{recursive:true});
  assert.deepEqual(fs.readdirSync(envDir),[]);
  fs.mkdirSync(DEPS,{recursive:true});
  const fsAllow=[fs.realpathSync(FRONTEND),fs.realpathSync(path.join(FRONTEND,'node_modules')),fs.realpathSync(DEPS)];
  let server,browser;
  try {
    phase='server';
    server=await createServer({configFile:false,envFile:false,envDir,cacheDir:path.join(QA,'vite-cache'),root:FRONTEND,publicDir:false,server:{host:'127.0.0.1',port:15249,strictPort:true,hmr:false,proxy:{},fs:{allow:fsAllow}},define:{'import.meta.env.VITE_APP_PROFILE':JSON.stringify('lab')},plugins:[react.default(),tailwind.default()]});
    await server.listen();
    phase='browser';
    const {chromium}=require('playwright');
    browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH,args:['--disable-background-networking','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost']});
    await exercise(browser,origin,data);
    console.log('r4 offline dossier QA: PASS; unavailable-funding presentation');
  } finally { try { if(browser) await browser.close(); } finally { if(server) await server.close(); } }
}
module.exports={GATES,validateOrigin,validateBundle,validateStress,allowedAsset,safeDiagnostic};
if(require.main===module) main(process.argv.slice(2)).catch(error=>{console.error('r4 offline dossier QA: FAIL',JSON.stringify(safeDiagnostic(phase,error)));process.exitCode=1;});
