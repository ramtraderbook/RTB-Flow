"""Visual dossier checks against a Vite server, with all API traffic intercepted."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

FIXTURES = Path(__file__).parent / 'fixtures' / 'campaign_dossier'


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--out-dir', required=True, type=Path)
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    results = []

    def check(name: str, ok: bool, detail: str = '') -> None:
        results.append({'name': name, 'pass': ok, 'detail': detail})
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")

    try:
        fixtures = {name: json.loads((FIXTURES / f'{name}.json').read_text(encoding='utf-8')) for name in ('sealed', 'legacy')}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={'width': 1920, 'height': 1080})
            unexpected = []
            def intercept(route):
                url = urlsplit(route.request.url)
                if '/api/' not in url.path:
                    route.continue_()
                    return
                parts = url.path.strip('/').split('/')
                if len(parts) == 6 and parts[:2] == ['api', 'campaigns'] and parts[2:4] == ['demo', 'candidates'] and parts[4] in fixtures and parts[5] in fixtures[parts[4]]:
                    route.fulfill(status=200, content_type='application/json', body=json.dumps(fixtures[parts[4]][parts[5]]))
                else:
                    unexpected.append(route.request.url)
                    route.abort()
            page.route('**/*', intercept)
            def intercept_websocket(ws):
                url = urlsplit(ws.url)
                base = urlsplit(args.base_url)
                if url.netloc == base.netloc and url.path == '/':
                    ws.connect_to_server()
                elif url.path == '/api/ws':
                    print('BLOCKED app WebSocket /api/ws')
                    ws.close()
                else:
                    unexpected.append(ws.url)
                    ws.close()
            page.route_web_socket('**/*', intercept_websocket)
            cases = {
                'sealed': [('#report-true-wfo', 'Train selection verdict'), ('#report-true-wfo', '10 / 20,00 / 20,00'), ('#report-true-wfo', '11 / 30,00 / 30,00'), ('#report-true-wfo', '100,00 / 1,00 / -0,80'), ('#report-true-wfo', '1.234,50'), ('#report-wfo-policy', 'btc-wfo-tf-v1'), ('#report-monte-carlo', 'applied'), ('#report-monte-carlo', 'not_applied (no verified exposure)'), ('#report-monte-carlo', 'funding cash flow does not match'), ('[data-testid="stage-wfo"]', 'native'), ('[data-testid="stage-wfo"]', 'legacy'), ('[data-testid="stage-latency"]', 'PASS'), ('[data-testid="stage-latency"]', 'age_days'), ('#report-observability', 'lease_expired'), ('#report-sensitivity', 'sl'), ('#report-scenarios', 'Escenarios'), ('#report-wfo', 'fold1'), ('#report-trades', 'LONG'), ('#report-oos', 'OOS'), ('#report-balance', 'Balance'), ('#report-metrics', 'Rentabilidad'), ('#report-breakdowns', 'Desglose'), ('#report-operation', 'Cómo opera')],
                'legacy': [('#report-wfo-policy', 'legacy unsealed'), ('#report-observability', 'database predates campaign events'), ('#report-true-wfo', 'No true WFO evidence')],
            }
            for name, checks in cases.items():
                try:
                    page.goto(f'{args.base_url.rstrip("/")}/campaigns/demo/candidates/{name}/report', wait_until='networkidle', timeout=15000)
                    if name == 'sealed':
                        page.locator('#report-history > details > summary').first.click()
                    for selector, text in checks:
                        locator = page.locator(selector)
                        check(f'{name}: {selector} {text}', locator.count() > 0 and text.lower() in locator.inner_text().lower())
                    page.screenshot(path=str(args.out_dir / f'{name}.png'), full_page=True)
                    check(f'{name}: screenshot', True)
                except Exception as exc:
                    check(f'{name}: page', False, str(exc))
            check('no unexpected network requests', not unexpected, ', '.join(unexpected))
            browser.close()
    except Exception as exc:
        check('harness setup', False, str(exc))
    summary = {'passed': sum(item['pass'] for item in results), 'total': len(results), 'results': results}
    (args.out_dir / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    return 0 if results and all(item['pass'] for item in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
