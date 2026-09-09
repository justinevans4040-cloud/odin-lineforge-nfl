from pathlib import Path


def test_windows_operator_script_is_single_run_live_week_launcher():
    script=Path(__file__).parents[1]/'Install-Run-ODIN-NFL.ps1'
    assert script.exists()
    text=script.read_text(encoding='utf-8')
    assert '.[data]' in text
    assert 'live-week' in text
    assert '--season-type' in text
    assert '--simulations' in text
    assert 'ODDS_API_KEY' in text
    assert '--odds-json' in text
    assert '--schedule-json' in text
    assert '2026-PRE-week-1-schedule.json' not in text
    assert "ValidateSet('REG','POST')" in text
