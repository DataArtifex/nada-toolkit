"""Offline unit tests and cross-format parity tests for NadaStudy, NadaDcatGenerator, and NadaCdifGenerator."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from dartfx.nada import NadaCdifGenerator, NadaDcatGenerator, NadaServer, NadaStudy, get_known_servers

AFG_XML_PATH = Path(__file__).parents[2] / "ddi-toolkit" / "tests" / "data" / "codebook" / "AFG_2021_WBCS_v01_M.xml"

SAMPLE_AFG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<codeBook version="2.5" ID="AFG_2021_WBCS_v01_M" xml:lang="en" xmlns="ddi:codebook:2_5">
  <stdyDscr>
    <citation>
      <titlStmt><titl>World Bank Group Country Survey 2021</titl><IDNo agency="doi">10.48529/afg-2021</IDNo></titlStmt>
      <distStmt><distDate date="2021-05-27">2021-05-27</distDate></distStmt>
    </citation>
    <stdyInfo>
      <abstract>Afghanistan country survey sample metadata.</abstract>
      <sumDscr><nation abbr="AFG">Afghanistan</nation></sumDscr>
    </stdyInfo>
  </stdyDscr>
  <fileDscr ID="F1"><fileTxt><fileName>afg_2021.csv</fileName></fileTxt></fileDscr>
  <dataDscr>
    <var ID="V1" name="v1" files="F1" dcml="0"><labl>Var 1</labl><varFormat type="numeric"/></var>
    <var ID="V2" name="v2" files="F1"><labl>Var 2</labl><catgry><catValu>1</catValu><labl>Yes</labl></catgry></var>
    <var ID="V3" name="v3" files="F1"><labl>Var 3</labl><varFormat type="character"/></var>
    <var ID="V4" name="v4" files="F1"><labl>Var 4</labl><varFormat type="numeric"/></var>
    <var ID="V5" name="v5" files="F1"><labl>Var 5</labl><varFormat type="numeric"/></var>
    <var ID="V6" name="v6" files="F1"><labl>Var 6</labl><varFormat type="numeric"/></var>
    <var ID="V7" name="v7" files="F1"><labl>Var 7</labl><varFormat type="numeric"/></var>
    <var ID="V8" name="v8" files="F1"><labl>Var 8</labl><varFormat type="numeric"/></var>
    <var ID="V9" name="v9" files="F1"><labl>Var 9</labl><varFormat type="numeric"/></var>
    <var ID="V10" name="v10" files="F1"><labl>Var 10</labl><varFormat type="numeric"/></var>
    <var ID="V11" name="v11" files="F1"><labl>Var 11</labl><varFormat type="numeric"/></var>
    <var ID="V12" name="v12" files="F1"><labl>Var 12</labl><varFormat type="numeric"/></var>
  </dataDscr>
</codeBook>
"""

SAMPLE_STUDY_JSON: dict[str, Any] = {
    "dataset": {
        "id": 9876,
        "idno": "AFG_2021_WBCS_v01_M",
        "title": "World Bank Group Country Survey 2021 (NADA JSON)",
        "doi": "10.48529/afg-2021",
        "repositoryid": "WBCS",
        "type": "survey",
        "data_access_type": "public",
        "data_access_url": "https://microdata.worldbank.org/index.php/catalog/9876/get-microdata",
        "created": "2021-05-27T00:00:00Z",
        "changed": "2024-02-10T12:00:00Z",
    }
}

SAMPLE_RESOURCES_JSON: list[dict[str, Any]] = [
    {
        "title": "Survey Questionnaire (English)",
        "dctype": "Document, Questionnaire [doc/qst]",
        "filename": "https://microdata.worldbank.org/files/afg_2021_qst.pdf",
    }
]

SAMPLE_DOC_STUDY_JSON: dict[str, Any] = {
    "dataset": {
        "id": 555,
        "idno": "DOC_2025_REPORT",
        "title": "National Statistical Yearbook 2025",
        "abstract": "Annual statistical compendium (PDF only, no microdata).",
        "type": "document",
        "nation": "Kenya",
        "year_start": 2025,
        "year_end": 2025,
        "data_access_type": "open",
        "created": "2025-01-15",
        "changed": "2025-02-01",
    }
}


def _mock_study(idno: str = "AFG_2021_WBCS_v01_M", with_ddi: bool = True) -> NadaStudy:
    server = NadaServer("microdata.worldbank.org", lookup_installation=True)
    xml_text = (
        (AFG_XML_PATH.read_text(encoding="utf-8") if AFG_XML_PATH.exists() else SAMPLE_AFG_XML) if with_ddi else None
    )
    server.get_study = MagicMock(return_value=SAMPLE_STUDY_JSON if with_ddi else SAMPLE_DOC_STUDY_JSON)  # type: ignore[method-assign]
    server.get_study_json = MagicMock(return_value=None)  # type: ignore[method-assign]
    server.get_study_ddi = MagicMock(return_value=xml_text)  # type: ignore[method-assign]
    server.get_study_resources = MagicMock(return_value=SAMPLE_RESOURCES_JSON if with_ddi else [])  # type: ignore[method-assign]
    server.get_study_croissant = MagicMock(  # type: ignore[method-assign]
        return_value={"@context": "https://schema.org/", "name": "Native NADA Croissant"}
    )
    return server.study(idno)


