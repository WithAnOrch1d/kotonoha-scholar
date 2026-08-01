from pathlib import Path

from kotonoha_api.parsing.ocr import PaddleOcrEngine


def main() -> None:
    engine = PaddleOcrEngine(model_cache=Path("data/models/paddle"))
    engine.prepare()
    print("Experimental PaddleOCR mobile models are ready in data/models/paddle")


if __name__ == "__main__":
    main()
