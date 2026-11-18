"""E2E honesty checks for a one-game remaining NFL slate."""
import importlib.util
from pathlib import Path

script = Path(__file__).resolve().parents[1] / "scripts" / "audit-live-e2e.py"
spec = importlib.util.spec_from_file_location("odin_live_e2e_checks", script)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_single_remaining_game_does_not_require_impossible_two_leg_parlay():
    assert module.valid_live_parlay_section(1, []) is True
    assert module.valid_live_parlay_section(1, [{"odin_probability":0.3,"odin_odds":230}]) is False
    assert module.valid_live_parlay_section(3, []) is False
    assert module.valid_live_parlay_section(3, [{"odin_probability":0.3,"odin_odds":230}]) is True


def test_unsupported_ollama_anomaly_advisories_do_not_override_verified_odds():
    good={"ok":True,"critical_count":0,"warn_count":1,
          "flags":[{"level":"warn","source":"ollama","code":"unreliable_llm_warning"}]}
    assert module.valid_deterministic_odds(good)
    bad={**good,"flags":[{"level":"warn","source":"deterministic","code":"invalid_prices"}]}
    assert not module.valid_deterministic_odds(bad)
    assert not module.valid_deterministic_odds({**good,"critical_count":1})
    assert not module.valid_deterministic_odds({**good,"warn_count":2})
