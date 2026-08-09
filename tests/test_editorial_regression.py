import json
import sys
from pathlib import Path

from packages.research.provider import (
    HOOK_SELECTION_PROMPT_VERSION,
    RESEARCH_PROMPT_VERSION,
)
from packages.research.regression import evaluate_reference_case, load_reference_suite
from scripts.run_editorial_regression import main


def test_editorial_reference_set_matches_expected_decisions_and_versions() -> None:
    suite = load_reference_suite(Path("tests/fixtures/editorial_reference_cases.json"))
    results = [evaluate_reference_case(case, suite.thresholds) for case in suite.cases]

    assert suite.suite_version == "editorial-reference-v2"
    assert suite.prompt_versions.research_dossier == RESEARCH_PROMPT_VERSION
    assert suite.prompt_versions.hook_selection_script == HOOK_SELECTION_PROMPT_VERSION
    assert len(suite.cases) == 6
    assert [result.approved for result in results] == [
        case.expected_approved for case in suite.cases
    ]
    assert any("citation" in reason for reason in results[1].rejection_reasons)
    assert any("date" in reason for reason in results[2].rejection_reasons)
    assert any("similar" in reason for reason in results[3].rejection_reasons)
    assert any("dense" in reason for reason in results[4].rejection_reasons)
    assert any("duration" in reason for reason in results[5].rejection_reasons)


def test_editorial_thresholds_are_explicit_and_keep_current_duration_target() -> None:
    thresholds = load_reference_suite(
        Path("tests/fixtures/editorial_reference_cases.json")
    ).thresholds

    assert thresholds.minimum_citation_score == 100
    assert thresholds.minimum_factual_score == 100
    assert thresholds.minimum_clarity_score == 70
    assert thresholds.minimum_originality_score == 25
    assert thresholds.minimum_utility_score == 100
    assert thresholds.minimum_duration_score == 100
    assert (thresholds.minimum_duration_seconds, thresholds.maximum_duration_seconds) == (50, 65)


def test_regression_report_records_prompt_and_model_comparison_versions(
    tmp_path: Path,
    monkeypatch,
) -> None:
    output = tmp_path / "report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_editorial_regression",
            "--output",
            str(output),
            "--research-model",
            "research-model-under-test",
            "--hook-selector-model",
            "selector-model-under-test",
        ],
    )

    main()

    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["model_versions"] == {
        "research_dossier": "research-model-under-test",
        "hook_selection_script": "selector-model-under-test",
    }
    assert report["prompt_versions"] == {
        "research_dossier": RESEARCH_PROMPT_VERSION,
        "hook_selection_script": HOOK_SELECTION_PROMPT_VERSION,
    }
    assert "research-model-under-test" in report["comparison_key"]
