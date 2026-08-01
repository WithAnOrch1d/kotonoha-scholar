import argparse
import json
import sys
from pathlib import Path

from kotonoha_api.domain.enums import DocumentFormat
from kotonoha_api.domain.errors import DomainError
from kotonoha_api.parsing.serialization import parse_result_to_payload
from kotonoha_api.parsing.service import ParsingService


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Parse one immutable Kotonoha artifact")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--format", choices=["docx", "pdf", "latex", "text"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    arguments = _arguments()
    try:
        source = arguments.input.resolve(strict=True)
        output = arguments.output.resolve(strict=False)
        if output.exists():
            print("parser output path already exists", file=sys.stderr)
            return 2
        result = ParsingService().parse_format(source, DocumentFormat(arguments.format))
        payload = parse_result_to_payload(result)
        output.write_text(
            json.dumps(payload.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
    except DomainError as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 3
    except Exception as error:
        print(f"unexpected parser failure: {type(error).__name__}: {error}", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
