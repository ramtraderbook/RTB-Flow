from __future__ import annotations

import hashlib
import json

import pytest
import pytest_asyncio

from backend.api import generator_routes
from backend.generator.models import LLMRunConfig
from backend.generator.screening_priority import canonical_yaml_sha256
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest_asyncio.fixture
async def storage(tmp_path):
    db = Database(str(tmp_path / "export.db"))
    await db.connect()
    value = GeneratorStorage(db)
    await value.initialize()
    yield value
    await db.close()


@pytest.mark.asyncio
async def test_validated_export_binds_candidate_yaml_attempt_and_receipt(storage):
    run_id = "export-run"
    await storage.save_llm_run(
        LLMRunConfig(
            run_id=run_id,
            source="web",
            strategy_brief="BTC flow",
            indicator_filters={"modules": ["general"]},
            date_from="2026-01-01",
            date_to="2026-01-02",
            status="completed",
        )
    )
    yaml_content = "name: alpha\nparams:\n  threshold: 2\n"
    raw_yaml_sha256 = hashlib.sha256(yaml_content.encode()).hexdigest()
    canonical_yaml_hash = canonical_yaml_sha256(yaml_content)
    conn = storage._db._conn
    assert conn is not None
    cursor = await conn.execute(
        """INSERT INTO generator_strategies
           (run_id,strategy_name,direction,yaml_content,passes_filters,created_at)
           VALUES(?,?,?,?,1,'2026-01-01T00:00:00Z')""",
        (run_id, "alpha", "LONG", yaml_content),
    )
    strategy_id = cursor.lastrowid
    binding = {
        "yaml_sha256": canonical_yaml_hash,
        "window": {"from": "2026-01-01", "to": "2026-01-02"},
    }
    receipt_body = {
        "schema_version": "1.0",
        "accepted": True,
        "result_class": "VALIDATED",
        "artifact_hashes": {"strategy.yaml": raw_yaml_sha256},
    }
    receipt_sha256 = hashlib.sha256(
        json.dumps(
            receipt_body,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    receipt = receipt_body | {"receipt_sha256": receipt_sha256}
    await conn.execute(
        """INSERT INTO fresh_validation_attempts
           (attempt_id,run_id,rank,attempt_no,strategy_id,status,expected_binding_json,
            artifact_dir,receipt_json,receipt_sha256,created_at,completed_at)
           VALUES('attempt-1',?,1,1,?,'VALIDATED',?,'results/run',?,?,'now','now')""",
        (
            run_id,
            strategy_id,
            json.dumps(binding),
            json.dumps(receipt),
            receipt_sha256,
        ),
    )
    await conn.execute(
        """INSERT INTO validated_candidates
           (candidate_id,run_id,strategy_id,attempt_id,status,receipt_sha256,created_at)
           VALUES('candidate-1',?,?,'attempt-1','VALIDATED',?,'now')""",
        (run_id, strategy_id, receipt_sha256),
    )
    await conn.commit()

    generator_routes.set_generator_components(None, storage, None)
    try:
        exported = await generator_routes.get_validated_candidate_export(run_id)
    finally:
        generator_routes.set_generator_components(None, None, None)

    assert exported["candidate_id"] == "candidate-1"
    assert exported["attempt_id"] == "attempt-1"
    assert exported["canonical_yaml_sha256"] == canonical_yaml_hash
    assert exported["raw_yaml_sha256"] == raw_yaml_sha256
    assert exported["expected_binding"] == binding
    assert exported["fresh_receipt"] == receipt
    assert exported["downstream_calls"] == 0
