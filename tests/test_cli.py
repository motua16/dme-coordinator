"""What a reviewer sees on screen: a short, plain summary by default; detail behind flags."""

import sys

from dme_coordinator.cli import main as coordinator_main
from dme_coordinator.evals import main as eval_main


def run_cli(main, monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["prog", *args])
    main()
    return capsys.readouterr().out


def test_default_output_is_a_short_plain_summary(monkeypatch, capsys, tmp_path):
    out = run_cli(coordinator_main, monkeypatch, capsys, "--out", str(tmp_path / "case.json"))
    assert "RESULT  Done" in out
    assert "Order rejected" in out and "Supplier chosen" in out
    assert "promise_missed" not in out  # raw event names stay behind --details
    assert "--details" in out  # the screen says where the detail is
    assert len(out.splitlines()) < 30


def test_timeline_flag_shows_every_event(monkeypatch, capsys, tmp_path):
    out = run_cli(coordinator_main, monkeypatch, capsys, "--timeline", "--out", str(tmp_path / "case.json"))
    assert "promise_missed" in out and "RESULT  Done" in out


def test_scripted_run_offers_only_flags_that_work_without_llm(monkeypatch, capsys, tmp_path):
    out = run_cli(coordinator_main, monkeypatch, capsys, "--out", str(tmp_path / "case.json"))
    more = next(line for line in out.splitlines() if line.startswith("More"))
    assert "--details" in more  # one flag for more detail, nothing else to learn
    assert "--timeline" not in more and "--transcripts" not in more and "--extraction" not in more
    assert "--llm --replay" in out  # points to where call text and the AI check live


def test_llm_only_flags_without_llm_say_so(monkeypatch, capsys, tmp_path):
    out = run_cli(coordinator_main, monkeypatch, capsys, "--transcripts", "--extraction",
                  "--out", str(tmp_path / "case.json"))
    assert "only with --llm" in out


def test_llm_replay_summary_shows_tasks_and_the_ai_check(monkeypatch, capsys, tmp_path):
    out = run_cli(coordinator_main, monkeypatch, capsys, "--llm", "--replay", "--out", str(tmp_path / "case.json"))
    assert out.count("Task for a person") == 2
    assert "RESULT  Waiting for a person" in out
    assert "13 of 15" in out and "--details" in out
    assert "--extraction" not in out and "--transcripts" not in out
    assert "DIFF" not in out  # the per-call table stays behind --details


def test_details_flag_shows_every_event(monkeypatch, capsys, tmp_path):
    out = run_cli(coordinator_main, monkeypatch, capsys, "--details", "--out", str(tmp_path / "case.json"))
    assert "promise_missed" in out and "RESULT  Done" in out
    assert "only with --llm" not in out  # --details never warns; it shows what exists


def test_llm_details_shows_call_text_and_the_ai_check(monkeypatch, capsys, tmp_path):
    out = run_cli(coordinator_main, monkeypatch, capsys, "--llm", "--replay", "--details",
                  "--out", str(tmp_path / "case.json"))
    assert "promise_missed" in out  # every event
    assert "| US:" in out  # each call's text
    assert "DIFF" in out  # what the AI wrote down vs the script


def test_eval_default_is_a_scorecard(monkeypatch, capsys, tmp_path):
    out = run_cli(eval_main, monkeypatch, capsys, "--replay", "--out", str(tmp_path / "eval.json"))
    assert "93 recorded answers" in out and "Unsafe" in out and "--details" in out
    assert "conditional_yes" not in out  # per-case tables stay behind --details


def test_eval_details_flag_shows_every_case(monkeypatch, capsys, tmp_path):
    out = run_cli(eval_main, monkeypatch, capsys, "--replay", "--details", "--out", str(tmp_path / "eval.json"))
    assert "conditional_yes" in out and "Unsafe" in out
