"""Tests for NADA DDI/Metadata JSON as source of truth and the ``nada`` Crosswalk plugin."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from dartfx.crosswalk import CrosswalkEngine, SpecRef
from dartfx.nada import (
    NadaCrosswalkReader,
    NadaServer,
    NadaStudy,
    extract_nada_json_metadata,
    is_nada_metadata_json,
)

MICRODATA_DDI_JSON: dict[str, Any] = {
    "doc_desc": {
        "idno": "DOC_KEN_2025",
        "title": "Kenya Household Survey 2025",
        "prod_date": "2025-03-01",
    },
    "study_desc": {
        "title_statement": {
            "idno": "KEN_2025_HHS_v01",
            "title": "Kenya Household Survey 2025",
            "sub_title": "Wave 1",
            "identifiers": [{"type": "doi", "identifier": "10.48529/ken-2025"}],
        },
        "authoring_entity": [{"name": "Kenya National Bureau of Statistics", "affiliation": "Government of Kenya"}],
        "production_statement": {
            "producers": [{"name": "KNBS Statistical Unit", "abbr": "KNBS"}],
            "prod_date": "2025-02-15",
            "funding_agencies": [{"name": "World Bank", "abbr": "WB", "grant": "TF-001"}],
        },
        "distribution_statement": {
            "distributors": [{"name": "KNBS Microdata Portal", "uri": "https://statistics.knbs.or.ke"}],
            "contact": [{"name": "Data Helpdesk", "email": "data@knbs.or.ke"}],
            "distribution_date": "2025-04-01",
        },
        "version_statement": {"version": "1.0", "version_date": "2025-04-10"},
        "bib_citation": "KNBS (2025). Kenya Household Survey 2025.",
        "study_info": {
            "abstract": "Nationally representative household survey.",
            "keywords": [{"keyword": "households", "vocab": "LCSH"}],
            "topics": [{"topic": "Demographics"}],
            "nation": [{"name": "Kenya", "abbreviation": "KEN"}],
            "geog_coverage": "National",
            "bbox": [{"west": 33.9, "east": 41.9, "south": -4.7, "north": 5.0}],
            "coll_dates": [{"start": "2025-01-01", "end": "2025-03-31"}],
            "universe": "All private households in Kenya.",
            "analysis_unit": "Household and individual",
        },
        "method": {
            "data_collection": {
                "data_collectors": [{"name": "KNBS Field Teams"}],
                "sampling_procedure": "Two-stage stratified cluster sampling",
                "coll_mode": ["Face-to-face [f2f]"],
                "weight": "Design weight wgt_hh",
            }
        },
        "data_access": {
            "dataset_use": {
                "conditions": "https://creativecommons.org/licenses/by/4.0/",
                "restrictions": "Public use file",
            }
        },
    },
    "data_files": [
        {
            "file_id": "F1",
            "file_name": "households.csv",
            "description": "Household roster",
            "case_count": 1200,
            "var_count": 2,
        },
        {
            "file_id": "F2",
            "file_name": "individuals.csv",
            "description": "Individual members",
            "case_count": 4800,
            "var_count": 1,
        },
    ],
    "variables": [
        {
            "vid": "V1",
            "file_id": "F1",
            "name": "hh_size",
            "labl": "Household size",
            "var_intrvl": "discrete",
            "var_dcml": 0,
            "var_format": {"type": "numeric"},
            "var_qstn_qstnlit": "How many people live in this household?",
            "var_sumstat": [
                {"type": "min", "value": 1},
                {"type": "max", "value": 14},
                {"type": "mean", "value": 4.2},
                {"type": "vald", "value": 1200},
            ],
        },
        {
            "vid": "V2",
            "file_id": "F1",
            "name": "urban_rural",
            "labl": "Urban or Rural",
            "var_format": {"type": "numeric"},
            "var_catgry": [
                {"value": 1, "label": "Urban", "stats": [{"type": "freq", "value": 500}]},
                {"value": 2, "label": "Rural", "stats": [{"type": "freq", "value": 700}]},
            ],
        },
        {
            "vid": "V3",
            "file_id": "F2",
            "name": "age",
            "labl": "Age in years",
            "var_intrvl": "contin",
            "var_dcml": 0,
            "var_format": {"type": "numeric"},
        },
    ],
}

DOCUMENT_JSON: dict[str, Any] = {
    "document_description": {
        "title_statement": {"idno": "DOC_KEN_2025", "title": "Kenya Statistical Abstract 2025"},
        "authors": [{"name": "KNBS"}],
        "abstract": "Annual statistical report.",
        "date_published": "2025-05-01",
    }
}


def _json_only_study(ddi_json: dict[str, Any], study_env: dict[str, Any] | None = None) -> NadaStudy:
    server = NadaServer("statistics.knbs.or.ke", lookup_installation=True)
    server.get_study = MagicMock(  # type: ignore[method-assign]
        return_value=study_env
        or {
            "dataset": {
                "id": 101,
                "idno": "KEN_2025_HHS_v01",
                "title": "Kenya Household Survey 2025",
                "type": "survey",
                "data_access_type": "public",
                "changed": "2025-04-12",
            }
        }
    )
    server.get_study_json = MagicMock(return_value=ddi_json)  # type: ignore[method-assign]
    server.get_study_ddi = MagicMock(return_value=None)  # type: ignore[method-assign]
    server.get_study_resources = MagicMock(return_value=[])  # type: ignore[method-assign]
    server.get_study_croissant = MagicMock(return_value=None)  # type: ignore[method-assign]
    return server.study("KEN_2025_HHS_v01")


def test_is_nada_metadata_json_and_extraction() -> None:
    assert is_nada_metadata_json(MICRODATA_DDI_JSON) is True
    assert is_nada_metadata_json(DOCUMENT_JSON) is True
    assert is_nada_metadata_json({"foo": "bar"}) is False

    meta = extract_nada_json_metadata(MICRODATA_DDI_JSON)
    assert meta.id == "KEN_2025_HHS_v01"
    assert meta.title == "Kenya Household Survey 2025"
    assert meta.doi == "10.48529/ken-2025"
    assert meta.abstract == "Nationally representative household survey."
    assert len(meta.files) == 2
    assert len(meta.variables) == 3
    assert meta.variables[0].summary_stats["mean"] == 4.2
    assert meta.variables[1].categories[0].label == "Urban"
    assert meta.variables[1].categories[0].frequency == 500


def test_nada_study_json_source_of_truth_without_xml() -> None:
    study = _json_only_study(MICRODATA_DDI_JSON)
    assert study.has_ddi is True
    assert study.has_variables is True
    assert len(study.files) == 2
    assert len(study.variables) == 3

    # Downstream FAIR formats work purely from NADA JSON (without XML)
    cdif = json.loads(study.get_cdif(profile="all", include_codes=True))
    assert cdif["schema:name"] == "Kenya Household Survey 2025"

    dcat_ttl = study.get_dcat_graph(profile="ap-hvd").serialize(format="turtle")
    assert "Kenya Household Survey 2025" in dcat_ttl

    cr = study.get_croissant(source="ddi")
    assert cr["name"] == "Kenya Household Survey 2025"
    assert len(cr["recordSet"]) >= 2

    cdi_graph, _stats = study.get_ddi_cdif_graph_with_stats(files=["F1"])
    assert len(cdi_graph) > 0

    fair_meta = study.get_fair_metadata()
    assert fair_meta["title"][0]["source"] == "nada_json"

    # get_ddi_codebook: default source="json" synthesizes DDI 2.6; source="xml" raises if upstream XML absent
    with pytest.raises(ValueError, match="DDI-Codebook XML"):
        study.get_ddi_codebook(source="xml")

    synthesized = study.get_ddi_codebook()
    assert "<codeBook" in synthesized
    assert 'version="2.6"' in synthesized
    assert 'xmlns="ddi:codebook:2_6"' in synthesized
    assert "Kenya Household Survey 2025" in synthesized
    assert "hh_size" in synthesized

    synthesized_25 = study.get_ddi_codebook(codebook_version="2.5", pretty=True)
    assert 'version="2.5"' in synthesized_25
    assert 'xmlns="ddi:codebook:2_5"' in synthesized_25

    auto_xml = study.get_ddi_codebook(source="auto")
    assert "<codeBook" in auto_xml

    native_with_vars = study.get_native_data()
    assert len(native_with_vars["variables"]) == 3
    native_no_vars = study.get_native_data(include_variables=False)
    assert "variables" not in native_no_vars


def test_nada_study_non_microdata_json() -> None:
    doc_study = _json_only_study(
        DOCUMENT_JSON,
        study_env={"dataset": {"id": 202, "idno": "DOC_KEN_2025", "type": "document", "data_access_type": "open"}},
    )
    assert doc_study.has_ddi is False
    assert doc_study.has_variables is False

    cdif_doc = json.loads(doc_study.get_cdif(profile="discovery"))
    assert cdif_doc["schema:name"] == "Kenya Statistical Abstract 2025"

    with pytest.raises(ValueError, match="microdata/DDI"):
        doc_study.get_ddi_codebook(source="json")
    with pytest.raises(ValueError, match="microdata/DDI"):
        doc_study.get_ddi_cdif_graph()


def test_nada_crosswalk_plugin_reader_and_engine() -> None:
    reader = NadaCrosswalkReader()
    assert reader.sniff(MICRODATA_DDI_JSON) == "nada@5.0"
    assert reader.sniff(DOCUMENT_JSON) == "nada@5.0"

    engine = CrosswalkEngine(load_plugins=False)
    engine.register_reader(reader)
    assert engine.detect_spec(MICRODATA_DDI_JSON) == SpecRef(spec="nada", version="5.0")

    ir = engine.read(MICRODATA_DDI_JSON)
    assert ir.descriptive.title == "Kenya Household Survey 2025"
    assert len(ir.structure.variables) == 3

    # Convert NADA JSON -> DDI-L 4.0, DDI-L 3.3, DDI-CDI, Croissant, DCAT
    res_ddil4 = engine.convert(MICRODATA_DDI_JSON, source_spec="nada", target_spec="ddi-l@4.0")
    assert res_ddil4.output is not None

    res_ddil33 = engine.convert(MICRODATA_DDI_JSON, source_spec="nada", target_spec="ddi-l@3.3")
    assert isinstance(res_ddil33.output, str)
    assert "<" in res_ddil33.output

    res_cdi = engine.convert(MICRODATA_DDI_JSON, source_spec="nada", target_spec="ddi-cdi@1.0")
    assert len(res_cdi.output) > 0

    res_cr = engine.convert(MICRODATA_DDI_JSON, source_spec="nada", target_spec="croissant@1.1")
    assert res_cr.output["name"] == "Kenya Household Survey 2025"
