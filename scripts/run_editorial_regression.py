from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from packages.research.regression import (
    ModelVersions,
    evaluate_reference_case,
    load_reference_suite,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the deterministic editorial regression set.")
    parser.add_argument(
        "--cases",
        type=Path,
        default=Path("tests/fixtures/editorial_reference_cases.json"),
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--research-model")
    parser.add_argument("--hook-selector-model")
    arguments = parser.parse_args()

    suite = load_reference_suite(arguments.cases)
    model_versions = ModelVersions(
        research_dossier=(arguments.research_model or suite.baseline_models.research_dossier),
        hook_selection_script=(
            arguments.hook_selector_model or suite.baseline_models.hook_selection_script
        ),
    )
    results = [evaluate_reference_case(case, suite.thresholds) for case in suite.cases]
    mismatches = [
        result.case_id
        for case, result in zip(suite.cases, results, strict=True)
        if case.expected_approved != result.approved
    ]
    comparison_key = ":".join(
        (
            suite.suite_version,
            suite.prompt_versions.research_dossier,
            suite.prompt_versions.hook_selection_script,
            model_versions.research_dossier,
            model_versions.hook_selection_script,
        )
    )
    payload = {
        "schema_version": 1,
        "suite_version": suite.suite_version,
        "evaluated_at": datetime.now(UTC).isoformat(),
        "comparison_key": comparison_key,
        "prompt_versions": suite.prompt_versions.model_dump(mode="json"),
        "model_versions": model_versions.model_dump(mode="json"),
        "thresholds": suite.thresholds.model_dump(mode="json"),
        "case_count": len(suite.cases),
        "mismatches": mismatches,
        "results": [asdict(result) for result in results],
    }
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    if mismatches:
        raise SystemExit(f"editorial regression mismatches: {', '.join(mismatches)}")


if __name__ == "__main__":
    main()
