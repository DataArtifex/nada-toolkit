"""High-level NADA study model with DDI-Codebook core + NADA JSON enrichment & fallback."""

from __future__ import annotations

import logging
import urllib.parse
from pathlib import Path
from typing import Any, Literal

from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, ConfigDict, PrivateAttr
from rdflib import Graph

from dartfx.croissant import normalize_croissant
from dartfx.crosswalk import CrosswalkEngine, FairMetadataIR
from dartfx.crosswalk.ir.models import (
    AccessAndRightsFacet,
    Agent,
    AgentsFacet,
    CodeCategory,
    CodeList,
    DescriptiveFacet,
    DistributionFile,
    DistributionsFacet,
    IdentificationFacet,
    ProvenanceFacet,
    StructureFacet,
    VariableField,
)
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


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class NadaStudy(BaseModel):
    """High-level interface to an IHSN NADA study/resource.

    Uses DDI-Codebook XML as the authoritative core metadata source when available,
    continuously enriched with NADA study JSON, external resources, and portal
    registry metadata, and gracefully falls back to NADA study JSON for non-DDI
    resources (documents, tables, geospatial, time series, etc.).
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    server: NadaServer
    idno: str
    numeric_id: int | str | None = None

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
        """Verify that at least DDI XML or NADA study JSON exists for this IDNO."""
        has_json = bool(self.study_json)
        has_ddi = bool(self.ddi_xml)
        if not has_json and not has_ddi:
            raise NadaApiError(
                f"Study '{self.idno}' not found on NADA server {self.server.installation.clean_hostname}",
                self.json_download_url,
                404,
            )

    @property
    def has_ddi(self) -> bool:
        return self.codebook is not None

    @property
    def has_variables(self) -> bool:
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
        if self.codebook and self.codebook.get_title():
            return str(self.codebook.get_title())
        return str(self.study_json.get("title") or self.idno)

    @property
    def abstract(self) -> str | None:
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

    def build_metadata(
        self,
        enrich_with_json: bool = True,
        include_resources: bool = True,
    ) -> CodebookMetadata:
        """Build canonical ``CodebookMetadata`` from DDI-Codebook + NADA JSON + portal registry."""
        cb = self.codebook
        sjson: dict[str, Any] = {}
        if enrich_with_json or cb is None:
            try:
                sjson = self.study_json
            except NadaApiError:
                if cb is None:
                    raise
                sjson = {}

        if cb is None and not sjson:
            raise NadaApiError(
                f"Study '{self.idno}' not found on NADA server {self.server.installation.clean_hostname}",
                self.json_download_url,
                404,
            )

        meta = extract_codebook_metadata(cb) if cb is not None else CodebookMetadata(id=self.idno)

        # Portal / ServerInstallation enrichment
        inst = self.server.installation
        meta.catalog_name = inst.name or inst.clean_hostname
        meta.catalog_url = inst.url
        meta.landing_page = self.server.get_study_url(self.idno, numeric_id=sjson.get("id") or self.numeric_id)
        if cb is not None:
            meta.ddi_url = self.ddi_download_url
        meta.json_url = self.json_download_url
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

        # NADA study JSON enrichment & fallback
        if sjson:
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

        # External resources
        if include_resources:
            ext_res: list[ExternalResource] = []
            for res in self.resources:
                r_title = _clean_str(res.get("title") or res.get("filename")) or "Resource"
                r_url = _clean_str(res.get("filename"))
                if r_url and not r_url.startswith(("http://", "https://")):
                    # NADA stores relative filenames for downloadable resources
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
    ) -> str:
        """Return DDI-Codebook XML (raises ``ValueError`` for non-DDI resources)."""
        self._ensure_exists()
        xml = self.ddi_xml
        if not xml:
            raise ValueError(f"Study '{self.idno}' does not expose DDI-Codebook XML (requires a microdata/DDI study).")
        if not include_variables or max_variables is not None:
            from lxml import etree

            root = etree.fromstring(xml.encode("utf-8"))
            for dd in list(root):
                local = etree.QName(dd).localname if isinstance(dd.tag, str) else ""
                if local == "dataDscr":
                    if not include_variables:
                        root.remove(dd)
                    elif max_variables is not None:
                        limit = max(0, max_variables)
                        kept = 0
                        for child in list(dd):
                            child_local = etree.QName(child).localname if isinstance(child.tag, str) else ""
                            if child_local == "var":
                                if kept >= limit:
                                    dd.remove(child)
                                else:
                                    kept += 1
            if pretty:
                etree.indent(root, space="  ")
            return etree.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8")
        if pretty and self.codebook is not None:
            return self.codebook.to_xml_string(pretty=True)
        return xml

    def get_ddi_cdif_graph_with_stats(
        self,
        use_skos: bool = True,
        files: list[str] | None = None,
        max_variables: int | None = None,
        include_variables: bool = True,
    ) -> tuple[Graph, dict[str, Any]]:
        """Convert DDI-Codebook XML to a DDI-CDI RDF graph with allocation stats."""
        self._ensure_exists()
        cb = self.codebook
        if cb is None:
            raise ValueError(f"Study '{self.idno}' does not have DDI-Codebook XML (requires a microdata/DDI study).")
        if not cb.fileDscr or (include_variables and not cb.search_variables()):
            raise ValueError(f"Study '{self.idno}' does not contain tabular file/variable metadata for DDI-CDI.")
        return codebook_to_cdif_graph_with_stats(
            cb,
            base_uri=self.landing_page,
            files=files,
            use_skos=use_skos,
            max_variables=max_variables,
            strict_ids=False,
            include_variables=include_variables,
        )

    def get_ddi_cdif_graph(
        self,
        use_skos: bool = True,
        files: list[str] | None = None,
        max_variables: int | None = None,
        include_variables: bool = True,
    ) -> Graph:
        """Convert DDI-Codebook XML to a DDI-CDI RDF graph."""
        graph, _ = self.get_ddi_cdif_graph_with_stats(
            use_skos=use_skos,
            files=files,
            max_variables=max_variables,
            include_variables=include_variables,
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

    def _build_croissant_ir(self, meta: CodebookMetadata) -> FairMetadataIR:
        """Convert ``CodebookMetadata`` into ``FairMetadataIR`` for Croissant export."""
        files = [
            DistributionFile(
                id=f.id,
                name=f.name or f.id,
                description=f.description,
                download_url=f.download_url,
                media_type=f.media_type,
                row_count=f.case_count,
                var_count=f.variable_count,
            )
            for f in meta.files
        ]
        codelists: dict[str, CodeList] = {}
        variables: list[VariableField] = []
        for v in meta.variables:
            cl_id: str | None = None
            if v.categories:
                cl_id = f"cl_{v.id}"
                codelists[cl_id] = CodeList(
                    id=cl_id,
                    name=v.label or v.name,
                    categories=[
                        CodeCategory(value=str(c.value), label=c.label, is_missing=bool(c.is_missing))
                        for c in v.categories
                    ],
                )
            dtype = (
                v.data_type
                if v.data_type in {"integer", "number", "float", "boolean", "date", "datetime"}
                else "string"
            )
            variables.append(
                VariableField(
                    id=v.id,
                    name=v.name,
                    label=v.label,
                    description=v.description,
                    file_id=v.file_ids[0] if v.file_ids else (files[0].id if files else None),
                    data_type=dtype,  # type: ignore[arg-type]
                    codelist_id=cl_id,
                    question_text=v.question_text,
                )
            )
        publishers = [
            Agent(name=p.name, agent_type="organization", role="publisher", url=p.uri or meta.catalog_url)
            for p in (list(meta.distributors) + list(meta.producers))
            if p.name
        ]
        if not publishers and meta.provider_org and meta.provider_org.name:
            publishers.append(
                Agent(
                    name=meta.provider_org.name,
                    agent_type="organization",
                    role="publisher",
                    url=meta.provider_org.uri or meta.catalog_url,
                )
            )
        elif not publishers and meta.catalog_name:
            publishers.append(Agent(name=meta.catalog_name, agent_type="organization", url=meta.catalog_url))

        creators = [Agent(name=a.name, role="creator") for a in meta.authors if a.name]
        return FairMetadataIR(
            identification=IdentificationFacet(
                id=meta.id or self.idno,
                doi=meta.doi,
                version=meta.version,
                landing_page=meta.landing_page,
            ),
            descriptive=DescriptiveFacet(
                title=meta.title or meta.id or self.idno,
                abstract=meta.abstract,
                keywords=[k.value for k in meta.keywords if k.value],
                languages=[meta.language] if meta.language else [],
            ),
            agents=AgentsFacet(creators=creators, publishers=publishers),
            access_and_rights=AccessAndRightsFacet(
                license=meta.license_url or meta.license,
                citation=meta.citation,
            ),
            distributions=DistributionsFacet(files=files),
            structure=StructureFacet(variables=variables),
            codelists=codelists,
            provenance=ProvenanceFacet(
                source_spec="ddi-c",
                date_modified=meta.date_modified,
                date_published=meta.date_published,
            ),
        )

    def get_croissant(
        self,
        source: Literal["ddi", "native", "auto"] = "ddi",
        include_codes: bool = True,
        max_codes: int = 100,
        files: list[str] | None = None,
        max_variables: int | None = None,
        croissant_version: str = "1.1",
        include_variables: bool = True,
    ) -> dict[str, Any]:
        """Return MLCommons Croissant JSON-LD from DDI-Codebook (default) or NADA native endpoint."""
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
                ir = self._build_croissant_ir(self.build_metadata())
                engine = CrosswalkEngine(load_plugins=False)
                return dict(
                    engine.write(
                        ir,
                        f"croissant@{croissant_version}",
                        include_codes=include_codes,
                        max_codes=max_codes,
                        files=files,
                        max_variables=max_variables,
                        include_variables=include_variables,
                    )
                )
            native = self.native_croissant
            if native:
                return normalize_croissant(native, enrichment={"url": self.landing_page})
            raise ValueError(f"Study '{self.idno}' has neither tabular DDI variables nor native Croissant metadata.")

        # Default: source == "ddi"
        ir = self._build_croissant_ir(self.build_metadata())
        engine = CrosswalkEngine(load_plugins=False)
        return dict(
            engine.write(
                ir,
                f"croissant@{croissant_version}",
                include_codes=include_codes,
                max_codes=max_codes,
                files=files,
                max_variables=max_variables,
                include_variables=include_variables,
            )
        )

    def get_fair_metadata(self) -> dict[str, list[dict[str, Any]]]:
        """Return normalized FAIR concept dictionary resolved from DDI-Codebook + NADA JSON."""
        meta = self.build_metadata()
        out: dict[str, list[dict[str, Any]]] = {}

        def _add(concept: str, val: str | None, source: str) -> None:
            if val:
                out.setdefault(concept, []).append({"value": val, "source": source})

        _add("identifier", meta.id, "ddi" if self.has_ddi else "nada_json")
        _add("doi", meta.doi, "nada_json" if self.doi else "ddi")
        _add("title", meta.title, "ddi" if self.has_ddi else "nada_json")
        _add("description", meta.abstract, "ddi" if self.has_ddi else "nada_json")
        _add("language", meta.language, "ddi")
        _add("date_issued", meta.date_published, "ddi")
        _add("date_modified", meta.date_modified, "nada_json" if self.study_json.get("changed") else "ddi")
        _add("access_rights", meta.data_access_type, "nada_json")
        for cond in meta.access_conditions:
            _add("access_rights", cond, "ddi")
        _add("license", meta.license_url or meta.license, "ddi")
        for nat in meta.nations:
            _add("spatial_coverage", nat.name, "ddi" if self.has_ddi else "nada_json")
        for gn in meta.portal_geonames:
            _add("spatial_coverage", gn, "portal")
        for tr in meta.temporal_coverage:
            _add("temporal_coverage", tr.to_iso_interval(), "ddi" if self.has_ddi else "nada_json")
        for prod in meta.producers:
            _add("publisher_unit", prod.name, "ddi")
        if meta.provider_org:
            _add("provider", meta.provider_org.name, "portal")
        for meth in meta.collection_mode:
            _add("methodology", meth, "ddi")
        return out

    def get_markdown(self, sections: list[str] | None = None) -> str:
        """Return a Markdown-formatted description of this study."""
        meta = self.build_metadata()
        return codebook_to_markdown(meta, sections=sections)

    def get_native_data(self, include_resources: bool = False) -> dict[str, Any]:
        """Return NADA-native JSON payload for this study."""
        self._ensure_exists()
        data = dict(self.study_json)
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
                ddi_url=self.ddi_download_url,
                has_ddi=self.has_ddi,
            ).strip()
            + "\n"
        )


NadaDataset = NadaStudy
