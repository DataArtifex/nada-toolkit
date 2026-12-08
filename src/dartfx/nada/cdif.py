"""CDIF 2.0 generator for IHSN NADA studies and catalog search results."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from rdflib import Graph

from dartfx.cdif import (
    CDIF_CORE_PROFILE_URI,
    CDIF_DISCOVERY_PROFILE_URI,
    CdifBaseModel,
    CdifDataDescriptionDataset,
    CdifDiscoveryDataset,
    serialize_cdif,
    to_jsonld,
    to_rdf_graph,
    typed_model,
)
from dartfx.cdif.models.common import (
    CatalogRecord,
    DataCatalog,
    DataDownload,
    DefinedTerm,
    Identifier,
    ObjectReference,
    Organization,
    Place,
)
from dartfx.crosswalk.writers import DdiCodebookCdifConverter

from .nada import NadaServer
from .study import NadaStudy


class NadaCdifGenerator:
    """Generate CDIF 2.0 Discovery and Data Description metadata for NADA studies and search results."""

    def __init__(
        self,
        server: NadaServer,
        studies: list[NadaStudy | str] | None = None,
    ) -> None:
        self.server = server
        self.studies: list[NadaStudy] = []
        self._converter = DdiCodebookCdifConverter()
        self.last_allocation_stats: dict[str, Any] = {}
        if studies:
            self.add_studies(studies)

    def add_study(self, study: NadaStudy | str) -> None:
        self.add_studies([study])

    def add_studies(self, studies: list[NadaStudy | str]) -> None:
        for item in studies:
            if isinstance(item, NadaStudy):
                self.studies.append(item)
            elif isinstance(item, str):
                self.studies.append(NadaStudy(server=self.server, idno=item))
            else:
                raise ValueError(f"Unexpected study type: {type(item)}")

    def build_discovery(
        self,
        study: NadaStudy,
        include_variables: bool = True,
        files: list[str] | None = None,
        max_variables: int | None = None,
    ) -> CdifDiscoveryDataset:
        meta = study.build_metadata()
        model = self._converter.build_discovery(
            meta,
            include_variables=include_variables,
            files=files,
            max_variables=max_variables,
        )
        self.last_allocation_stats = self._converter.last_allocation_stats
        return model

    def build_data_description(
        self,
        study: NadaStudy,
        include_stats: bool = True,
        include_codes: bool = False,
        max_codes: int = 20,
        files: list[str] | None = None,
        max_variables: int | None = None,
    ) -> CdifDataDescriptionDataset:
        meta = study.build_metadata()
        model = self._converter.build_data_description(
            meta,
            include_stats=include_stats,
            include_codes=include_codes,
            max_codes=max_codes,
            files=files,
            max_variables=max_variables,
        )
        self.last_allocation_stats = self._converter.last_allocation_stats
        return model

    def build_combined(
        self,
        study: NadaStudy,
        include_variables: bool = True,
        include_stats: bool = True,
        include_codes: bool = False,
        max_codes: int = 20,
        files: list[str] | None = None,
        max_variables: int | None = None,
    ) -> CdifDiscoveryDataset | CdifDataDescriptionDataset:
        meta = study.build_metadata()
        model = self._converter.build_combined(
            meta,
            include_variables=include_variables,
            include_stats=include_stats,
            include_codes=include_codes,
            max_codes=max_codes,
            files=files,
            max_variables=max_variables,
        )
        self.last_allocation_stats = self._converter.last_allocation_stats
        return model

    def build_from_search_result(self, row: dict[str, Any]) -> CdifDiscoveryDataset:
        """Map a single NADA ``/api/catalog/search`` row into a ``CdifDiscoveryDataset``."""
        inst = self.server.installation
        idno = str(row.get("idno") or row.get("id") or "")
        numeric_id = row.get("id")
        landing_page = str(row.get("url") or self.server.get_study_url(idno, numeric_id=numeric_id))
        title = str(row.get("title") or idno or "Untitled NADA Study")
        date_modified = str(row.get("changed") or row.get("created") or datetime.now(UTC).isoformat())
        date_published = str(row["created"]) if row.get("created") else None

        cat_url = inst.url or f"https://{inst.clean_hostname}"
        cat_name = inst.name or inst.clean_hostname
        if inst.custodian and inst.custodian.name:
            ror_id = f"https://ror.org/{inst.custodian.ror}" if inst.custodian.ror else None
            provider_org = typed_model(
                Organization(
                    id=ror_id or inst.custodian.url or cat_url,
                    name=inst.custodian.name,
                    identifier=ror_id,
                    same_as=inst.custodian.url,
                )
            )
        else:
            provider_org = typed_model(Organization(id=cat_url, name=cat_name, same_as=cat_url))

        publishers: list[Organization] = []
        if auth_ent := row.get("authoring_entity"):
            publishers.append(typed_model(Organization(name=str(auth_ent))))
        else:
            publishers.append(provider_org)

        places: list[Place] = []
        if nation := row.get("nation"):
            places.append(typed_model(Place(name=str(nation))))

        temporal: list[str] | None = None
        ys = row.get("year_start")
        ye = row.get("year_end")
        if ys and ye:
            temporal = [str(ys) if str(ys) == str(ye) else f"{ys}/{ye}"]
        elif ys or ye:
            temporal = [str(ys or ye)]

        kw_items: list[DefinedTerm | str] = []
        if res_type := row.get("type"):
            kw_items.append(typed_model(DefinedTerm(name=str(res_type))))
        if repo_id := row.get("repositoryid"):
            kw_items.append(str(repo_id))

        access_type = row.get("data_access_type")
        access_note = f"Access type: {access_type}" if access_type else f"Access governed by {cat_url}"

        downloads: list[DataDownload] = [
            typed_model(
                DataDownload(
                    name=f"{title} (NADA Metadata JSON)",
                    content_url=f"{self.server.url}/{self.server.api_base_path}/catalog/json/{idno}",
                    encoding_format=["application/json"],
                )
            )
        ]
        if row.get("type") in (None, "survey"):
            downloads.append(
                typed_model(
                    DataDownload(
                        name=f"{title} (DDI-Codebook XML)",
                        content_url=f"{self.server.url}/{self.server.api_base_path}/catalog/ddi/{idno}",
                        encoding_format=["application/xml"],
                    )
                )
            )

        data_catalog = typed_model(DataCatalog(id=cat_url, name=cat_name, url=cat_url))
        subject_of = typed_model(
            CatalogRecord(
                id=f"{landing_page}#metadata",
                additional_type=[ObjectReference(id="dcat:CatalogRecord")],
                about=ObjectReference(id=landing_page),
                conforms_to=[
                    ObjectReference(id=CDIF_CORE_PROFILE_URI),
                    ObjectReference(id=CDIF_DISCOVERY_PROFILE_URI),
                ],
                included_in_data_catalog=[data_catalog],
                sd_date_published=date_modified,
            )
        )

        model = CdifDiscoveryDataset(
            id=landing_page,
            name=title,
            identifier=typed_model(Identifier(property_id="nada:idno", value=idno, url=landing_page)),
            date_modified=date_modified,
            date_published=date_published,
            conditions_of_access=access_note,
            url=landing_page,
            distribution=downloads or None,
            keywords=kw_items or None,
            publisher=publishers,
            provider=[provider_org],
            spatial_coverage=places or None,
            temporal_coverage=temporal,
            subject_of=subject_of,
            jsonld_context=CdifDiscoveryDataset.default_jsonld_context(),
        )
        model.validate_conformance(strict=True)
        return model

    def build_from_search_results(self, results_data: dict[str, Any]) -> list[CdifDiscoveryDataset]:
        """Map a NADA ``/api/catalog/search`` response dictionary into ``CdifDiscoveryDataset`` models."""
        result_block = results_data.get("result") if isinstance(results_data, dict) else None
        rows = (
            result_block.get("rows")
            if isinstance(result_block, dict)
            else (results_data.get("rows") if isinstance(results_data, dict) else None)
        ) or []
        return [self.build_from_search_result(row) for row in rows if isinstance(row, dict)]

    def to_jsonld(self, models: CdifBaseModel | Sequence[CdifBaseModel], indent: int = 2) -> str:
        return to_jsonld(models, indent=indent)

    def to_rdf_graph(self, models: CdifBaseModel | Sequence[CdifBaseModel]) -> Graph:
        return to_rdf_graph(models)

    def serialize(
        self, models: CdifBaseModel | Sequence[CdifBaseModel], flavor: str = "json-ld", indent: int = 2
    ) -> str:
        return serialize_cdif(models, flavor=flavor, indent=indent)
