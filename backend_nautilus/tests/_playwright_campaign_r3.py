"""Offline browser QA of the r3 public-GET bundle; parent starts Vite and browser."""
from __future__ import annotations

import argparse
import json
import traceback
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

CAMPAIGN = 'b12-engfix-r3'
CANDIDATE = 'b12-engfix-long-r3'
ENDPOINTS = {'report', 'run-report', 'transitions'}


def exercise(browser, base, responses):
    path = f'/campaigns/{CAMPAIGN}/candidates/{CANDIDATE}/report'
    prefix = f'/api/campaigns/{CAMPAIGN}/candidates/{CANDIDATE}/'
    payload = {name: json.loads(entry['body']) for name, entry in responses.items()}
    report, run, transitions = payload['report'], payload['run-report'], payload['transitions']
    assert all((item['campaign_id'], item['candidate_id']) == (CAMPAIGN, CANDIDATE) for item in (report, run))
    assert report['current_state'] == 'CANDIDATE_REJECTED'
    stages = {stage['gate_id']: stage for stage in report['stages']}
    gates = ('optimization', 'static_validation', 'smoke', 'semantic_verification', 'cribado', 'replay', 'wfo')
    assert all(stages[g]['present'] and stages[g]['verdict'] == 'PASS' for g in gates)
    winner = stages['optimization']['details']['winner']['point_id']
    assert winner and run['minted_yaml_sha256'].startswith('15e17997')
    assert any(t['from_state'] == 'WFO_PASSED' and t['to_state'] == 'CANDIDATE_REJECTED' for t in transitions)
    true_wfo = stages['true_wfo']
    details = true_wfo['details']
    assert true_wfo['present'] and true_wfo['verdict'] == 'FAIL' and details['verdict'] == 'FAIL'
    assert details['folds'] and not details['folds'][0].get('selected_point_id')

    origin = (base.scheme, base.netloc)
    node_modules = (Path(__file__).resolve().parents[2] / 'frontend' / 'node_modules').resolve(strict=True)
    served, blocked, unexpected, errors = set(), set(), set(), []
    context = browser.new_context(service_workers='block', viewport={'width': 1600, 'height': 1000})

    def http(route):
        request = route.request
        url = urlsplit(request.url)
        local = (url.scheme, url.netloc) == origin
        decoded = unquote(url.path)
        plain = '%' not in decoded and '\\' not in decoded and '..' not in decoded.split('/')
        endpoint = url.path.removeprefix(prefix) if url.path.startswith(prefix) else ''
        vite_fs_asset = False
        if request.method == 'GET' and local and plain and decoded.startswith('/@fs/'):
            try:
                asset = Path(decoded[len('/@fs/'):])
                if asset.is_absolute() and asset.is_relative_to(node_modules):
                    resolved = asset.resolve(strict=True)
                    vite_fs_asset = resolved.is_relative_to(node_modules) and resolved.is_file()
            except (OSError, RuntimeError, ValueError):
                pass
        if request.method == 'GET' and local and not url.query and endpoint in responses:
            entry = responses[endpoint]
            served.add(endpoint)
            route.fulfill(status=entry['status'], content_type='application/json', body=entry['body'].encode('utf-8'))
        elif request.method == 'GET' and local and not url.query and endpoint == 'performance':
            blocked.add('performance')
            route.abort()
        elif request.method == 'GET' and local and plain and (
            url.path in {path, '/@react-refresh', '/vite.svg', '/favicon.ico'}
            or url.path.startswith(('/src/', '/@vite/', '/@id/', '/node_modules/', '/assets/'))
            or vite_fs_asset
        ):
            asset = route.fetch(max_redirects=0)
            if 300 <= asset.status < 400:
                unexpected.add('asset redirect')
                route.abort()
            else:
                route.fulfill(response=asset)
        else:
            if request.method == 'GET' and url.hostname in {'fonts.googleapis.com', 'fonts.gstatic.com'}:
                blocked.add('external fonts')
            else:
                unexpected.add('unexpected HTTP traffic')
            route.abort()

    def websocket(route):
        url = urlsplit(route.url)
        scheme = 'wss' if base.scheme == 'https' else 'ws'
        if url.scheme == scheme and url.netloc == base.netloc and url.path == '/' and parse_qs(url.query).keys() == {'token'}:
            route.connect_to_server()
        else:
            known_api = url.path == '/api/ws' and url.hostname in ('localhost', '127.0.0.1', '::1') and url.port == 8000
            known_lab = url.path == '/ws/lab/generator' and url.netloc == base.netloc
            if url.scheme == scheme and not url.query and (known_api or known_lab):
                blocked.add(f'application WebSocket {url.path}')
            else:
                unexpected.add('unexpected WebSocket')
            route.close()

    context.route('**/*', http)
    context.route_web_socket('**/*', websocket)
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append('page error'))
    try:
        page.goto(f'{base.scheme}://{base.netloc}{path}', wait_until='domcontentloaded', timeout=15000)
        expect(page.get_by_role('heading', name=f'Informe de {CANDIDATE}', exact=True)).to_be_visible()
        expect(page.locator('.report-hero')).to_contain_text(f'Campaña: {CAMPAIGN} · Solo lectura')
        expect(page.locator('#report-summary strong')).to_have_text('CANDIDATE_REJECTED')
        expect(page.locator('.report-verdict').first).to_have_text('No disponible')
        expect(page.locator('#report-balance')).to_have_count(0)
        panel = page.locator('#report-true-wfo')
        expect(panel).to_contain_text('Veredicto global: FAIL')
        rows_wfo = panel.locator('tbody tr')
        expect(rows_wfo).to_have_count(len(details['folds']))
        for index, fold in enumerate(details['folds']):
            expect(rows_wfo.nth(index).locator('td').nth(2)).to_have_text(fold.get('selected_point_id') or 'No disponible')
        def shown_number(value):
            return f'{value:,}'.replace(',', '.') if isinstance(value, int) and not isinstance(value, bool) else 'No disponible'
        expect(panel).to_contain_text(f"Selecciones de folds: {shown_number(details.get('selection_trials'))}")
        expect(panel).to_contain_text(f"Validaciones (base de datos): {shown_number((run.get('search_cost') or {}).get('validation_runs'))}")
        expect(panel).to_contain_text(f"Trials DSR: {shown_number((details.get('dsr') or {}).get('n_trials'))}")
        history = page.locator('#report-history')
        for title in ('Reporte de estado y etapas', 'Reporte de run (IS)', 'Trazabilidad: transiciones'):
            history.get_by_text(title, exact=True).click()
        for gate in (*gates, 'true_wfo'):
            stage = page.get_by_test_id(f'stage-{gate}')
            expect(stage.get_by_text(stages[gate]['verdict'], exact=True).first).to_be_visible()
            badge = '✓ RE-VERIFICADO' if stages[gate]['integrity_checked'] else '⚠ SIN RE-VERIFICAR'
            expect(stage.get_by_test_id(f'integrity-badge-{gate}')).to_have_text(badge)
        expect(page.get_by_test_id('stage-optimization')).to_contain_text(f'Ganador: {winner}')
        run_section = history.locator('details').filter(has=page.get_by_text('Reporte de run (IS)', exact=True))
        expect(run_section.get_by_text(run['minted_yaml_sha256'], exact=True)).to_be_visible()
        expect(page.get_by_test_id('unsatisfiable-risk-skips')).to_have_text(run['unsatisfiable_risk_skips'])
        rows = history.locator('details').filter(has=page.get_by_text('Trazabilidad: transiciones', exact=True)).locator('tbody tr')
        expect(rows).to_have_count(len(transitions))
        for index, transition in enumerate(transitions):
            cells = rows.nth(index).locator('td')
            for col, key in ((0, 'id'), (1, 'from_state'), (2, 'to_state'), (6, 'gate_result_id')):
                value = transition[key]
                expect(cells.nth(col)).to_have_text('—' if value is None else str(value))
        assert served == ENDPOINTS and 'performance' in blocked
        assert 'application WebSocket /ws/lab/generator' in blocked
        assert not unexpected and not errors
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True, help='Parent-managed loopback Vite origin')
    parser.add_argument('--bundle', required=True, type=Path, help='Public GET snapshot JSON')
    args = parser.parse_args()
    base = urlsplit(args.base_url)
    if (base.hostname not in ('localhost', '127.0.0.1', '::1') or base.scheme not in ('http', 'https')
            or base.username is not None or base.path not in ('', '/') or base.query or base.fragment):
        parser.error('--base-url must be a loopback HTTP(S) origin')
    try:
        bundle = json.loads(args.bundle.read_text(encoding='utf-8'))
        if (bundle['campaign_id'], bundle['candidate_id']) != (CAMPAIGN, CANDIDATE):
            raise ValueError('identity')
        responses = bundle['responses']
        if set(responses) != ENDPOINTS or any(responses[key]['status'] != 200 for key in ENDPOINTS):
            raise ValueError('responses')
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=[
                '--disable-background-networking', '--no-proxy-server',
                '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost',
            ])
            try:
                exercise(browser, base, responses)
            finally:
                browser.close()
    except Exception as error:
        # Report only our source location and exception type, never payloads or browser errors.
        frames = [frame for frame in traceback.extract_tb(error.__traceback__)
                  if Path(frame.filename).resolve() == Path(__file__).resolve()]
        location = f'{frames[-1].name}:{frames[-1].lineno}' if frames else 'unknown'
        print(f'r3 offline dossier QA: FAIL ({type(error).__name__} at {location})')
        return 1
    print('r3 offline dossier QA: PASS; performance request blocked offline')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
