"""Crosswalk plugin exposing IHSN NADA metadata JSON and NadaStudy to ``dartfx-crosswalk``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dartfx.crosswalk.base import SpecReader
from dartfx.crosswalk.ir.models import FairMetadataIR

from .ddi_json import codebook_metadata_to_ir, extract_nada_json_metadata, is_nada_metadata_json


def get_nada_mapping_path() -> Path:
    """Return the path to NADA's declarative crosswalk YAML mapping."""
    return Path(__file__).parent / "data" / "nada_crosswalk.yaml"


class NadaCrosswalkReader(SpecReader):
    """Plugin ``SpecReader`` converting a ``NadaStudy`` or NADA JSON dict/payload into ``FairMetadataIR``."""

    spec_id = "nada"
    supported_versions = ("5.0",)

    def sniff(self, source: Any) -> str | None:
        """Detect ``NadaStudy`` instances or NADA / World Bank metadata JSON payloads."""
        cls_name = type(source).__name__
        mod_name = type(source).__module__
        if cls_name == "NadaStudy" or ("dartfx.nada" in mod_name and hasattr(source, "build_metadata")):
            return "nada@5.0"

        parsed: Any = None
        if isinstance(source, dict):
            parsed = source
        elif isinstance(source, Path):
            try:
                text = source.read_text(encoding="utf-8", errors="replace").lstrip()
                if text.startswith("{"):
                    parsed = json.loads(text)
            except Exception:
                return None
        elif isinstance(source, str):
            stripped = source.strip()
            if stripped.startswith("{"):
                try:
                    parsed = json.loads(stripped)
                except json.JSONDecodeError:
                    return None
            elif not stripped.startswith("<"):
                p = Path(stripped)
                if p.is_file():
                    try:
                        text = p.read_text(encoding="utf-8", errors="replace").lstrip()
                        if text.startswith("{"):
                            parsed = json.loads(text)
                    except Exception:
                        return None

        if isinstance(parsed, dict) and is_nada_metadata_json(parsed):
            return "nada@5.0"
        return None

    def read(self, source: Any, **options: Any) -> FairMetadataIR:
        """Read a ``NadaStudy`` or NADA metadata JSON payload into ``FairMetadataIR``."""
        _ = options
        if hasattr(source, "build_metadata") and hasattr(source, "idno"):
            meta = source.build_metadata()
            return codebook_metadata_to_ir(meta, source_spec="nada", source_version="5.0")

        payload: dict[str, Any]
        if isinstance(source, dict):
            payload = source
        elif isinstance(source, Path):
            payload = json.loads(source.read_text(encoding="utf-8"))
        elif isinstance(source, str):
            stripped = source.strip()
            if stripped.startswith("{"):
                payload = json.loads(stripped)
            else:
                payload = json.loads(Path(stripped).read_text(encoding="utf-8"))
        else:
            raise TypeError(f"Unsupported NADA source type: {type(source).__name__}")

        if not isinstance(payload, dict):
            raise ValueError("NADA metadata JSON payload must be a JSON object.")

        meta = extract_nada_json_metadata(payload)
        return codebook_metadata_to_ir(meta, source_spec="nada", source_version="5.0")
