from dataclasses import dataclass
from typing import Any

from kotonoha_api.domain.enums import VerificationStatus


@dataclass(frozen=True, slots=True)
class VerificationResult:
    status: VerificationStatus
    details: dict[str, Any]


class DeterministicTaskVerifier:
    """Checks the declared output contract without making another model call."""

    def verify(
        self,
        *,
        output: dict[str, Any],
        expected_output_schema: dict[str, Any],
    ) -> VerificationResult:
        raw_required = expected_output_schema.get("required", [])
        required = [str(item) for item in raw_required] if isinstance(raw_required, list) else []
        missing = [key for key in required if key not in output]
        status = VerificationStatus.FAILED if missing else VerificationStatus.PASSED
        return VerificationResult(
            status=status,
            details={"required": required, "missing": missing},
        )
