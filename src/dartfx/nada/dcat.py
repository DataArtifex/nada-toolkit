"""DCAT generator for IHSN NADA repositories and studies."""

from __future__ import annotations

from rdflib import Graph

from dartfx.crosswalk.writers._dcat_builder import DdiCodebookDcatConverter
from dartfx.dcat import DcatProfile, resolve_dcat_profile

from .nada import NadaServer
from .study import NadaStudy


class NadaDcatGenerator:
    """Generate W3C DCAT / DCAT-US / DCAT-AP / DCAT-AP HVD graphs for NADA catalogs and studies."""

    def __init__(
        self,
        server: NadaServer,
        studies: list[NadaStudy | str] | None = None,
        profile: DcatProfile | str = DcatProfile.US,
    ) -> None:
        self.server = server
        self.profile = resolve_dcat_profile(profile)
        self.studies: list[NadaStudy] = []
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

    def get_graph(self, profile: DcatProfile | str | None = None) -> Graph:
        active = resolve_dcat_profile(profile) if profile is not None else self.profile
        converter = DdiCodebookDcatConverter(profile=active)
        inst = self.server.installation

        publishers: list[str] = []
        if inst.custodian and inst.custodian.name:
            publishers.append(inst.custodian.name)
        elif inst.url:
            publishers.append(inst.url)

        spatial: list[str] = []
        if inst.country:
            spatial.append(inst.country)
        if inst.geocoverage:
            spatial.extend(inst.geocoverage.geonames or [])

        sources = [st.build_metadata() for st in self.studies]
        return converter.build_graph(
            sources=sources,
            profile=active,
            catalog_uri=inst.url or f"https://{inst.clean_hostname}",
            catalog_title=inst.name or inst.clean_hostname,
            catalog_publishers=publishers,
            catalog_spatial=spatial,
        )
