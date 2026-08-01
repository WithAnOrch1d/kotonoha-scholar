from pathlib import Path

import pytest
from pydantic import ValidationError

from kotonoha_api.parsing.serialization import (
    ParseResultPayload,
    parse_result_from_payload,
    parse_result_to_payload,
)
from kotonoha_api.parsing.text import TextParser


def test_parse_result_payload_round_trip_preserves_canonical_data(tmp_path: Path) -> None:
    source = tmp_path / "feedback.md"
    source.write_text("# 意见\n\n请补充日文先行研究。", encoding="utf-8")
    original = TextParser().parse(source)

    serialized = parse_result_to_payload(original).model_dump_json()
    validated = ParseResultPayload.model_validate_json(serialized)
    restored = parse_result_from_payload(validated)

    assert restored == original


def test_parse_result_payload_rejects_unknown_fields_and_invalid_hash(tmp_path: Path) -> None:
    source = tmp_path / "feedback.txt"
    source.write_text("修改意见", encoding="utf-8")
    payload = parse_result_to_payload(TextParser().parse(source)).model_dump(mode="json")
    payload["unexpected"] = True
    with pytest.raises(ValidationError, match="extra_forbidden"):
        ParseResultPayload.model_validate(payload)

    payload.pop("unexpected")
    payload["source_sha256"] = "not-a-hash"
    with pytest.raises(ValidationError, match="string_pattern_mismatch"):
        ParseResultPayload.model_validate(payload)
