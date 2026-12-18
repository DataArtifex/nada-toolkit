"""High-level NADA study model with NADA DDI/Metadata JSON source of truth + XML fallback."""

from __future__ import annotations

import logging
import urllib.parse
from pathlib import Path
from typing import Any, Literal

from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, ConfigDict, PrivateAttr
from rdflib import Graph

from dartfx.croissant import normalize_croissant
from dartfx.crosswalk import CrosswalkEngine
from dartfx.crosswalk.writers.ddi_codebook import DdiCodebookWriter
from dartfx.ddi.ddicodebook import (
    CodebookMetadata,
    ExternalResource,
    FileSummary,
    StudyAgent,
    StudyIdentifier,
    StudyKeyword,
    StudyNation,
    TemporalRange,
    VariableSummary,
    codebook_to_markdown,
    codeBookType,
    extract_codebook_metadata,
    loadxmlstring,
)
from dartfx.ddi.ddicodebook.utils import codebook_to_cdif_graph_with_stats

from .ddi_json import (
    _unwrap_payload,
    codebook_metadata_to_ir,
    extract_nada_json_metadata,
    is_nada_metadata_json,
)
from .nada import NadaApiError, NadaServer

_TEMPLATES_DIR = Path(__file__).parent / "templates"

_CODE_ENV_ALIASES: dict[str, str] = {
    "python-nada": "python-nada",
    "python": "python-nada",
    "py": "python-nada",
    "nada": "python-nada",
    "python-requests": "python-requests",
    "requests": "python-requests",
    "r-httr": "r-httr",
    "r": "r-httr",
    "curl": "curl",
    "sh": "curl",
    "bash": "curl",
}


def _unwrap_study_json(payload: Any) -> dict[str, Any]:
    """Normalize NADA ``/catalog/{idno}`` JSON response envelope."""
    if not isinstance(payload, dict):
        return {}
    if isinstance(payload.get("dataset"), dict):
        return dict(payload["dataset"])
    if isinstance(payload.get("study"), dict):
        return dict(payload["study"])
    if isinstance(payload.get("result"), dict):
        return dict(payload["result"])
    return dict(payload)


