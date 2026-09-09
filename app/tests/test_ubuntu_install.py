from pathlib import Path


def test_ubuntu_installer_is_user_local_and_systemd_based():
    text=Path('Install-ODIN-Ubuntu.sh').read_text(encoding='utf-8')
    assert 'python3 -m venv' in text
    assert '.config/systemd/user' in text
    assert 'odin-nfl-cycle.timer' in text
    assert 'odin-nfl-worker.service' in text
    assert 'Scripts\\python.exe' not in text
    assert 'winget' not in text.lower()


def test_cycle_script_supports_workers_and_rejects_non_regular_mode():
    text=Path('scripts/odin-cycle.sh').read_text(encoding='utf-8')
    assert 'ODIN_WORKERS' in text
    assert 'REGULAR_SEASON_ONLY' in text
    assert '2026-PRE-week-1-schedule.json' not in text
    assert 'live-week' in text


def test_ubuntu_installer_adds_learning_timer_and_tailscale_worker_binding():
    text=Path('Install-ODIN-Ubuntu.sh').read_text(encoding='utf-8')
    assert 'odin-nfl-learning.timer' in text
    assert 'tailscale ip -4' in text
    assert 'ODIN_WORKER_HOST' in text
    learning=Path('scripts/odin-learning.sh').read_text(encoding='utf-8')
    assert 'settle-week' in learning
    assert 'learn-adaptive' in learning


def test_termux_worker_prefers_tailscale_binding_instead_of_all_interfaces():
    text=Path('scripts/start-termux-worker.sh').read_text(encoding='utf-8')
    assert 'tailscale ip -4' in text
    assert 'ODIN_WORKER_HOST' in text
    assert '--host "$HOST"' in text
    assert '--host 0.0.0.0' not in text


def test_ubuntu_services_use_actual_install_paths_and_generate_worker_secret():
    text=Path('Install-ODIN-Ubuntu.sh').read_text(encoding='utf-8')
    assert 'ExecStart=$APP/scripts/odin-cycle.sh' in text
    assert 'ExecStart=$APP/scripts/odin-learning.sh' in text
    assert 'WorkingDirectory=$APP' in text
    assert 'secrets.token_hex' in text
    assert 'loginctl enable-linger' in text


def test_cycle_and_learning_resolve_paths_after_parsing_environment():
    cycle=Path('scripts/odin-cycle.sh').read_text(encoding='utf-8')
    learning=Path('scripts/odin-learning.sh').read_text(encoding='utf-8')
    for text in (cycle,learning):
        load_pos=text.index('load_odin_env "$ENV_FILE"')
        app_pos=text.index('APP_DIR="${ODIN_APP_DIR')
        assert load_pos < app_pos
        assert 'source "$ENV_FILE"' not in text


def test_cycle_script_can_auto_select_regular_season_week():
    text=Path('scripts/odin-cycle.sh').read_text(encoding='utf-8')
    assert 'ODIN_WEEK:-auto' in text
    assert 'live-auto' in text
    assert 'if [[ "$WEEK" == "auto" ]]' in text


def test_history_bootstrap_replays_past_seasons_trains_structural_candidate_without_auto_promotion():
    text=Path('scripts/odin-bootstrap-history.sh').read_text(encoding='utf-8') if Path('scripts/odin-bootstrap-history.sh').exists() else ''
    assert 'backfill-history' in text
    assert '2022 2023 2024 2025' in text
    assert 'train-structural' in text
    assert 'models' in text
    assert ' promote ' not in f' {text} '


def test_history_bootstrap_is_hardened_against_hangs_and_keeps_logs():
    text=Path('scripts/odin-bootstrap-history.sh').read_text(encoding='utf-8')
    assert 'flock -n 9' in text
    assert 'history-bootstrap-' in text
    assert 'ODIN_HISTORY_SEASON_TIMEOUT' in text
    assert 'timeout --kill-after=60s' in text
    assert 'for season in "${SEASONS[@]}"' in text
    assert '--progress' in text
    assert 'tee -a "$LOG_FILE"' in text
    assert 'promote' not in text


def test_backfill_cli_exposes_progress_flag_for_long_runs():
    text=Path('src/odin_nfl/cli.py').read_text(encoding='utf-8')
    assert "--progress" in text
    assert "[BACKFILL]" in text
    backfill=Path('src/odin_nfl/backfill.py').read_text(encoding='utf-8')
    assert 'progress: Callable[[str], None] | None = None' in backfill
    assert 'loading play-by-play seasons' in backfill
    assert 'prepared {len(games)} completed regular-season games' in backfill
