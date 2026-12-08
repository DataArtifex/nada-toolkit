"""Parser for IHSN NADA / World Bank Metadata JSON schemas -> CodebookMetadata and FairMetadataIR."""

from __future__ import annotations

import re
from typing import Any

from dartfx.crosswalk.ir.models import (
    AccessAndRightsFacet,
    Agent,
    AgentsFacet,
    BoundingBox,
    CodeCategory,
    CodeList,
    CoverageFacet,
    DescriptiveFacet,
    DistributionFile,
    DistributionsFacet,
    FairMetadataIR,
    FieldConstraints,
    IdentificationFacet,
    Identifier,
    MethodologyFacet,
    ProvenanceFacet,
    StructureFacet,
    TableStructure,
    VariableField,
    VariableStats,
)
from dartfx.crosswalk.ir.models import ExternalResource as IrExternalResource
from dartfx.crosswalk.ir.models import TemporalRange as IrTemporalRange
from dartfx.ddi.ddicodebook.extract import (
    CategorySummary,
    CodebookMetadata,
    FileSummary,
    GeoBoundingBox,
    StudyAgent,
    StudyFunding,
    StudyIdentifier,
    StudyKeyword,
    StudyNation,
    TemporalRange,
    VariableSummary,
)

_DOI_RE = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s]+)|^(10\.\d{4,9}/[^\s]+)$", re.I)

_NADA_SCHEMA_BLOCKS = (
    "study_desc",
    "doc_desc",
    "document_description",
    "table_description",
    "series_description",
    "project_desc",
    "image_description",
)


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if value is None:
        return []
    return [value]


def _parse_number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if isinstance(value, float) and value.is_integer() else value
    text = _clean_str(value)
    if text is None:
        return None
    try:
        if "." not in text and "e" not in text.lower():
            return int(text)
        num = float(text)
        return int(num) if num.is_integer() else num
    except ValueError:
        return None


def _parse_int(value: Any) -> int | None:
    num = _parse_number(value)
    return int(num) if num is not None else None


def _extract_doi(value: str | None) -> str | None:
    if not value:
        return None
    match = _DOI_RE.search(value.strip())
    if not match:
        return None
    return (match.group(1) or match.group(2) or "").rstrip(".,;") or None