def _unwrap_resources(payload: Any) -> list[dict[str, Any]]:
    """Normalize NADA ``/catalog/resources/{idno}`` JSON response."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("resources", "result", "rows"):
            val = payload.get(key)
            if isinstance(val, list):
                return [r for r in val if isinstance(r, dict)]
    return []


def _unwrap_list_payload(payload: Any, *keys: str) -> list[dict[str, Any]]:
    """Normalize NADA list responses (``data_files``, ``variables``, ``result``)."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in (*keys, "result", "rows", "data"):
            val = payload.get(key)
            if isinstance(val, list):
                return [r for r in val if isinstance(r, dict)]
    return []


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class NadaStudy(BaseModel):
    """High-level interface to an IHSN NADA study/resource.

    Uses NADA's DDI/Metadata JSON (``/api/catalog/json/{idno}``) as the primary
    source of truth when available, enriched with ``/api/catalog/{idno}`` envelope
    fields, external resources, and portal registry metadata, and gracefully falls
    back to DDI-Codebook XML (for legacy NADA servers) or catalog JSON.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    server: NadaServer
    idno: str
    numeric_id: int | str | None = None

    _ddi_json_loaded: bool = PrivateAttr(default=False)
    _ddi_json_cache: dict[str, Any] | None = PrivateAttr(default=None)
    _api_files_loaded: bool = PrivateAttr(default=False)
    _api_files_cache: list[dict[str, Any]] | None = PrivateAttr(default=None)
    _api_vars_loaded: bool = PrivateAttr(default=False)
    _api_vars_cache: list[dict[str, Any]] | None = PrivateAttr(default=None)
    _ddi_xml_loaded: bool = PrivateAttr(default=False)
    _ddi_xml_cache: str | None = PrivateAttr(default=None)
    _codebook_loaded: bool = PrivateAttr(default=False)
    _codebook_cache: codeBookType | None = PrivateAttr(default=None)
    _study_json_loaded: bool = PrivateAttr(default=False)
    _study_json_cache: dict[str, Any] = PrivateAttr(default_factory=dict)
    _resources_loaded: bool = PrivateAttr(default=False)
    _resources_cache: list[dict[str, Any]] = PrivateAttr(default_factory=list)
    _native_croissant_loaded: bool = PrivateAttr(default=False)
    _native_croissant_cache: dict[str, Any] | None = PrivateAttr(default=None)
    _native_schema_loaded: bool = PrivateAttr(default=False)
    _native_schema_cache: dict[str, Any] | None = PrivateAttr(default=None)

    @property
    def study_json(self) -> dict[str, Any]:
        """Fetch and cache study-level JSON metadata from NADA ``/catalog/{idno}``."""
        if not self._study_json_loaded:
            try:
                raw = self.server.get_study(self.idno)
                self._study_json_cache = _unwrap_study_json(raw)
                if self.numeric_id is None and self._study_json_cache.get("id") is not None:
                    self.numeric_id = self._study_json_cache.get("id")
            except NadaApiError as err:
                if err.status_code == 404:
                    self._study_json_cache = {}
                else:
                    raise
            self._study_json_loaded = True
        return self._study_json_cache

    @property
    def ddi_json(self) -> dict[str, Any] | None:
        """Fetch and cache full NADA DDI/Metadata JSON from ``/catalog/json/{idno}``."""
        if not self._ddi_json_loaded:
            num_id = self.numeric_id
            if num_id is None and self._study_json_loaded:
                num_id = self._study_json_cache.get("id")
            candidate: dict[str, Any] | None = None
            try:
                raw_json = self.server.get_study_json(self.idno, numeric_id=num_id)
                if isinstance(raw_json, dict) and raw_json:
                    candidate = raw_json
            except NadaApiError as err:
                if err.status_code not in (400, 404, 422):
                    raise
            except Exception as err:
                logging.debug(f"DDI JSON fetch failed for {self.idno}: {err}")

            if candidate is None:
                try:
                    sjson = self.study_json
                    if isinstance(sjson.get("metadata"), dict) and sjson["metadata"]:
                        candidate = sjson["metadata"]
                    elif is_nada_metadata_json(sjson):
                        candidate = sjson
                except Exception as err:
                    logging.debug(f"Study JSON metadata fallback failed for {self.idno}: {err}")

            self._ddi_json_cache = candidate
            self._ddi_json_loaded = True
        return self._ddi_json_cache

    def _fetch_api_data_files(self) -> list[dict[str, Any]]:
        if not self._api_files_loaded:
            try:
                raw = self.server.get_data_files(self.idno)
                self._api_files_cache = _unwrap_list_payload(raw, "data_files", "files")
            except Exception as err:
                logging.debug(f"Data files fetch failed for {self.idno}: {err}")
                self._api_files_cache = []
            self._api_files_loaded = True
        return self._api_files_cache or []

    def _fetch_api_variables(self) -> list[dict[str, Any]]:
        if not self._api_vars_loaded:
            try:
                raw = self.server.get_variables(self.idno)
                self._api_vars_cache = _unwrap_list_payload(raw, "variables")
            except Exception as err:
                logging.debug(f"Variables fetch failed for {self.idno}: {err}")
                self._api_vars_cache = []
            self._api_vars_loaded = True
        return self._api_vars_cache or []

    @property
    def ddi_xml(self) -> str | None:
        """Fetch and cache DDI-Codebook XML (returns ``None`` for non-DDI resources)."""
        if not self._ddi_xml_loaded:
            num_id = self.numeric_id
            if num_id is None and self._study_json_loaded:
                num_id = self._study_json_cache.get("id")
            try:
                raw_xml = self.server.get_study_ddi(self.idno, numeric_id=num_id)
                if isinstance(raw_xml, str) and "<codeBook" in raw_xml:
                    self._ddi_xml_cache = raw_xml
                else:
                    self._ddi_xml_cache = None
            except NadaApiError as err:
                if err.status_code in (400, 404, 422):
                    self._ddi_xml_cache = None
                else:
                    raise
            except Exception as err:
                logging.debug(f"DDI XML fetch failed for {self.idno}: {err}")
                self._ddi_xml_cache = None
            self._ddi_xml_loaded = True
        return self._ddi_xml_cache

    @property
    def codebook(self) -> codeBookType | None:
        """Parse and cache ``codeBookType`` from DDI-Codebook XML (``None`` if unavailable)."""
        if not self._codebook_loaded:
            xml = self.ddi_xml
            if xml:
                try:
                    self._codebook_cache = loadxmlstring(xml)
                except Exception as err:
                    logging.warning(f"Failed parsing DDI XML for {self.idno}: {err}")
                    self._codebook_cache = None
            self._codebook_loaded = True
        return self._codebook_cache

    @property
    def resources(self) -> list[dict[str, Any]]:
        """Fetch and cache external resources (questionnaires, reports, etc.)."""
        if not self._resources_loaded:
            try:
                raw = self.server.get_study_resources(self.idno)
                self._resources_cache = _unwrap_resources(raw)
            except NadaApiError as err:
                if err.status_code in (404, 400):
                    self._resources_cache = []
                else:
                    logging.debug(f"Resources fetch failed for {self.idno}: {err}")
                    self._resources_cache = []
            except Exception as err:
                logging.debug(f"Resources fetch failed for {self.idno}: {err}")
                self._resources_cache = []
            self._resources_loaded = True
        return self._resources_cache

    @property
    def native_croissant(self) -> dict[str, Any] | None:
        """Fetch and cache native NADA Croissant JSON-LD (``None`` if unsupported)."""
        if not self._native_croissant_loaded:
            try:
                raw = self.server.get_study_croissant(self.idno)
                self._native_croissant_cache = raw if isinstance(raw, dict) else None
            except Exception:
                self._native_croissant_cache = None
            self._native_croissant_loaded = True
        return self._native_croissant_cache

    @property
    def native_schema_org(self) -> dict[str, Any] | None:
        """Fetch and cache Schema.org JSON-LD from the study landing page."""
        if not self._native_schema_loaded:
            try:
                raw = self.server.get_study_schema(self.idno, numeric_id=self.numeric_id)
                self._native_schema_cache = raw if isinstance(raw, dict) else None
            except Exception:
                self._native_schema_cache = None
            self._native_schema_loaded = True
        return self._native_schema_cache

    def _ensure_exists(self) -> None:
        """Verify that at least NADA JSON or DDI XML exists for this IDNO."""
        has_json = bool(self.study_json) or bool(self.ddi_json)
        if not has_json and not bool(self.ddi_xml):
            raise NadaApiError(
                f"Study '{self.idno}' not found on NADA server {self.server.installation.clean_hostname}",
                self.json_download_url,
                404,
            )

    def _is_microdata_json(self) -> bool:
        djson = self.ddi_json
        if not djson:
            return False
        meta_block, _ = _unwrap_payload(djson)
        return isinstance(meta_block.get("study_desc"), dict) or isinstance(meta_block.get("doc_desc"), dict)

    @property
    def has_ddi(self) -> bool:
        """Return ``True`` if this study has microdata/DDI metadata (JSON or XML)."""
        return self._is_microdata_json() or self.codebook is not None

    @property
    def has_variables(self) -> bool:
        """Return ``True`` if this study exposes variable-level metadata."""
        djson = self.ddi_json
        if djson:
            meta_block, _ = _unwrap_payload(djson)
            if meta_block.get("variables"):
                return True
        cb = self.codebook
        return bool(cb and cb.search_variables())

    @property
    def is_tabular(self) -> bool:
        return self.has_variables

    @property
    def landing_page(self) -> str:
        num_id = self.numeric_id
        if num_id is None and self._study_json_loaded:
            num_id = self._study_json_cache.get("id")
        return self.server.get_study_url(self.idno, numeric_id=num_id)

    @property
    def ddi_download_url(self) -> str:
        encoded = urllib.parse.quote(self.idno.strip(), safe="")
        return f"{self.server.url}/{self.server.api_base_path}/catalog/ddi/{encoded}"

    @property
    def ddi_json_download_url(self) -> str:
        encoded = urllib.parse.quote(self.idno.strip(), safe="")
        return f"{self.server.url}/{self.server.api_base_path}/catalog/json/{encoded}"

    @property
    def json_download_url(self) -> str:
        encoded = urllib.parse.quote(self.idno.strip(), safe="")
        return f"{self.server.url}/{self.server.api_base_path}/catalog/{encoded}"

    @property
    def resource_type(self) -> str | None:
        return _clean_str(self.study_json.get("type"))

    @property
    def data_access_type(self) -> str | None:
        return _clean_str(self.study_json.get("data_access_type"))

    @property
    def collection_id(self) -> str | None:
        return _clean_str(self.study_json.get("repositoryid"))

    @property
    def doi(self) -> str | None:
        return _clean_str(self.study_json.get("doi"))

    @property
    def title(self) -> str:
        if self.ddi_json:
            meta_block, _ = _unwrap_payload(self.ddi_json)
            t = _clean_str(meta_block.get("study_desc", {}).get("title_statement", {}).get("title"))
            if t:
                return t
        if self.codebook and self.codebook.get_title():
            return str(self.codebook.get_title())
        return str(self.study_json.get("title") or self.idno)

    @property
    def abstract(self) -> str | None:
        if self.ddi_json:
            meta_block, _ = _unwrap_payload(self.ddi_json)
            s_info = meta_block.get("study_desc", {}).get("study_info", {})
            if isinstance(s_info, dict) and s_info.get("abstract"):
                return _clean_str(s_info.get("abstract"))
        if self.codebook and self.codebook.get_abstract():
            return self.codebook.get_abstract()
        s_info = self.study_json.get("metadata", {}).get("study_desc", {}).get("study_info", {})
        if isinstance(s_info, dict) and s_info.get("abstract"):
            return _clean_str(s_info.get("abstract"))
        return _clean_str(self.study_json.get("abstract"))

    @property
    def files(self) -> list[FileSummary]:
        return self.build_metadata(enrich_with_json=False, include_resources=False).files

    @property
    def variables(self) -> list[VariableSummary]:
        return self.build_metadata(enrich_with_json=False, include_resources=False).variables

    def _enrich_from_study_envelope(self, meta: CodebookMetadata, sjson: dict[str, Any]) -> None:
        if not sjson:
            return
        if not meta.id:
            meta.id = _clean_str(sjson.get("idno")) or self.idno
        if not meta.title:
            meta.title = _clean_str(sjson.get("title")) or self.idno
        if not meta.doi and (doi_val := _clean_str(sjson.get("doi"))):
            meta.doi = doi_val
            meta.identifiers.append(StudyIdentifier(value=doi_val, agency="doi", is_doi=True))
        if changed := _clean_str(sjson.get("changed")):
            meta.date_modified = changed
        if created := _clean_str(sjson.get("created")):
            meta.date_created = meta.date_created or created
            meta.date_published = meta.date_published or created
        if access_type := _clean_str(sjson.get("data_access_type")):
            meta.data_access_type = access_type
        if access_url := _clean_str(sjson.get("data_access_url")):
            meta.data_access_url = access_url
        if col_id := _clean_str(sjson.get("repositoryid")):
            meta.collection_id = col_id
        if r_type := _clean_str(sjson.get("type")):
            meta.resource_type = r_type

        if not meta.abstract:
            s_info = sjson.get("metadata", {}).get("study_desc", {}).get("study_info", {})
            abs_text = (s_info.get("abstract") if isinstance(s_info, dict) else None) or sjson.get("abstract")
            meta.abstract = _clean_str(abs_text)

        if not meta.nations and (nation := _clean_str(sjson.get("nation"))):
            meta.nations = [StudyNation(name=nation)]

        if not meta.temporal_coverage:
            ys = _clean_str(sjson.get("year_start"))
            ye = _clean_str(sjson.get("year_end"))
            if ys or ye:
                meta.temporal_coverage = [TemporalRange(start=ys, end=ye)]

        if not meta.authors and (auth_ent := _clean_str(sjson.get("authoring_entity"))):
            meta.authors = [StudyAgent(name=auth_ent)]

        if not meta.keywords and isinstance(sjson.get("tags"), list):
            meta.keywords = [StudyKeyword(value=str(t)) for t in sjson["tags"] if t]

    def build_metadata(
        self,
        enrich_with_json: bool = True,
        include_resources: bool = True,
        metadata_source: Literal["auto", "json", "xml"] = "auto",
    ) -> CodebookMetadata:
        """Build canonical ``CodebookMetadata`` from NADA JSON (primary) or DDI-Codebook XML."""
        mode = metadata_source.strip().lower()
        if mode not in ("auto", "json", "xml"):
            raise ValueError(f"Unsupported metadata_source '{metadata_source}'. Use 'auto', 'json', or 'xml'.")

        sjson: dict[str, Any] = {}
        try:
            sjson = self.study_json
        except NadaApiError:
            sjson = {}

        djson: dict[str, Any] | None = None
        cb: codeBookType | None = None
        meta: CodebookMetadata | None = None

        if mode in ("auto", "json"):
            djson = self.ddi_json
            if djson is not None and is_nada_metadata_json(djson):
                meta_block, _ = _unwrap_payload(djson)
                is_micro = isinstance(meta_block.get("study_desc"), dict) or isinstance(
                    meta_block.get("doc_desc"), dict
                )
                api_files: list[dict[str, Any]] | None = None
                api_vars: list[dict[str, Any]] | None = None
                if is_micro:
                    if not meta_block.get("data_files"):
                        api_files = self._fetch_api_data_files()
                    if not meta_block.get("variables"):
                        api_vars = self._fetch_api_variables()
                meta = extract_nada_json_metadata(
                    djson,
                    study_envelope=sjson if enrich_with_json else None,
                    data_files=api_files,
                    variables=api_vars,
                    idno=self.idno,
                )
                # In auto mode, if microdata JSON lacks variables/files, supplement from XML if present
                if mode == "auto" and is_micro and not meta.variables and not meta.files:
                    cb = self.codebook
                    if cb is not None:
                        xml_meta = extract_codebook_metadata(cb)
                        meta.files = xml_meta.files
                        meta.variables = xml_meta.variables

        if meta is None and mode in ("auto", "xml"):
            cb = self.codebook
            if cb is not None:
                meta = extract_codebook_metadata(cb)
                if enrich_with_json:
                    self._enrich_from_study_envelope(meta, sjson)
            elif sjson:
                meta = CodebookMetadata(id=self.idno)
                self._enrich_from_study_envelope(meta, sjson)

        if meta is None and sjson:
            meta = CodebookMetadata(id=self.idno)
            self._enrich_from_study_envelope(meta, sjson)

        if meta is None:
            raise NadaApiError(
                f"Study '{self.idno}' not found on NADA server {self.server.installation.clean_hostname}",
                self.json_download_url,
                404,
            )

        # Portal / ServerInstallation enrichment
        inst = self.server.installation
        meta.catalog_name = inst.name or inst.clean_hostname
        meta.catalog_url = inst.url
        meta.landing_page = self.server.get_study_url(self.idno, numeric_id=sjson.get("id") or self.numeric_id)
        if cb is not None or self._is_microdata_json():
            meta.ddi_url = self.ddi_download_url
        meta.json_url = self.ddi_json_download_url if djson is not None else self.json_download_url
        meta.portal_domains = list(inst.domains or [])
        if inst.custodian:
            meta.provider_org = StudyAgent(
                name=inst.custodian.name or meta.catalog_name,
                uri=inst.custodian.url,
                ror=inst.custodian.ror,
            )
        if inst.geocoverage:
            meta.portal_geonames = list(inst.geocoverage.geonames or [])
            if inst.geocoverage.description:
                meta.portal_spatial = [inst.geocoverage.description]

        # External resources
        if include_resources:
            ext_res: list[ExternalResource] = []
            for res in self.resources:
                r_title = _clean_str(res.get("title") or res.get("filename")) or "Resource"
                r_url = _clean_str(res.get("filename"))
                if r_url and not r_url.startswith(("http://", "https://")):
                    r_url = None
                if not r_url:
                    r_url = _clean_str(res.get("url") or res.get("link"))
                ext_res.append(
                    ExternalResource(
                        title=r_title,
                        url=r_url,
                        resource_type=_clean_str(res.get("dctype") or res.get("type")),
                        description=_clean_str(res.get("description")),
                        filename=_clean_str(res.get("filename")),
                    )
                )
            meta.external_resources = ext_res

        return meta

    def get_ddi_codebook(
        self,
        pretty: bool = False,
        include_variables: bool = True,
        max_variables: int | None = None,
        source: Literal["xml", "json", "auto"] = "json",
        codebook_version: str = "2.6",
    ) -> str:
        """Return DDI-Codebook XML synthesized from NADA JSON (``json``, default) or upstream XML (``xml``)."""
        self._ensure_exists()
        mode = source.strip().lower()
        if mode not in ("xml", "json", "auto"):
            raise ValueError(f"Unsupported DDI Codebook source '{source}'. Supported: xml, json, auto.")

        if mode in ("xml", "auto"):
            xml = self.ddi_xml
            if xml:
                if (not include_variables or max_variables is not None) and self.codebook is not None:
                    cb_copy = self.codebook.model_copy(deep=True)
                    if not include_variables:
                        cb_copy.dataDscr = []
                    elif max_variables is not None and cb_copy.dataDscr:
                        for dd in cb_copy.dataDscr:
                            if getattr(dd, "var", None):
                                dd.var = dd.var[: max(0, int(max_variables))]
                    return str(cb_copy.to_xml_string(pretty=pretty))
                if pretty:
                    try:
                        from lxml import etree  # type: ignore[import-untyped]

                        parser = etree.XMLParser(remove_blank_text=True)
                        root = etree.fromstring(xml.encode("utf-8"), parser=parser)
                        etree.indent(root, space="  ")
                        return str(etree.tostring(root, encoding="unicode"))
                    except Exception:
                        if self.codebook is not None:
                            return self.codebook.to_xml_string(pretty=True)
                return xml
            if mode == "xml":
                raise ValueError(
                    f"Study '{self.idno}' does not expose DDI-Codebook XML (requires a microdata/DDI study)."
                )

        # mode == "json" or "auto" fallback
        if not self._is_microdata_json():
            raise ValueError(
                f"Study '{self.idno}' does not contain microdata/DDI metadata for DDI-Codebook XML synthesis."
            )
        meta = self.build_metadata(metadata_source="json")
        ir = codebook_metadata_to_ir(meta, source_spec="nada", source_version="5.0")
        xml_str = str(
            DdiCodebookWriter().write(
                ir,
                version=codebook_version,
                include_variables=include_variables,
                max_variables=max_variables,
            )
        )
        # DdiCodebookWriter already indents the output and preserves the requested version/namespace.
        return xml_str

    def get_ddi_cdif_graph_with_stats(
        self,
        use_skos: bool = True,
        files: list[str] | None = None,
        include_variables: bool = True,
        max_variables: int | None = None,
    ) -> tuple[Graph, dict[str, Any]]:
        """Convert NADA metadata (JSON-first, XML fallback) to a DDI-CDI RDF graph with allocation stats."""
        self._ensure_exists()
        if not self.has_ddi:
            raise ValueError(
                f"Study '{self.idno}' does not have DDI-Codebook metadata (requires a microdata/DDI study)."
            )

        meta = self.build_metadata()
        if not meta.files or not meta.variables:
            raise ValueError(f"Study '{self.idno}' does not contain tabular file/variable metadata for DDI-CDI.")

        effective_max = 0 if not include_variables else max_variables
        if self._is_microdata_json():
            ir = codebook_metadata_to_ir(meta, source_spec="nada", source_version="5.0")
            cb = DdiCodebookWriter().write(ir, version="2.6", as_model=True)
        else:
            cb = self.codebook
            if cb is None:
                raise ValueError(
                    f"Study '{self.idno}' does not have DDI-Codebook XML (requires a microdata/DDI study)."
                )

        return codebook_to_cdif_graph_with_stats(
            cb,
            base_uri=self.landing_page,
            files=files,
            use_skos=use_skos,
            max_variables=effective_max,
            strict_ids=False,
        )

    def get_ddi_cdif_graph(
        self,
        use_skos: bool = True,
        files: list[str] | None = None,
        include_variables: bool = True,
        max_variables: int | None = None,
    ) -> Graph:
        """Convert NADA metadata to a DDI-CDI RDF graph."""
        graph, _ = self.get_ddi_cdif_graph_with_stats(
            use_skos=use_skos,
            files=files,
            include_variables=include_variables,
            max_variables=max_variables,
        )
        return graph

    def get_cdif(
        self,
        profile: str = "all",
        format: str = "json-ld",
        include_variables: bool = True,
        include_stats: bool = True,
        include_codes: bool = False,
        max_codes: int = 20,
        files: list[str] | None = None,
        max_variables: int | None = None,
    ) -> str:
        """Generate CDIF 2.0 metadata (Discovery, Data Description, or combined)."""
        from .cdif import NadaCdifGenerator

        gen = NadaCdifGenerator(server=self.server)
        norm = profile.strip().lower().replace("-", "_")
        if norm in ("discovery", "cdif_discovery"):
            model = gen.build_discovery(
                self,
                include_variables=include_variables,
                files=files,
                max_variables=max_variables,
            )
        elif norm in ("data_description", "datadescription", "cdif_data_description"):
            model = gen.build_data_description(
                self,
                include_stats=include_stats,
                include_codes=include_codes,
                max_codes=max_codes,
                files=files,
                max_variables=max_variables,
            )
        elif norm in ("all", "combined"):
            model = gen.build_combined(
                self,
                include_variables=include_variables,
                include_stats=include_stats,
                include_codes=include_codes,
                max_codes=max_codes,
                files=files,
                max_variables=max_variables,
            )
        else:
            raise ValueError(f"Unsupported CDIF profile '{profile}'. Use 'discovery', 'data_description', or 'all'.")
        return gen.serialize(model, flavor=format)

    def get_dcat_graph(self, profile: str = "us") -> Graph:
        """Generate a DCAT RDF graph for this study."""
        from .dcat import NadaDcatGenerator

        gen = NadaDcatGenerator(server=self.server, studies=[self], profile=profile)
        return gen.get_graph()

    def get_croissant(
        self,
        source: Literal["ddi", "native", "auto"] = "ddi",
        include_codes: bool = True,
        max_codes: int = 100,
        files: list[str] | None = None,
        include_variables: bool = True,
        max_variables: int | None = None,
        croissant_version: str = "1.1",
    ) -> dict[str, Any]:
        """Return MLCommons Croissant JSON-LD from NADA metadata (default) or NADA native endpoint."""
        self._ensure_exists()
        mode = source.strip().lower()
        if mode not in ("ddi", "native", "auto"):
            raise ValueError(f"Unsupported Croissant source '{source}'. Supported: ddi, native, auto.")

        if mode == "native":
            native = self.native_croissant
            if not native:
                raise ValueError(f"Native NADA Croissant metadata is not available for study '{self.idno}'.")
            return normalize_croissant(native, enrichment={"url": self.landing_page})

        if mode == "auto":
            if self.has_variables:
                ir = codebook_metadata_to_ir(self.build_metadata())
                engine = CrosswalkEngine(load_plugins=False)
                return dict(
                    engine.write(
                        ir,
                        f"croissant@{croissant_version}",
                        include_codes=include_codes,
                        max_codes=max_codes,
                        files=files,
                        include_variables=include_variables,
                        max_variables=max_variables,
                    )
                )
            native = self.native_croissant
            if native:
                return normalize_croissant(native, enrichment={"url": self.landing_page})
            raise ValueError(f"Study '{self.idno}' has neither tabular DDI variables nor native Croissant metadata.")

        # Default: source == "ddi"
        ir = codebook_metadata_to_ir(self.build_metadata())
        engine = CrosswalkEngine(load_plugins=False)
        return dict(
            engine.write(
                ir,
                f"croissant@{croissant_version}",
                include_codes=include_codes,
                max_codes=max_codes,
                files=files,
                include_variables=include_variables,
                max_variables=max_variables,
            )
        )

    def get_fair_metadata(self) -> dict[str, list[dict[str, Any]]]:
        """Return normalized FAIR concept dictionary resolved from NADA JSON + portal registry."""
        meta = self.build_metadata()
        out: dict[str, list[dict[str, Any]]] = {}
        primary_src = "nada_json" if self.ddi_json is not None else ("ddi" if self.has_ddi else "nada_json")

        def _add(concept: str, val: str | None, source: str) -> None:
            if val:
                out.setdefault(concept, []).append({"value": val, "source": source})

        _add("identifier", meta.id, primary_src)
        _add("doi", meta.doi, "nada_json" if self.doi or self.ddi_json is not None else "ddi")
        _add("title", meta.title, primary_src)
        _add("description", meta.abstract, primary_src)
        _add("language", meta.language, primary_src)
        _add("date_issued", meta.date_published, primary_src)
        _add("date_modified", meta.date_modified, "nada_json" if self.study_json.get("changed") else primary_src)
        _add("access_rights", meta.data_access_type, "nada_json")
        for cond in meta.access_conditions:
            _add("access_rights", cond, primary_src)
        _add("license", meta.license_url or meta.license, primary_src)
        for nat in meta.nations:
            _add("spatial_coverage", nat.name, primary_src)
        for gn in meta.portal_geonames:
            _add("spatial_coverage", gn, "portal")
        for tr in meta.temporal_coverage:
            _add("temporal_coverage", tr.to_iso_interval(), primary_src)
        for prod in meta.producers:
            _add("publisher_unit", prod.name, primary_src)
        if meta.provider_org:
            _add("provider", meta.provider_org.name, "portal")
        for meth in meta.collection_mode:
            _add("methodology", meth, primary_src)
        return out

    def get_markdown(self, sections: list[str] | None = None) -> str:
        """Return a Markdown-formatted description of this study."""
        meta = self.build_metadata()
        return codebook_to_markdown(meta, sections=sections)

    def get_native_data(self, include_variables: bool = True, include_resources: bool = False) -> dict[str, Any]:
        """Return NADA-native JSON payload for this study (full DDI JSON by default, or study envelope)."""
        self._ensure_exists()
        base = self.ddi_json if self.ddi_json is not None else self.study_json
        data = dict(base)
        if not include_variables:
            data.pop("variables", None)
        if include_resources:
            data["resources"] = self.resources
        return data

    def get_code(self, environment: str, options: dict[str, Any] | None = None) -> str:
        """Render a client access code snippet for this NADA study."""
        del options
        key = environment.strip().lower()
        template_name = _CODE_ENV_ALIASES.get(key)
        if template_name is None:
            supported = ", ".join(sorted({"python-nada", "python-requests", "r-httr", "curl"}))
            raise ValueError(f"Unsupported NADA code environment '{environment}'. Supported: {supported}")
        env = Environment(loader=FileSystemLoader(str(_TEMPLATES_DIR)), autoescape=False)
        template = env.get_template(f"{template_name}.j2")
        return (
            template.render(
                host=self.server.installation.clean_hostname,
                base_url=self.server.url,
                idno=self.idno,
                json_url=self.json_download_url,
                ddi_json_url=self.ddi_json_download_url,
                ddi_url=self.ddi_download_url,
                has_ddi=self.has_ddi,
            ).strip()
            + "\n"
        )


NadaDataset = NadaStudy
