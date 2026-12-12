"""Offline synthetic dossier QA (Playwright Python; parent-managed Lab Vite)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import gettempdir
from urllib.parse import parse_qs, quote, unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

PROOF = 'synthetic_engineering_fixture'
ENDPOINTS = {'report', 'run-report', 'performance', 'transitions'}


def verify_dossier(page, payloads, campaign, candidate, performance_status):
    report, run = payloads['report'], payloads['run-report']
    stages = {stage['gate_id']: stage for stage in report['stages']}
    expect(page.get_by_role('heading', name=f'Informe de {candidate}', exact=True)).to_be_visible()
    expect(page.locator('.report-hero')).to_contain_text(f'Campaña: {campaign} · Solo lectura')
    expect(page.locator('#report-summary strong')).to_have_text(report['current_state'])
    history = page.locator('#report-history > details')
    for title in ('Reporte de estado y etapas', 'Reporte de run (IS)', 'Trazabilidad: transiciones'):
        history.get_by_text(title, exact=True).click()
    for gate in ('wfo', 'true_wfo', 'monte_carlo'):
        stage = page.get_by_test_id(f'stage-{gate}')
        expect(stage.get_by_text(stages[gate]['verdict'], exact=True).first).to_be_visible()
        expect(stage.get_by_test_id(f'integrity-badge-{gate}')).to_have_text('✓ RE-VERIFICADO')

    policy = run['wfo_policy']
    policy_panel = page.locator('#report-wfo-policy')
    for label, value in (('Versión', policy['version']), ('Timeframe', policy['timeframe']),
                         ('Folds', str(policy['n_folds'])), ('Sello SHA256', policy['seal_sha256'][:12])):
        expect(policy_panel.locator('div').filter(has=page.get_by_text(label, exact=True)).locator('dd')).to_have_text(value)
    assert run['oos_status'] == 'reserved'
    expect(history.get_by_text('OOS: RESERVADA (no revelada)', exact=True)).to_be_visible()

    true_wfo = stages['true_wfo']['details']
    true_panel = page.locator('#report-true-wfo')
    expect(true_panel).to_contain_text(f"Veredicto global: {true_wfo['verdict']}")
    folds = true_panel.locator('tbody tr')
    expect(folds).to_have_count(len(true_wfo['folds']))
    for index, fold in enumerate(true_wfo['folds']):
        expected = [' – '.join(fold['train_window']), ' – '.join(fold['forward_window']),
                    fold['selected_point_id'], fold['train_selection_verdict']]
        format_number = '([n,d]) => n.toLocaleString("es-AR", {minimumFractionDigits:d, maximumFractionDigits:d})'
        for model in ('train', 'forward'):
            metrics = (('trades', 0), ('pnl_haircut', 2), ('objective', 2)) if model == 'train' else (
                ('pnl', 2), ('pnl_pct', 2), ('decay', 2))
            for name in ('native', 'legacy'):
                expected.append(' / '.join(page.evaluate(format_number, [fold[model][name][key], digits])
                                           for key, digits in metrics))
        expect(folds.nth(index).locator('td')).to_have_text(expected)

    mc = run['monte_carlo']
    mc_panel = page.locator('#report-monte-carlo')
    expect(mc_panel).to_contain_text(f"Método: {mc['method']} · Simulaciones: {mc['n_sims']}")
    for name in ('native', 'legacy'):
        model = mc['models'][name]
        lane = mc_panel.locator(f'section[aria-label="{name}"]')
        expect(lane).to_contain_text(f"Veredicto: {model['verdict']}")
        expect(lane).to_contain_text(f"Funding stress: {model['funding_stress']}")

    rows = history.filter(has=page.get_by_text('Trazabilidad: transiciones', exact=True)).locator('tbody tr')
    expect(rows).to_have_count(len(payloads['transitions']))
    for index, transition in enumerate(payloads['transitions']):
        cells = rows.nth(index).locator('td')
        for col, key in ((0, 'id'), (1, 'from_state'), (2, 'to_state'), (6, 'gate_result_id')):
            expect(cells.nth(col)).to_have_text(str(transition[key]))

    if performance_status == 409:
        banner = page.get_by_role('alert').filter(has_text='Reporte rehusado')
        expect(banner).to_contain_text(payloads['performance']['detail'])
        expect(page.locator('#report-balance')).to_have_count(0)
        expect(page.locator('.report-verdict').first).to_have_text('No disponible')
    else:
        performance = payloads['performance']
        expect(page.locator('#report-wfo')).to_contain_text(performance['wfo']['verdict'])
        expect(page.locator('#report-wfo tbody tr')).to_have_count(len(performance['wfo']['folds']))
        expect(page.locator('.report-hero')).to_contain_text(performance['replay']['window']['from'])
        pnl = performance['replay']['metrics']['total_pnl']
        formatted = page.evaluate('(n) => n.toLocaleString("es-AR", {minimumFractionDigits:2, maximumFractionDigits:2})', pnl)
        metric = page.locator('#report-metrics tr').filter(has=page.get_by_text('PnL neto (USD)', exact=True))
        expect(metric.locator('td')).to_have_text(formatted)
        expect(metric.locator('td')).to_be_visible()


def exercise(browser, base, bundle, directory):
    campaign, candidate = [bundle[key] for key in ('campaign_id', 'candidate_id')]
    path = f'/campaigns/{quote(campaign, safe="")}/candidates/{quote(candidate, safe="")}/report'
    prefix = f'/api{path.removesuffix("/report")}/'
    responses = bundle['responses']
    payloads = {key: json.loads(entry['body']) for key, entry in responses.items()}
    assert all((payloads[k]['campaign_id'], payloads[k]['candidate_id']) == (campaign, candidate)
               for k in ('report', 'run-report', 'performance') if responses[k]['status'] == 200)
    assert responses['report']['status'] == responses['run-report']['status'] == responses['transitions']['status'] == 200
    performance_status = responses['performance']['status']
    assert performance_status in (200, 409)
    origin = (base.scheme, base.netloc)
    node_modules = (Path(__file__).resolve().parents[2] / 'frontend' / 'node_modules').resolve(strict=True)
    served, blocked, unexpected, errors = set(), set(), set(), []
    context = browser.new_context(service_workers='block', viewport={'width': 1600, 'height': 1000})

    def http(route):
        request = route.request
        url = urlsplit(request.url)
        local = (url.scheme, url.netloc) == origin
        decoded = unquote(url.path)
        plain_path = '%' not in decoded and '\\' not in decoded and '..' not in decoded.split('/')
        endpoint = url.path.removeprefix(prefix) if url.path.startswith(prefix) else ''
        vite_fs_asset = False
        if request.method == 'GET' and local and plain_path and decoded.startswith('/@fs/'):
            try:
                asset_path = Path(decoded[len('/@fs/'):])
                if asset_path.is_absolute() and asset_path.is_relative_to(node_modules):
                    resolved = asset_path.resolve(strict=True)
                    vite_fs_asset = resolved.is_relative_to(node_modules) and resolved.is_file()
            except (OSError, RuntimeError, ValueError):
                pass
        if request.method == 'GET' and local and not url.query and endpoint in responses:
            entry = responses[endpoint]
            served.add(endpoint)
            route.fulfill(status=entry['status'], content_type='application/json', body=entry['body'].encode('utf-8'))
        elif request.method == 'GET' and local and plain_path and (
            url.path in {path, '/@react-refresh', '/vite.svg', '/favicon.ico'}
            or url.path.startswith(('/src/', '/@vite/', '/@id/', '/node_modules/', '/assets/'))
            or vite_fs_asset
        ):
            asset = route.fetch(max_redirects=0)
            if 300 <= asset.status < 400:
                unexpected.add(f'redirect: {url.path}')
                route.abort()
            else:
                route.fulfill(response=asset)
        else:
            if request.method == 'GET' and url.hostname in {'fonts.googleapis.com', 'fonts.gstatic.com'}:
                blocked.add('external fonts')
            else:
                unexpected.add(f'{request.method} {url.netloc}{url.path}')
            route.abort()

    def websocket(route):
        url = urlsplit(route.url)
        if url.scheme == ('wss' if base.scheme == 'https' else 'ws') and url.netloc == base.netloc and url.path == '/' and parse_qs(url.query).keys() == {'token'}:
            route.connect_to_server()
        else:
            known_api = url.path == '/api/ws' and url.hostname in ('localhost', '127.0.0.1', '::1') and url.port == 8000
            known_lab = url.path == '/ws/lab/generator' and url.netloc == base.netloc
            if url.scheme == ('wss' if base.scheme == 'https' else 'ws') and not url.query and (known_api or known_lab):
                blocked.add(f'application WebSocket {url.path}')
            else:
                unexpected.add(f'WebSocket {url.netloc}{url.path}')
            route.close()

    context.route('**/*', http)
    context.route_web_socket('**/*', websocket)
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    result = {'proof_class': PROOF, 'performance_http_status': performance_status}
    try:
        page.goto(f'{base.scheme}://{base.netloc}{path}', wait_until='domcontentloaded', timeout=15000)
        verify_dossier(page, payloads, campaign, candidate, performance_status)
        assert served == ENDPOINTS, f'Missing requests: {sorted(ENDPOINTS - served)}'
        assert 'application WebSocket /ws/lab/generator' in blocked, 'Lab WebSocket was not denied'
        assert not unexpected and not errors, 'Unexpected traffic or a page error'
        page.evaluate('''label => {
          const note = document.createElement('div'); note.textContent = label;
          note.style.cssText = 'background:#fde68a;color:#161616;padding:10px;font:700 15px monospace';
          document.body.prepend(note);
        }''', 'SYNTHETIC ENGINEERING FIXTURE — offline QA only; not Binance evidence or approval')
        page.screenshot(path=str(directory / f'{PROOF}.png'), full_page=True)
        assert not unexpected and not errors, 'Unexpected traffic or a page error during screenshot'
        result['pass'] = True
    except Exception as error:
        result.update({'pass': False, 'error': str(error)})
    finally:
        context.close()
    return dict(result, served=sorted(served), blocked=sorted(blocked), unexpected=sorted(unexpected), page_errors=errors)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True, help='Parent-managed loopback Vite with VITE_APP_PROFILE=lab')
    parser.add_argument('--bundle', required=True, type=Path)
    args = parser.parse_args()
    base, path = urlsplit(args.base_url), args.bundle.resolve()
    loopback = base.hostname in ('localhost', '127.0.0.1', '::1')
    if not loopback or base.scheme not in ('http', 'https') or base.username is not None or base.path not in ('', '/') or base.query or base.fragment:
        parser.error('--base-url must be a loopback HTTP(S) origin')
    scratch = Path(__file__).resolve().parents[2] / 'results' / 'b12-engineering-ui'
    if path.name != f'{PROOF}.json' or not any(path.is_relative_to(root) for root in (Path(gettempdir()).resolve(), scratch)):
        parser.error('--bundle must be the synthetic export in temp or results/b12-engineering-ui')
    bundle = json.loads(path.read_text(encoding='utf-8'))
    if bundle.get('proof_class') != PROOF or bundle['responses'].keys() != ENDPOINTS:
        parser.error('not a complete synthetic engineering bundle')
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=[
            '--disable-background-networking', '--no-proxy-server',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost',
        ])
        try:
            summary = exercise(browser, base, bundle, path.parent)
        finally:
            browser.close()
    (path.parent / f'{PROOF}_qa.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    print(f"{PROOF}: {'PASS' if summary['pass'] else 'FAIL'}; performance HTTP {summary['performance_http_status']}")
    return 0 if summary['pass'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