def _unwrap_payload(
    payload: dict[str, Any],
    study_envelope: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(meta_block, envelope)`` from a raw NADA JSON payload."""
    env: dict[str, Any] = dict(study_envelope or {})
    root = dict(payload) if isinstance(payload, dict) else {}

    for key in ("dataset", "study", "result"):
        if isinstance(root.get(key), dict):
            root = dict(root[key])
            break

    # If root is a catalog envelope containing a nested `metadata` dict, merge envelope fields.
    if isinstance(root.get("metadata"), dict):
        for k, v in root.items():
            if k != "metadata" and k not in env:
                env[k] = v
        meta_block = dict(root["metadata"])
    else:
        meta_block = root
        for k in (
            "id",
            "idno",
            "title",
            "doi",
            "repositoryid",
            "type",
            "data_access_type",
            "data_access_url",
            "created",
            "changed",
            "nation",
            "year_start",
            "year_end",
            "authoring_entity",
            "tags",
            "abstract",
        ):
            if k in root and k not in env:
                env[k] = root[k]

    return meta_block, env


def is_nada_metadata_json(payload: Any) -> bool:
    """Return ``True`` if ``payload`` looks like an IHSN NADA / World Bank metadata JSON document."""
    if not isinstance(payload, dict):
        return False
    meta_block, _ = _unwrap_payload(payload)
    if any(isinstance(meta_block.get(k), dict) for k in _NADA_SCHEMA_BLOCKS):
        return True
    desc = meta_block.get("description")
    if isinstance(desc, dict) and ("identificationInfo" in desc or "hierarchyLevel" in desc):
        return True
    return False


def _parse_agents(items: Any, default_role: str | None = None) -> list[StudyAgent]:
    out: list[StudyAgent] = []
    for item in _as_list(items):
        if isinstance(item, str):
            name = _clean_str(item)
            if name:
                out.append(StudyAgent(name=name, role=default_role))
        elif isinstance(item, dict):
            name = _clean_str(item.get("name") or item.get("title") or item.get("org"))
            if not name:
                continue
            out.append(
                StudyAgent(
                    name=name,
                    affiliation=_clean_str(item.get("affiliation")),
                    abbr=_clean_str(item.get("abbr") or item.get("abbreviation")),
                    role=_clean_str(item.get("role")) or default_role,
                    email=_clean_str(item.get("email")),
                    uri=_clean_str(item.get("uri") or item.get("url")),
                    ror=_clean_str(item.get("ror")),
                )
            )
    return out


def _parse_keywords(items: Any, key_field: str = "keyword") -> list[StudyKeyword]:
    out: list[StudyKeyword] = []
    for item in _as_list(items):
        if isinstance(item, str):
            val = _clean_str(item)
            if val:
                out.append(StudyKeyword(value=val))
        elif isinstance(item, dict):
            val = _clean_str(item.get(key_field) or item.get("name") or item.get("title") or item.get("value"))
            if not val:
                continue
            out.append(
                StudyKeyword(
                    value=val,
                    vocab=_clean_str(item.get("vocab")),
                    vocab_uri=_clean_str(item.get("uri") or item.get("vocab_uri")),
                )
            )
    return out


def _parse_temporal(items: Any) -> list[TemporalRange]:
    out: list[TemporalRange] = []
    for item in _as_list(items):
        if isinstance(item, dict):
            start = _clean_str(item.get("start") or item.get("date"))
            end = _clean_str(item.get("end"))
            label = _clean_str(item.get("cycle") or item.get("label"))
            if start or end or label:
                out.append(TemporalRange(start=start, end=end, label=label))
    return out


def _infer_nada_var_dtype(var: dict[str, Any]) -> str:
    fmt = _as_dict(var.get("var_format"))
    fmt_type = _clean_str(fmt.get("type"))
    fmt_name = _clean_str(fmt.get("name") or fmt.get("formatname"))
    dcml = _parse_int(var.get("var_dcml"))
    intrvl = _clean_str(var.get("var_intrvl"))

    if fmt_name:
        low_fmt = fmt_name.lower()
        if any(tok in low_fmt for tok in ("datetime", "timestamp")):
            return "datetime"
        if "date" in low_fmt:
            return "date"
        if "bool" in low_fmt:
            return "boolean"

    if fmt_type:
        low_type = fmt_type.lower()
        if low_type == "numeric":
            if dcml is not None and dcml == 0:
                return "integer"
            if dcml is not None and dcml > 0:
                return "decimal"
            return "numeric"
        if low_type == "character":
            return "string"
        if low_type in ("date", "datetime", "boolean", "integer", "decimal"):
            return low_type

    if intrvl and intrvl.lower() == "contin":
        return "decimal" if (dcml is None or dcml > 0) else "integer"

    return "string"


def _parse_data_files(raw_files: list[dict[str, Any]]) -> list[FileSummary]:
    out: list[FileSummary] = []
    for idx, f in enumerate(raw_files, start=1):
        if not isinstance(f, dict):
            continue
        fid = _clean_str(f.get("file_id") or f.get("id")) or f"F{idx}"
        fname = _clean_str(f.get("file_name") or f.get("name")) or fid
        out.append(
            FileSummary(
                id=fid,
                name=fname,
                description=_clean_str(f.get("description")),
                file_type=_clean_str(f.get("file_type") or f.get("source_format")),
                case_count=_parse_int(f.get("case_count")),
                variable_count=_parse_int(f.get("var_count")),
            )
        )
    return out


def _parse_variables(raw_vars: list[dict[str, Any]], default_file_id: str | None) -> list[VariableSummary]:
    out: list[VariableSummary] = []
    for idx, v in enumerate(raw_vars, start=1):
        if not isinstance(v, dict):
            continue
        vid = _clean_str(v.get("vid") or v.get("id") or v.get("name")) or f"V{idx}"
        vname = _clean_str(v.get("name")) or vid
        label = _clean_str(v.get("labl") or v.get("label"))
        description = _clean_str(v.get("var_txt") or v.get("description"))

        qstn_parts = [
            p
            for p in (
                _clean_str(v.get("var_qstn_preqtxt")),
                _clean_str(v.get("var_qstn_qstnlit")),
                _clean_str(v.get("var_qstn_postqtxt")),
            )
            if p
        ]
        question_text = " ".join(qstn_parts) if qstn_parts else None

        fid = _clean_str(v.get("file_id"))
        file_ids = [fid] if fid else ([default_file_id] if default_file_id else [])

        stats: dict[str, int | float] = {}
        for st in _as_list(v.get("var_sumstat")):
            if not isinstance(st, dict):
                continue
            st_type = _clean_str(st.get("type")) or "stat"
            val = _parse_number(st.get("value"))
            if val is not None:
                stats[st_type] = val

        categories: list[CategorySummary] = []
        for cat in _as_list(v.get("var_catgry")):
            if not isinstance(cat, dict):
                continue
            cval = _clean_str(cat.get("value"))
            if cval is None:
                continue
            freq: int | float | None = None
            for cst in _as_list(cat.get("stats")):
                if isinstance(cst, dict) and (_clean_str(cst.get("type")) or "freq").lower() == "freq":
                    freq = _parse_number(cst.get("value"))
                    if freq is not None:
                        break
            is_miss = bool(cat.get("is_missing")) or str(cat.get("missing") or "").strip().upper() in {"Y", "YES", "1"}
            categories.append(
                CategorySummary(
                    value=cval,
                    label=_clean_str(cat.get("label") or cat.get("labl")),
                    frequency=freq,
                    is_missing=is_miss,
                )
            )

        out.append(
            VariableSummary(
                id=vid,
                name=vname,
                label=label,
                description=description,
                question_text=question_text,
                file_ids=file_ids,
                data_type=_infer_nada_var_dtype(v),
                interval=_clean_str(v.get("var_intrvl")),
                decimals=_parse_int(v.get("var_dcml")),
                is_weight=bool(_parse_int(v.get("var_wgt"))),
                summary_stats=stats,
                categories=categories,
            )
        )
    return out


def extract_nada_json_metadata(
    payload: dict[str, Any],
    *,
    study_envelope: dict[str, Any] | None = None,
    data_files: list[dict[str, Any]] | None = None,
    variables: list[dict[str, Any]] | None = None,
    idno: str | None = None,
) -> CodebookMetadata:
    """Extract canonical ``CodebookMetadata`` from a NADA / World Bank Metadata JSON payload."""
    meta_block, env = _unwrap_payload(payload, study_envelope=study_envelope)

    study_desc = _as_dict(meta_block.get("study_desc"))
    doc_desc = _as_dict(meta_block.get("doc_desc"))
    meta = CodebookMetadata()

    if study_desc or doc_desc:
        titl_stmt = _as_dict(study_desc.get("title_statement"))
        meta.id = _clean_str(titl_stmt.get("idno") or doc_desc.get("idno") or env.get("idno") or idno)
        meta.title = _clean_str(titl_stmt.get("title") or doc_desc.get("title") or env.get("title"))
        meta.subtitle = _clean_str(titl_stmt.get("sub_title"))
        meta.alternate_title = _clean_str(titl_stmt.get("alternate_title"))

        identifiers: list[StudyIdentifier] = []
        if meta.id:
            doi = _extract_doi(meta.id)
            identifiers.append(StudyIdentifier(value=meta.id, is_doi=bool(doi)))
            if doi and not meta.doi:
                meta.doi = doi
        for ident in _as_list(titl_stmt.get("identifiers")):
            if not isinstance(ident, dict):
                continue
            val = _clean_str(ident.get("identifier"))
            if not val:
                continue
            agency = _clean_str(ident.get("type"))
            doi = _extract_doi(val)
            is_doi = bool(doi) or (agency is not None and agency.lower() == "doi")
            identifiers.append(StudyIdentifier(value=doi or val, agency=agency, is_doi=is_doi))
            if is_doi and not meta.doi:
                meta.doi = doi or val
        meta.identifiers = identifiers

        meta.authors = _parse_agents(study_desc.get("authoring_entity"), default_role="author")

        prod_stmt = _as_dict(study_desc.get("production_statement"))
        meta.producers = _parse_agents(prod_stmt.get("producers"), default_role="producer")
        meta.date_created = _clean_str(prod_stmt.get("prod_date") or doc_desc.get("prod_date"))
        for f_item in _as_list(prod_stmt.get("funding_agencies")):
            if isinstance(f_item, dict) and (ag := _clean_str(f_item.get("name"))):
                meta.funders.append(
                    StudyFunding(
                        agency=ag,
                        abbr=_clean_str(f_item.get("abbr")),
                        role=_clean_str(f_item.get("role")),
                        grant_number=_clean_str(f_item.get("grant")),
                    )
                )

        dist_stmt = _as_dict(study_desc.get("distribution_statement"))
        meta.distributors = _parse_agents(dist_stmt.get("distributors"), default_role="distributor")
        meta.contacts = _parse_agents(dist_stmt.get("contact"), default_role="contact")
        meta.date_published = _clean_str(dist_stmt.get("distribution_date") or dist_stmt.get("deposit_date"))

        series_stmt = _as_dict(study_desc.get("series_statement"))
        meta.series_name = _clean_str(series_stmt.get("series_name"))
        meta.series_info = _clean_str(series_stmt.get("series_info"))

        ver_stmt = _as_dict(study_desc.get("version_statement"))
        meta.version = _clean_str(ver_stmt.get("version"))
        meta.date_modified = _clean_str(ver_stmt.get("version_date"))
        meta.citation = _clean_str(study_desc.get("bib_citation"))

        s_info = _as_dict(study_desc.get("study_info"))
        meta.abstract = _clean_str(s_info.get("abstract"))
        meta.keywords = _parse_keywords(s_info.get("keywords"), key_field="keyword")
        meta.topics = _parse_keywords(s_info.get("topics"), key_field="topic")
        meta.nations = [
            StudyNation(
                name=str(n.get("name")).strip(),
                abbr=_clean_str(n.get("abbreviation")),
            )
            for n in _as_list(s_info.get("nation"))
            if isinstance(n, dict) and _clean_str(n.get("name"))
        ]
        if gc := _clean_str(s_info.get("geog_coverage")):
            meta.geog_cover = [gc]
        if gu := _clean_str(s_info.get("geog_unit")):
            meta.geog_unit = [gu]
        for bb in _as_list(s_info.get("bbox")):
            if not isinstance(bb, dict):
                continue
            w = _parse_number(bb.get("west"))
            e = _parse_number(bb.get("east"))
            s = _parse_number(bb.get("south"))
            n = _parse_number(bb.get("north"))
            if None not in (w, e, s, n):
                meta.geo_bounding_boxes.append(
                    GeoBoundingBox(west=float(w), east=float(e), south=float(s), north=float(n))  # type: ignore[arg-type]
                )
        meta.temporal_coverage = _parse_temporal(s_info.get("coll_dates")) or _parse_temporal(
            s_info.get("time_periods")
        )
        if univ := _clean_str(s_info.get("universe")):
            meta.universe = [univ]
        if aunit := _clean_str(s_info.get("analysis_unit")):
            meta.analysis_units = [aunit]
        if dkind := _clean_str(s_info.get("data_kind")):
            meta.data_kind = [dkind]

        method = _as_dict(study_desc.get("method"))
        dc = _as_dict(method.get("data_collection"))
        if tm := _clean_str(dc.get("time_method")):
            meta.time_method = [tm]
        meta.data_collectors = _parse_agents(dc.get("data_collectors"), default_role="collector")
        if freq := _clean_str(dc.get("frequency")):
            meta.frequency = [freq]
        if sp := _clean_str(dc.get("sampling_procedure")):
            meta.sampling_procedure = [sp]
        meta.collection_mode = [c for c in (_clean_str(x) for x in _as_list(dc.get("coll_mode"))) if c]
        if ri := _clean_str(dc.get("research_instrument")):
            meta.research_instrument = [ri]
        if wt := _clean_str(dc.get("weight")):
            meta.weighting = [wt]
        ai = _as_dict(method.get("analysis_info"))
        if rr := _clean_str(ai.get("response_rate")):
            meta.response_rate = [rr]

        d_acc = _as_dict(study_desc.get("data_access"))
        d_avail = _as_dict(d_acc.get("dataset_availability"))
        meta.availability_status = _clean_str(d_avail.get("status"))
        d_use = _as_dict(d_acc.get("dataset_use"))
        if cond := _clean_str(d_use.get("conditions")):
            meta.access_conditions = [cond]
        if restr := _clean_str(d_use.get("restrictions")):
            meta.restrictions = [restr]
        meta.citation_requirement = _clean_str(d_use.get("cit_req"))
        meta.disclaimer = _clean_str(d_use.get("disclaimer"))

        raw_files = data_files if data_files is not None else _as_list(meta_block.get("data_files"))
        raw_vars = variables if variables is not None else _as_list(meta_block.get("variables"))
        meta.files = _parse_data_files(raw_files)
        default_fid = meta.files[0].id if meta.files else None
        meta.variables = _parse_variables(raw_vars, default_file_id=default_fid)

    else:
        # Non-microdata World Bank / NADA schemas
        if doc := _as_dict(meta_block.get("document_description")):
            ts = _as_dict(doc.get("title_statement"))
            meta.id = _clean_str(ts.get("idno") or meta_block.get("idno") or idno)
            meta.title = _clean_str(ts.get("title"))
            meta.subtitle = _clean_str(ts.get("sub_title"))
            meta.abstract = _clean_str(doc.get("abstract") or doc.get("description"))
            meta.authors = _parse_agents(doc.get("authors"), default_role="author")
            meta.date_created = _clean_str(doc.get("date_created"))
            meta.date_published = _clean_str(doc.get("date_published") or doc.get("date_available"))
            meta.date_modified = _clean_str(doc.get("date_modified"))
            meta.keywords = _parse_keywords(doc.get("keywords"))
            meta.topics = _parse_keywords(doc.get("topics"), key_field="topic")
        elif tbl := _as_dict(meta_block.get("table_description")):
            ts = _as_dict(tbl.get("title_statement"))
            meta.id = _clean_str(ts.get("idno") or idno)
            meta.title = _clean_str(ts.get("title"))
            meta.abstract = _clean_str(tbl.get("description"))
            meta.authors = _parse_agents(tbl.get("authoring_entity"), default_role="author")
            meta.distributors = _parse_agents(tbl.get("publisher"), default_role="publisher")
            meta.date_created = _clean_str(tbl.get("date_created"))
            meta.date_published = _clean_str(tbl.get("date_published"))
            meta.date_modified = _clean_str(tbl.get("date_modified"))
            meta.version = _clean_str(tbl.get("version"))
            meta.keywords = _parse_keywords(tbl.get("keywords"))
            meta.topics = _parse_keywords(tbl.get("topics"), key_field="topic")
        elif ser := _as_dict(meta_block.get("series_description")):
            meta.id = _clean_str(ser.get("idno") or idno)
            meta.doi = _clean_str(ser.get("doi"))
            meta.title = _clean_str(ser.get("display_name") or ser.get("name"))
            meta.abstract = _clean_str(ser.get("definition_long") or ser.get("definition_short"))
            meta.authors = _parse_agents(ser.get("authoring_entity"), default_role="author")
            meta.date_published = _clean_str(ser.get("date_released"))
            meta.date_modified = _clean_str(ser.get("date_last_update"))
            meta.keywords = _parse_keywords(ser.get("keywords"))
            meta.topics = _parse_keywords(ser.get("topics"), key_field="topic")
        elif geo := _as_dict(meta_block.get("description")):
            ident_info = _as_list(geo.get("identificationInfo"))
            first_id = _as_dict(ident_info[0]) if ident_info else {}
            cit = _as_dict(first_id.get("citation"))
            meta.id = _clean_str(geo.get("idno") or meta_block.get("idno") or idno)
            meta.title = _clean_str(cit.get("title"))
            meta.abstract = _clean_str(first_id.get("abstract"))
            meta.language = _clean_str(geo.get("language"))
            meta.date_modified = _clean_str(geo.get("dateStamp"))
        elif proj := _as_dict(meta_block.get("project_desc")):
            ts = _as_dict(proj.get("title_statement"))
            meta.id = _clean_str(ts.get("idno") or meta_block.get("idno") or idno)
            meta.title = _clean_str(ts.get("title"))
            meta.abstract = _clean_str(proj.get("abstract"))
            meta.language = _clean_str(proj.get("language"))
            meta.date_created = _clean_str(proj.get("production_date"))
            meta.authors = _parse_agents(proj.get("authoring_entity"), default_role="author")
            meta.keywords = _parse_keywords(proj.get("keywords"))
            meta.topics = _parse_keywords(proj.get("topics"), key_field="topic")
        elif img := _as_dict(meta_block.get("image_description")):
            dcmi = _as_dict(img.get("dcmi"))
            meta.id = _clean_str(img.get("idno") or idno)
            meta.title = _clean_str(dcmi.get("title"))
            meta.abstract = _clean_str(dcmi.get("description"))
            meta.license = _clean_str(_as_dict(img.get("license")).get("name"))

    # DataCite fallback (shared across World Bank schemas)
    if datacite := _as_dict(meta_block.get("datacite")):
        if not meta.doi and (dc_doi := _extract_doi(_clean_str(datacite.get("doi") or datacite.get("identifier")))):
            meta.doi = dc_doi

    # Tags fallback (top-level NADA schema array of {tag, tag_group} or strings)
    if not meta.keywords and isinstance(meta_block.get("tags"), list):
        for t in meta_block["tags"]:
            if isinstance(t, dict) and (tv := _clean_str(t.get("tag"))):
                meta.keywords.append(StudyKeyword(value=tv, vocab=_clean_str(t.get("tag_group"))))
            elif isinstance(t, str) and (tv := _clean_str(t)):
                meta.keywords.append(StudyKeyword(value=tv))

    # Catalog envelope enrichment
    if env:
        if not meta.id:
            meta.id = _clean_str(env.get("idno")) or idno
        if not meta.title:
            meta.title = _clean_str(env.get("title")) or meta.id or idno
        if not meta.doi and (doi_val := _clean_str(env.get("doi"))):
            meta.doi = _extract_doi(doi_val) or doi_val
            meta.identifiers.append(StudyIdentifier(value=meta.doi, agency="doi", is_doi=True))
        if changed := _clean_str(env.get("changed")):
            meta.date_modified = changed
        if created := _clean_str(env.get("created")):
            meta.date_created = meta.date_created or created
            meta.date_published = meta.date_published or created
        if access_type := _clean_str(env.get("data_access_type")):
            meta.data_access_type = access_type
        if access_url := _clean_str(env.get("data_access_url")):
            meta.data_access_url = access_url
        if col_id := _clean_str(env.get("repositoryid")):
            meta.collection_id = col_id
        if r_type := _clean_str(env.get("type")):
            meta.resource_type = r_type
        if not meta.abstract and (abs_text := _clean_str(env.get("abstract"))):
            meta.abstract = abs_text
        if not meta.nations and (nation := _clean_str(env.get("nation"))):
            meta.nations = [StudyNation(name=nation)]
        if not meta.temporal_coverage:
            ys = _clean_str(env.get("year_start"))
            ye = _clean_str(env.get("year_end"))
            if ys or ye:
                meta.temporal_coverage = [TemporalRange(start=ys, end=ye)]
        if not meta.authors and (auth_ent := _clean_str(env.get("authoring_entity"))):
            meta.authors = [StudyAgent(name=auth_ent, role="author")]
        if not meta.keywords and isinstance(env.get("tags"), list):
            for t in env["tags"]:
                if isinstance(t, dict) and (tv := _clean_str(t.get("tag"))):
                    meta.keywords.append(StudyKeyword(value=tv))
                elif t:
                    meta.keywords.append(StudyKeyword(value=str(t)))

    if not meta.id and idno:
        meta.id = idno
    if not meta.title:
        meta.title = meta.id or idno

    return meta


def _map_ir_dtype(raw: str | None) -> Any:
    mapping = {
        "integer": "integer",
        "int": "integer",
        "number": "number",
        "numeric": "number",
        "float": "float",
        "decimal": "float",
        "boolean": "boolean",
        "bool": "boolean",
        "date": "date",
        "datetime": "datetime",
    }
    if not raw:
        return "string"
    return mapping.get(raw.strip().lower(), "string")


def _map_ir_measurement(raw: str | None) -> Any:
    if not raw:
        return None
    low = raw.strip().lower()
    if low in {"nominal", "ordinal", "interval", "ratio", "continuous", "discrete"}:
        return low
    return None


def codebook_metadata_to_ir(
    meta: CodebookMetadata,
    *,
    source_spec: str = "nada",
    source_version: str = "5.0",
) -> FairMetadataIR:
    """Convert canonical ``CodebookMetadata`` into ``FairMetadataIR``."""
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
    tables = [TableStructure(id=f.id, name=f.name, description=f.description, file_id=f.id) for f in files]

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
                    CodeCategory(
                        value=str(c.value),
                        label=c.label,
                        is_missing=bool(c.is_missing),
                        frequency=int(c.frequency) if c.frequency is not None else None,
                    )
                    for c in v.categories
                ],
            )
        ss = v.summary_stats or {}
        min_v = ss.get("min")
        max_v = ss.get("max")
        mean_v = ss.get("mean")
        stdev_v = ss.get("stdev")
        valid_v = ss.get("vald") or ss.get("valid")
        missing_v = ss.get("invd") or ss.get("missing")

        v_stats = None
        if any(x is not None for x in (min_v, max_v, mean_v, stdev_v, valid_v, missing_v)):
            v_stats = VariableStats(
                min_val=min_v,
                max_val=max_v,
                mean=float(mean_v) if mean_v is not None else None,
                stdev=float(stdev_v) if stdev_v is not None else None,
                valid_count=int(valid_v) if valid_v is not None else None,
                missing_count=int(missing_v) if missing_v is not None else None,
            )
        v_constraints = None
        if min_v is not None or max_v is not None:
            v_constraints = FieldConstraints(minimum=min_v, maximum=max_v)

        variables.append(
            VariableField(
                id=v.id,
                name=v.name,
                label=v.label,
                description=v.description,
                file_id=v.file_ids[0] if v.file_ids else (files[0].id if files else None),
                data_type=_map_ir_dtype(v.data_type),
                measurement_level=_map_ir_measurement(v.interval),
                codelist_id=cl_id,
                stats=v_stats,
                constraints=v_constraints,
                question_text=v.question_text,
            )
        )

    publishers = [
        Agent(
            name=p.name,
            agent_type="organization",
            role=p.role or "publisher",
            ror=p.ror,
            url=p.uri or meta.catalog_url,
        )
        for p in (list(meta.distributors) + list(meta.producers))
        if p.name
    ]
    if not publishers and meta.provider_org and meta.provider_org.name:
        publishers.append(
            Agent(
                name=meta.provider_org.name,
                agent_type="organization",
                role="publisher",
                ror=meta.provider_org.ror,
                url=meta.provider_org.uri or meta.catalog_url,
            )
        )
    elif not publishers and meta.catalog_name:
        publishers.append(Agent(name=meta.catalog_name, agent_type="organization", url=meta.catalog_url))

    creators = [
        Agent(
            name=a.name,
            agent_type="organization" if a.affiliation else "unknown",
            role=a.role or "creator",
            affiliation=a.affiliation,
            ror=a.ror,
            email=a.email,
            url=a.uri,
        )
        for a in meta.authors
        if a.name
    ]
    funders = [
        Agent(name=f.agency, agent_type="organization", role=f.role or "funder") for f in meta.funders if f.agency
    ]
    contacts = [Agent(name=c.name, role=c.role or "contact", email=c.email, url=c.uri) for c in meta.contacts if c.name]

    ext_resources = [
        IrExternalResource(
            title=r.title,
            resource_type=r.resource_type,
            url=r.url,
            media_type=r.media_type,
            description=r.description,
        )
        for r in meta.external_resources
        if r.title
    ]

    raw_access_cond = "; ".join(meta.access_conditions) if meta.access_conditions else None
    inferred_license = meta.license_url or meta.license
    if not inferred_license and raw_access_cond and raw_access_cond.startswith(("http://", "https://")):
        inferred_license = raw_access_cond

    return FairMetadataIR(
        identification=IdentificationFacet(
            id=meta.id or "dataset",
            doi=meta.doi,
            identifiers=[
                Identifier(value=i.value, scheme=i.agency, is_doi=i.is_doi) for i in meta.identifiers if i.value
            ],
            version=meta.version,
            landing_page=meta.landing_page,
        ),
        descriptive=DescriptiveFacet(
            title=meta.title or meta.id or "dataset",
            alt_titles=[meta.alternate_title] if meta.alternate_title else [],
            abstract=meta.abstract,
            keywords=[k.value for k in meta.keywords if k.value],
            themes=[t.value for t in meta.topics if t.value],
            languages=[meta.language] if meta.language else [],
        ),
        agents=AgentsFacet(
            creators=creators,
            publishers=publishers,
            funders=funders,
            contact_points=contacts,
        ),
        coverage=CoverageFacet(
            temporal=[
                IrTemporalRange(start=t.start, end=t.end, description=t.label)
                for t in meta.temporal_coverage
                if t.start or t.end or t.label
            ],
            spatial_names=[n.name for n in meta.nations if n.name] + list(meta.geog_cover),
            spatial_codes=[n.abbr for n in meta.nations if n.abbr],
            bboxes=[
                BoundingBox(west=b.west, east=b.east, south=b.south, north=b.north) for b in meta.geo_bounding_boxes
            ],
            universe="; ".join(meta.universe) if meta.universe else None,
            unit_of_analysis="; ".join(meta.analysis_units) if meta.analysis_units else None,
        ),
        access_and_rights=AccessAndRightsFacet(
            license=inferred_license,
            license_name=meta.license,
            access_rights=("; ".join(meta.restrictions) if meta.restrictions else None) or meta.data_access_type,
            access_conditions=raw_access_cond,
            citation=meta.citation,
        ),
        distributions=DistributionsFacet(files=files, external_resources=ext_resources),
        structure=StructureFacet(tables=tables, variables=variables),
        codelists=codelists,
        methodology=MethodologyFacet(
            sampling="; ".join(meta.sampling_procedure) if meta.sampling_procedure else None,
            collection_mode="; ".join(meta.collection_mode) if meta.collection_mode else None,
            weighting="; ".join(meta.weighting) if meta.weighting else None,
            data_collector=meta.data_collectors[0].name if meta.data_collectors else None,
        ),
        provenance=ProvenanceFacet(
            source_spec=source_spec,
            source_version=source_version,
            date_created=meta.date_created,
            date_modified=meta.date_modified,
            date_published=meta.date_published,
        ),
    )
