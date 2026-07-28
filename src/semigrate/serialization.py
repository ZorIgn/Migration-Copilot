from __future__ import annotations

import json
from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel

from semigrate.canonical import canonical_data

ModelT = TypeVar("ModelT", bound=BaseModel)


def load_model(path: Path, model: type[ModelT]) -> ModelT:
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text) if path.suffix.lower() in {".yaml", ".yml"} else json.loads(text)
    return model.model_validate(data)


def dump_model(path: Path, value: BaseModel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical_data(value)
    if path.suffix.lower() in {".yaml", ".yml"}:
        text = yaml.safe_dump(
            data,
            allow_unicode=True,
            sort_keys=True,
            default_flow_style=False,
            width=100,
        )
    else:
        text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text.replace("\r\n", "\n"), encoding="utf-8", newline="\n")

