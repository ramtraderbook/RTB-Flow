import json

import pytest

from backend_nautilus.analysis.loader import RobustnessInputError, load_run


@pytest.mark.parametrize("fidelity", ["uncertified", "native"])
def test_loader_refuses_historical_provider_even_if_artifact_claims_validated(tmp_path, fidelity):
    provenance = {"provider": "cryptohftdata", "root": "archive", "fidelity": fidelity}
    metrics = {"capital": 500, "execution_mode": "nautilus_trade_fill",
               "validation_status": "VALIDATED", "depth_provider": provenance}
    for name, content in {"trades": [], "equity": [], "metrics": metrics}.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(content), encoding="utf-8")

    original = (tmp_path / "metrics.json").read_bytes()
    with pytest.raises(RobustnessInputError, match="CryptoHFTData.*fidelity not certified"):
        load_run(str(tmp_path), require_fidelity=True)
    retained = load_run(str(tmp_path), require_fidelity=False).metrics
    assert retained["depth_provider"] == provenance
    assert retained["validation_status"] == "WARNING"
    assert (tmp_path / "metrics.json").read_bytes() == original


@pytest.mark.parametrize(("provenance", "error"), [
    ({"depth_profile": "live-like", "depth_levels": 2000, "result_class": "EXPERIMENTAL",
      "is_promotable": False}, "live-like.*approximation"),
    ({"depth_profile": "live-like"}, "live-like.*approximation"),
    ({"depth_provider": {"provider": "live", "root": "data", "fidelity": "native"}},
     "explicit depth provider"),
    ({"depth_provider": {"provider": "other", "root": "data", "fidelity": "native"}},
     "explicit depth provider"),
])
def test_loader_refuses_nondefault_depth_even_if_artifact_claims_validated(tmp_path, provenance, error):
    metrics = {"capital": 500, "execution_mode": "nautilus_trade_fill",
               "validation_status": "VALIDATED", **provenance}
    for name, content in {"trades": [], "equity": [], "metrics": metrics}.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(content), encoding="utf-8")
    original = (tmp_path / "metrics.json").read_bytes()
    with pytest.raises(RobustnessInputError, match=error):
        load_run(str(tmp_path))
    assert load_run(str(tmp_path), require_fidelity=False).metrics == {
        **metrics, "validation_status": "WARNING",
    }
    assert (tmp_path / "metrics.json").read_bytes() == original


@pytest.mark.parametrize("explicit", [False, True])
def test_loader_preserves_validated_default_depth(tmp_path, explicit):
    metrics = {"capital": 500, "execution_mode": "nautilus_trade_fill",
               "validation_status": "VALIDATED"}
    if explicit:
        metrics.update(depth_profile="full", depth_levels=None)
    for name, content in {"trades": [], "equity": [], "metrics": metrics}.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(content), encoding="utf-8")
    assert load_run(str(tmp_path), require_fidelity=True).metrics == metrics
