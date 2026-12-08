"""Capture final registry types from the full Python actor plan on committed fixtures.

Run from the repository root with the Nautilus interpreter and -B. The cache and
fixture copies are confined to the oracle's temporary directory. Missing feeds,
short warmup and event-dependent writes mean absence is not proof of no producer.
"""
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
from backend_nautilus.tests.rust_engine_oracle import run_tape
from backend_nautilus.tests.rust_engine_oracle.recorder import Recorder


def main():
    if os.environ.get("RTB_NATIVE_ENGINE"):
        raise SystemExit("RTB_NATIVE_ENGINE must be unset for the Python oracle")
    registries = []
    original_install = Recorder.install_registry
    original_generate = run_tape.generate_tape

    def install(recorder):
        original_install(recorder)
        from backend_nautilus.registry.adapter import RegistryAdapter
        original_init = RegistryAdapter.__init__
        def init(registry, *args, **kwargs):
            original_init(registry, *args, **kwargs)
            registries.append(registry)
        recorder.patch(RegistryAdapter, "__init__", init)

    def fixture(root, case):
        shutil.copytree(ROOT / "backend_nautilus/tests/fixtures/data", root, dirs_exist_ok=True)
        return ["2026-03-10"]

    try:
        Recorder.install_registry = install
        run_tape.generate_tape = fixture
        run_tape.run("gaps")
    finally:
        Recorder.install_registry = original_install
        run_tape.generate_tape = original_generate
    if len(registries) != 1 or not registries[0]._store:
        raise RuntimeError(f"expected one populated registry, got {len(registries)}")
    keys = {key: type(value).__name__ for key, value in sorted(registries[0]._store.items())}
    target = Path(__file__).with_name("nautilus_keys.json")
    target.write_text(json.dumps(keys, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(keys)} keys to {target}")


if __name__ == "__main__":
    main()
