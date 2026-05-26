"""Playwright visual smoke test for Nautilus frontend pages.

Validates that the React app renders the Nautilus pages correctly:
- /nautilus       → backtest page (strategy dropdown, dates, RUN button, output area)
- /nautilus/live  → live dashboard pro (status, position, equity, indicators, trades, signals)
- /               → home/landing (smoke only)

Requires: live FastAPI on :8000, frontend dev server on :5173, optional live engine.
Run with: .venv-nautilus/Scripts/python.exe backend_nautilus/tests/_playwright_visual_smoke.py
"""
from __future__ import annotations
import json
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE_URL = "http://localhost:5173"
SCREENS_DIR = Path("/tmp/playwright_screens")
SCREENS_DIR.mkdir(exist_ok=True)

results: list[dict] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    results.append({"name": name, "pass": condition, "detail": detail})
    icon = "OK" if condition else "FAIL"
    print(f"  [{icon}] {name}: {detail}")


def test_page(page, route: str, *, expected_selectors: list[str], screenshot_name: str) -> None:
    print(f"\n=== Testing {route} ===")
    try:
        page.goto(f"{BASE_URL}{route}", timeout=15000, wait_until="domcontentloaded")
        page.wait_for_timeout(2500)  # let React render
    except PWTimeout as exc:
        check(f"{route} loads", False, f"timeout: {exc}")
        return
    check(f"{route} loads", True, f"URL={page.url}")

    # Console errors
    console_errors = [m for m in page.context._console_messages if m.type == "error"] if hasattr(page.context, "_console_messages") else []

    # Save screenshot
    shot_path = SCREENS_DIR / f"{screenshot_name}.png"
    page.screenshot(path=str(shot_path), full_page=True)
    check(f"{route} screenshot", shot_path.exists(), f"saved to {shot_path}")

    # Check selectors (each is a CSS selector or text)
    for sel in expected_selectors:
        try:
            count = page.locator(sel).count()
            check(f"  selector '{sel}'", count > 0, f"found {count} match(es)")
        except Exception as exc:
            check(f"  selector '{sel}'", False, f"err: {exc}")


def main() -> int:
    print("Playwright visual smoke test — Nautilus frontend")
    print(f"Screens dir: {SCREENS_DIR}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1920, "height": 1080})
        # Capture console messages
        console_messages: list = []
        context._console_messages = console_messages

        page = context.new_page()
        page.on("console", lambda msg: console_messages.append(msg))
        page.on("pageerror", lambda err: console_messages.append({"type": "pageerror", "text": str(err)}))

        # ─── Test home / landing ───────────────────────────────────────────
        test_page(
            page, "/",
            expected_selectors=[
                "body",  # smoke: page renders
                "nav, header, [class*='Header']",  # some nav
            ],
            screenshot_name="01_home",
        )

        # ─── Test /nautilus (backtest) ─────────────────────────────────────
        test_page(
            page, "/nautilus",
            expected_selectors=[
                "select, [role='combobox'], input",  # any form input
                "button",  # RUN button or similar
                "text=NAUTILUS",
            ],
            screenshot_name="02_nautilus_backtest",
        )

        # ─── Test /nautilus/live (live dashboard pro) ──────────────────────
        test_page(
            page, "/nautilus/live",
            expected_selectors=[
                "text=/LIVE|OFFLINE/i",            # status badge
                "text=/POSITION/",                  # position card header
                "text=/EQUITY/",                    # equity card header
                "text=/INDICATORS/",                # indicators grid header
                "text=/TRADES \\(/",                # trades tab "TRADES (N)"
                "text=/SIGNALS \\(/",               # signals tab "SIGNALS (N)"
                "text=/VWAP|VPOC|VAH|VAL/",        # at least one indicator key
                "text=/Drawdown|Win Rate|Profit Factor/",  # rolling metrics (DOM text, CSS uppercase)
            ],
            screenshot_name="03_nautilus_live",
        )

        # ─── Console errors summary (filter known harmless library warnings) ─
        page_errs = [m for m in console_messages if (hasattr(m, "type") and m.type == "error") or (isinstance(m, dict) and m.get("type") == "pageerror")]
        # Known harmless transients from React/recharts during initial mount/rerender:
        KNOWN_HARMLESS = [
            "width(-1)",                   # recharts mount before container measured
            "style property during rerender",  # React 18 + chart libs (recharts/legend) inline style imperative
        ]
        def is_known(msg):
            txt = msg.text if hasattr(msg, "text") else str(msg)
            return any(k in txt for k in KNOWN_HARMLESS)
        critical_errs = [m for m in page_errs if not is_known(m)]
        check("no critical pageerrors", len(critical_errs) == 0, f"{len(critical_errs)} critical (after filtering known-harmless library warnings)")
        if page_errs:
            for e in page_errs[:5]:
                txt = e.text if hasattr(e, "text") else e.get("text", "?")
                print(f"     console: {txt[:120]}")

        browser.close()

    # ─── Final summary ─────────────────────────────────────────────────────
    print("\n========== SUMMARY ==========")
    passed = sum(1 for r in results if r["pass"])
    total = len(results)
    print(f"Passed: {passed}/{total}")
    for r in results:
        if not r["pass"]:
            print(f"  FAIL: {r['name']} — {r['detail']}")

    # JSON output
    out = {"passed": passed, "total": total, "results": results}
    out_path = SCREENS_DIR / "summary.json"
    out_path.write_text(json.dumps(out, indent=2))
    print(f"Summary JSON: {out_path}")

    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