def test_get_known_servers_deduplicated() -> None:
    servers = get_known_servers()
    assert len(servers) >= 50
    assert "microdata.worldbank.org" in servers
    assert "catalog.ihsn.org" in servers


def test_nada_study_ddi_plus_json_enrichment_and_parity() -> None:
    study = _mock_study()
    meta = study.build_metadata()

    # DDI-Codebook core + NADA JSON enrichment
    assert meta.title == "World Bank Group Country Survey 2021"
    assert meta.doi == "10.48529/afg-2021"
    assert meta.date_modified == "2024-02-10T12:00:00Z"
    assert meta.data_access_type == "public"
    assert meta.collection_id == "WBCS"
    assert len(meta.external_resources) == 1

    # Cross-standard parity: CDIF 2.0, DCAT, Croissant, DDI-CDI, Markdown, FAIR metadata, Code
    cdif_jsonld = json.loads(study.get_cdif(profile="all", max_variables=5, include_codes=True, max_codes=3))
    assert cdif_jsonld["schema:name"] == "World Bank Group Country Survey 2021"
    assert "https://doi.org/10.48529/afg-2021" in cdif_jsonld["schema:sameAs"]

    dcat_ttl = study.get_dcat_graph(profile="us").serialize(format="turtle")
    assert "World Bank Group Country Survey 2021" in dcat_ttl

    cr_ddi = study.get_croissant(source="ddi", include_codes=True, max_codes=5)
    assert cr_ddi["name"] == "World Bank Group Country Survey 2021"
    assert len(cr_ddi["recordSet"]) >= 1

    cr_native = study.get_croissant(source="native")
    assert cr_native["name"] == "Native NADA Croissant"
    assert "url" in cr_native

    ddi_cdi_graph, stats = study.get_ddi_cdif_graph_with_stats(max_variables=10)
    assert len(ddi_cdi_graph) > 0
    assert stats["truncated"] is True
    assert stats["included_variables"] == 10

    md = study.get_markdown()
    assert "World Bank Group Country Survey 2021" in md
    assert "Survey Questionnaire (English)" in md

    fair_meta = study.get_fair_metadata()
    assert fair_meta["doi"][0]["value"] == "10.48529/afg-2021"

    snippet = study.get_code("python-nada")
    assert "NadaServer" in snippet
    assert "AFG_2021_WBCS_v01_M" in snippet


def test_nada_non_ddi_fallback_and_422_errors() -> None:
    study = _mock_study(idno="DOC_2025_REPORT", with_ddi=False)
    assert study.has_ddi is False
    assert study.has_variables is False

    # Discovery / DCAT / Markdown gracefully fall back to NADA study JSON
    cdif_doc = json.loads(study.get_cdif(profile="all"))
    assert cdif_doc["schema:name"] == "National Statistical Yearbook 2025"

    dcat_ttl = study.get_dcat_graph(profile="w3c").serialize(format="turtle")
    assert "National Statistical Yearbook 2025" in dcat_ttl

    md = study.get_markdown()
    assert "National Statistical Yearbook 2025" in md

    # Tabular/DDI-only endpoints raise ValueError (mapped to HTTP 422 in FairProxy)
    with pytest.raises(ValueError, match="DDI-Codebook"):
        study.get_ddi_codebook()
    with pytest.raises(ValueError, match="DDI-Codebook"):
        study.get_ddi_cdif_graph()
    with pytest.raises(ValueError, match="variable-level"):
        study.get_cdif(profile="data_description")
    with pytest.raises(ValueError, match="tabular"):
        study.get_croissant(source="ddi")


def test_nada_catalog_search_to_cdif_and_dcat() -> None:
    server = NadaServer("microdata.worldbank.org", lookup_installation=True)
    cdif_gen = NadaCdifGenerator(server=server)
    search_payload = {
        "result": {
            "total": 1,
            "rows": [
                {
                    "id": 9876,
                    "idno": "AFG_2021_WBCS_v01_M",
                    "title": "World Bank Group Country Survey 2021",
                    "nation": "Afghanistan",
                    "year_start": 2020,
                    "year_end": 2021,
                    "type": "survey",
                    "data_access_type": "public",
                    "changed": "2024-02-10",
                }
            ],
        }
    }
    models = cdif_gen.build_from_search_results(search_payload)
    assert len(models) == 1
    assert models[0].name == "World Bank Group Country Survey 2021"

    dcat_gen = NadaDcatGenerator(server=server, studies=[_mock_study()])
    graph = dcat_gen.get_graph(profile="ap")
    assert len(graph) > 0
