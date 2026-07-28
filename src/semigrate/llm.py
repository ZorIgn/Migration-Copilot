from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import yaml
from openai import OpenAI
from pydantic import BaseModel, ConfigDict

from semigrate.models import MigrationPlan, SchemaIR


class LLMProposalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mapping_id: str
    source_aliases: list[str]
    target_alias: str
    recommended_transform: str
    rationale: str
    uncertainty: str


class LLMProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposals: list[LLMProposalItem]
    unresolved_questions: list[str]


@dataclass(frozen=True)
class LLMCallReceipt:
    provider: str
    model: str
    request_hash: str
    proposal: LLMProposal


def _stable_alias(prefix: str, value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}_{digest}"


def load_allowlist(path: Path | None) -> set[str]:
    if path is None or not path.exists():
        return set()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return set(data.get("safe_identifiers", []))


def build_fail_closed_context(
    plan: MigrationPlan,
    source: SchemaIR,
    target: SchemaIR,
    *,
    allowlist: set[str] | None = None,
    local_boundary: bool = False,
) -> dict[str, object]:
    allowlist = allowlist or set()
    aliases: dict[str, str] = {}

    def identifier(value: str, prefix: str) -> str:
        if local_boundary or value in allowlist:
            return value
        aliases[value] = aliases.get(value, _stable_alias(prefix, value))
        return aliases[value]

    source_tables = []
    for table in source.tables:
        source_tables.append(
            {
                "table": identifier(table.name, "st"),
                "columns": [
                    {
                        "name": identifier(column.name, "sc"),
                        "type": column.data_type,
                        "nullable": column.nullable,
                    }
                    for column in table.columns
                ],
                "identity_count": len(table.identity_columns),
            }
        )
    target_tables = []
    for table in target.tables:
        target_tables.append(
            {
                "table": identifier(table.name, "tt"),
                "columns": [
                    {
                        "name": identifier(column.name, "tc"),
                        "type": column.data_type,
                        "nullable": column.nullable,
                    }
                    for column in table.columns
                ],
            }
        )
    current = [
        {
            "mapping_id": mapping.id,
            "target_alias": identifier(mapping.target, "tc"),
            "transform": mapping.transform.kind,
            "risk": mapping.risk.value,
            "evidence_shape": [evidence.split("=", 1)[0] for evidence in mapping.evidence],
        }
        for entity in plan.entity_maps
        for mapping in entity.mappings
    ]
    return {
        "policy": {
            "names_are_aliased": not local_boundary,
            "comments_included": False,
            "raw_values_included": False,
            "top_values_included": False,
            "proposal_is_untrusted": True,
        },
        "source": source_tables,
        "target": target_tables,
        "current_candidates": current,
    }


class OpenAIProposer:
    def __init__(
        self,
        *,
        model: str = "gpt-5.6",
        base_url: str | None = None,
        api_key: str | None = None,
    ):
        self.model = model
        self.client = (
            OpenAI(base_url=base_url, api_key=api_key) if base_url else OpenAI(api_key=api_key)
        )
        self.provider = "openai-compatible" if base_url else "openai"

    def propose(self, context: dict[str, object]) -> LLMCallReceipt:
        request_text = json.dumps(context, ensure_ascii=False, sort_keys=True)
        response = self.client.responses.parse(
            model=self.model,
            input=[
                {
                    "role": "system",
                    "content": (
                        "You review database field-mapping candidates. Return proposals only; "
                        "never claim approval, never emit SQL, and list unresolved business "
                        "questions. Identifiers may be opaque privacy aliases."
                    ),
                },
                {"role": "user", "content": request_text},
            ],
            text_format=LLMProposal,
        )
        if response.output_parsed is None:
            raise RuntimeError("The model returned no structured proposal")
        return LLMCallReceipt(
            provider=self.provider,
            model=self.model,
            request_hash=hashlib.sha256(request_text.encode("utf-8")).hexdigest(),
            proposal=response.output_parsed,
        )
