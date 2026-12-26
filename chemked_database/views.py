"""
ChemKED Database Views

Views for browsing and exploring experimental combustion data.
Designed for combustion research community and scientists.
"""

import copy
import html as html_mod
import os
import re
import tempfile
import logging
import json
import uuid
import yaml
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator, PageNotAnInteger, EmptyPage
from django.db.models import Count, Avg, Min, Max, Prefetch, Q
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import TemplateView, DetailView, ListView, FormView
from django.views.generic.edit import CreateView
from django_filters.views import FilterView
from .github_pr_service import verify_orcid, OrcidVerificationError
import requests as http_requests

from .models import (
    CHEMKED_VERSION,
    ExperimentDataset,
    ExperimentDatapoint,
    CommonProperties,
    CompositionSpecies,
    DatasetReferenceAuthor,
    IgnitionDelayDatapoint,
    RCMData,
    SpeciationMeasurementDatapoint,
    Apparatus,
    ExperimentType,
    Submission,
)
from .filters import DatasetFilter, DatapointFilter
from . import previews, references
from database.services.literature_search import normalize_doi
from .speciation import (
    profile_chart_data,
    profile_uncertainty_block,
    speciation_conditions,
    stored_rows,
)
from .forms import (
    FileMetadataForm,
    FileAuthorFormSet,
    ReferenceForm,
    ReferenceAuthorFormSet,
    ExperimentForm,
    CommonPropertiesForm,
    IgnitionInfoForm,
    CompositionSpeciesFormSet,
    DatapointFormSet,
    IgnitionDelayFormSet,
    LaminarBurningVelocityFormSet,
    ChemKEDUploadForm,
    ExportOptionsForm,
)

logger = logging.getLogger(__name__)


def _unwrap_equiv(value):
    """Unwrap equivalence-ratio from list to scalar float.

    PyKED normalizes scalar equivalence-ratio values to single-element
    lists for schema validation.  The database expects a plain float.
    """
    if isinstance(value, list):
        return value[0] if value else None
    return value


# Normalise shorthand ignition-target labels to canonical choices.
_IGNITION_TARGET_ALIASES = {
    'p': 'pressure',
    'p;': 'pressure',
    't': 'temperature',
}


def _normalize_ignition_target(value):
    """Map shorthand target strings ('P', 'T', 'p;') to canonical names."""
    if not value:
        return value
    return _IGNITION_TARGET_ALIASES.get(value.lower().strip(), value)


def verify_orcid_view(request):
    """AJAX endpoint that verifies an ORCID via the public ORCID API.

    GET /chemked/verify-orcid/?orcid=0000-0000-0000-000X
    Returns JSON: {verified, name, orcid, error}
    """

    orcid = request.GET.get('orcid', '').strip()
    if not orcid:
        return JsonResponse({'verified': False, 'error': 'No ORCID provided.'}, status=400)

    try:
        result = verify_orcid(orcid)
        return JsonResponse(result)
    except OrcidVerificationError as exc:
        return JsonResponse({'verified': False, 'orcid': orcid, 'error': str(exc)})


def verify_github_username_view(request):
    """AJAX endpoint that checks whether a GitHub username exists.

    GET /chemked/verify-github/?username=octocat
    Returns JSON: {valid, username, name, avatar_url, error}
    """

    username = request.GET.get('username', '').strip().lstrip('@')
    if not username:
        return JsonResponse({'valid': False, 'error': 'No username provided.'}, status=400)

    # Basic format check – GitHub usernames: alphanumeric + hyphens, 1-39 chars
    if not re.match(r'^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,37}[a-zA-Z0-9])?$', username):
        return JsonResponse({
            'valid': False,
            'username': username,
            'error': 'Invalid GitHub username format.',
        })

    try:
        resp = http_requests.get(
            f'https://api.github.com/users/{username}',
            headers={'Accept': 'application/vnd.github.v3+json'},
            timeout=8,
        )
        if resp.status_code == 200:
            data = resp.json()
            return JsonResponse({
                'valid': True,
                'username': data.get('login', username),
                'name': data.get('name') or data.get('login', username),
                'avatar_url': data.get('avatar_url', ''),
            })
        elif resp.status_code == 404:
            return JsonResponse({
                'valid': False,
                'username': username,
                'error': f'GitHub user "{username}" not found.',
            })
        else:
            return JsonResponse({
                'valid': False,
                'username': username,
                'error': 'Could not verify (GitHub API returned %d).' % resp.status_code,
            })
    except http_requests.RequestException:
        return JsonResponse({
            'valid': False,
            'username': username,
            'error': 'Could not reach GitHub API.',
        })


class ChemKEDHomeView(TemplateView):
    """
    ChemKED database home page with overview statistics.
    """
    template_name = "chemked_database/home.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Overall statistics
        context["dataset_count"] = ExperimentDataset.objects.count()
        context["datapoint_count"] = ExperimentDatapoint.objects.count()
        context["species_count"] = CompositionSpecies.objects.values("species_name").distinct().count()

        # Experiment type breakdown
        context["experiment_types"] = (
            ExperimentDataset.objects
            .values("experiment_type")
            .annotate(count=Count("id"))
            .order_by("-count")
        )

        # Apparatus breakdown
        context["apparatus_types"] = (
            ExperimentDataset.objects
            .filter(apparatus__isnull=False)
            .values("apparatus__kind")
            .annotate(count=Count("id"))
            .order_by("-count")
        )

        # Temperature and pressure ranges
        temp_stats = ExperimentDatapoint.objects.aggregate(
            min_temp=Min("temperature"),
            max_temp=Max("temperature"),
            avg_temp=Avg("temperature"),
        )
        context["temp_stats"] = temp_stats

        pressure_stats = ExperimentDatapoint.objects.aggregate(
            min_pressure=Min("pressure"),
            max_pressure=Max("pressure"),
        )
        context["pressure_stats"] = pressure_stats

        # Recent datasets
        context["recent_datasets"] = ExperimentDataset.objects.order_by("-created_at")[:5]

        # Top fuels (species appearing most frequently)
        context["top_fuels"] = (
            CompositionSpecies.objects
            .filter(composition__isnull=False)  # not species measured in a profile
            .exclude(species_name__in=["O2", "N2", "Ar", "He", "CO2", "H2O"])
            .values("species_name")
            .annotate(count=Count("id"))
            .order_by("-count")[:10]
        )

        return context


class DatasetListView(FilterView):
    """
    Filterable list of ChemKED datasets.
    """
    model = ExperimentDataset
    filterset_class = DatasetFilter
    template_name = "chemked_database/dataset_list.html"
    context_object_name = "datasets"
    paginate_by = 25

    def get_queryset(self):
        return (
            ExperimentDataset.objects
            .select_related("apparatus")
            # The first authors of each row, in one query for the page
            .prefetch_related(Prefetch(
                "datasetreferenceauthor_set",
                queryset=DatasetReferenceAuthor.objects.select_related("author").order_by("position", "id"),
            ))
            .annotate(datapoint_count=Count("datapoints", distinct=True))
            .order_by("-reference_year", "chemked_file_path")
        )

    def get_template_names(self):
        # Return partial template for AJAX requests
        if self.request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return ["chemked_database/partials/dataset_table.html"]
        return [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # The reference authors and publication page of each row, from the prefetched authors
        for dataset in context["datasets"]:
            dataset.reference_names = [link.author.name for link in dataset.datasetreferenceauthor_set.all()]
            dataset.publication = references.publication_of(dataset, dataset.reference_names)
        context["query"] = self.request.GET.get("q", "").strip()
        return context


class DatasetDetailView(DetailView):
    """
    Detailed view of a single ChemKED dataset.
    """
    model = ExperimentDataset
    template_name = "chemked_database/dataset_detail.html"
    context_object_name = "dataset"

    def get_queryset(self):
        return (
            ExperimentDataset.objects
            .select_related("apparatus", "common_properties", "common_properties__composition")
            .prefetch_related(
                "file_authors",
                "reference_authors",
                "datapoints",
                "datapoints__ignition_delay",
                "datapoints__temperature_quantity",
                "datapoints__pressure_quantity",
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        dataset = self.object

        # Paginate datapoints; a speciation measurement keeps file order, as a temperature
        # sweep has no datapoint temperature
        speciation = dataset.experiment_type == ExperimentType.SPECIATION_MEASUREMENT
        context["speciation"] = speciation
        datapoints = dataset.datapoints.select_related(
            "ignition_delay",
            "composition",
            "temperature_quantity",
            "pressure_quantity",
            "speciation_measurement",
        )
        if speciation:
            datapoints = datapoints.prefetch_related(
                "speciation_measurement__independent_variables",
                "speciation_measurement__concentration_profiles__species",
                "speciation_measurement__auxiliary_profiles",
            ).order_by("pk")
        else:
            datapoints = datapoints.order_by("temperature")

        page = self.request.GET.get("page", 1)
        paginator = Paginator(datapoints, 25)
        try:
            context["datapoints"] = paginator.page(page)
        except PageNotAnInteger:
            context["datapoints"] = paginator.page(1)
        except EmptyPage:
            context["datapoints"] = paginator.page(paginator.num_pages)

        # Common composition species
        if hasattr(dataset, "common_properties") and dataset.common_properties:
            common_props = dataset.common_properties
            context["common_properties"] = common_props
            if common_props.composition:
                context["common_species"] = common_props.composition.species.all()
            context["common_conditions"] = [
                {"key": key, "quantity": getattr(common_props, field)}
                for key, field in CommonProperties.CHEMKED_QUANTITIES
                if getattr(common_props, field)
            ]

        # Profiles of the first speciation datapoint
        first = datapoints.first() if speciation else None
        measurement = getattr(first, "speciation_measurement", None)
        if measurement:
            context["chart_datapoint"] = first
            context["profile_chart"] = profile_chart_data(
                list(measurement.independent_variables.all()),
                list(measurement.concentration_profiles.all()),
                list(measurement.auxiliary_profiles.all()),
            )

        # Temperature and pressure ranges for this dataset
        context["temp_range"] = datapoints.aggregate(
            min_temp=Min("temperature"),
            max_temp=Max("temperature"),
        )
        context["pressure_range"] = datapoints.aggregate(
            min_pressure=Min("pressure"),
            max_pressure=Max("pressure"),
        )

        # Ignition delay range (if applicable)
        if dataset.experiment_type == ExperimentType.IGNITION_DELAY:
            ignition_stats = (
                IgnitionDelayDatapoint.objects
                .filter(datapoint__dataset=dataset, ignition_delay__isnull=False)
                .aggregate(
                    min_delay=Min("ignition_delay"),
                    max_delay=Max("ignition_delay"),
                )
            )
            context["ignition_stats"] = ignition_stats

        # Check if any datapoints have per-datapoint species composition data
        # (common for JSR, concentration profiles, etc.)
        context["has_species_data"] = datapoints.filter(
            composition__isnull=False
        ).exists()

        # The page of the publication, with the other datasets from it
        publication = references.publication_of(dataset)
        context["publication"] = publication
        context["publication_count"] = publication_datasets(publication).count()

        return context


def publication_datasets(publication):
    """The datasets of a Publication: those with its DOI, or the citation datasets it was grouped from."""
    if publication.doi:
        return references.datasets_of_doi(publication.doi)
    return references.datasets_of_citation(publication.year, publication.slug) or ExperimentDataset.objects.none()


class DatasetPreviewView(DetailView):
    """What a dataset contains, for the preview panel of the list and search pages: apparatus,
    conditions, mixture, reference and the start of its ChemKED YAML. A request from the panel
    (X-Requested-With) gets the panel's HTML alone; a link opened in a tab gets a page."""
    model = ExperimentDataset
    context_object_name = "dataset"

    def get_queryset(self):
        # The mixture and its thermo are read once, for the panel and the YAML
        return ExperimentDataset.objects.select_related(
            "apparatus", "common_properties", "common_properties__composition",
        ).prefetch_related("common_properties__composition__species__thermo_data")

    def get_template_names(self):
        if self.request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return ["chemked_database/partials/dataset_preview.html"]
        return ["chemked_database/dataset_preview_page.html"]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        dataset = self.object
        context["conditions"] = previews.conditions(dataset)
        context["ignition_delays"] = previews.ignition_delays(dataset)
        common = getattr(dataset, "common_properties", None)
        context["mixture"] = list(common.composition.species.all()) if common and common.composition else []
        context["authors"] = [author.name for author in dataset.ordered_reference_authors()]
        context["publication"] = references.publication_of(dataset, authors=context["authors"])
        context["yaml"] = previews.yaml_excerpt(dataset, context["conditions"]["count"])
        return context


class PublicationListView(TemplateView):
    """The publications that the experimental datasets come from, newest first, with a search
    by author, DOI, journal or year."""
    template_name = "chemked_database/publication_list.html"
    paginate_by = 25

    # The filter column of the Figma "Experimental datasets" frame (182:4405), for publications
    FILTERS = ("experiment_type", "year_min", "year_max", "author", "doi", "publication")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = self.request.GET
        query = params.get("q", "").strip()
        filters = {name: params.get(name, "").strip() for name in self.FILTERS}
        datasets = references.filter_datasets(
            ExperimentDataset.objects.all(), q=query, author=filters["author"], doi=filters["doi"],
            publication=filters["publication"])
        if filters["experiment_type"] in ExperimentType.values:
            datasets = datasets.filter(experiment_type=filters["experiment_type"])
        for name, lookup in (("year_min", "reference_year__gte"), ("year_max", "reference_year__lte")):
            if filters[name].isdigit():
                datasets = datasets.filter(**{lookup: int(filters[name])})
        publications = references.group_publications(datasets)
        page = Paginator(publications, self.paginate_by).get_page(params.get("page"))
        references.fill_authors(page.object_list)
        context.update({
            "query": query,
            "filters": filters,
            "filtered": any(filters.values()) or bool(query),
            "experiment_types": ExperimentType.choices,
            "page_obj": page,
            "publications": page.object_list,
            "dataset_total": sum(len(p.dataset_ids) for p in publications),
        })
        return context


class PublicationDetailView(TemplateView):
    """One publication of experiments and its datasets: keyed on the DOI of the reference, or on
    the year and citation of a reference with no DOI. A kinetic-model source with the same DOI
    links here, and this page links to it."""
    template_name = "chemked_database/publication_detail.html"

    def get_datasets(self):
        doi = self.kwargs.get("doi")
        if doi is not None:
            self.doi = normalize_doi(doi)
            if not self.doi:
                raise Http404("Not a DOI")
            if self.doi != doi:
                # One address for each publication: the bare DOI in lower case
                self.redirect_to = reverse("chemked_database:publication-doi", kwargs={"doi": self.doi})
            return references.datasets_of_doi(self.doi)
        self.doi = ""
        return references.datasets_of_citation(self.kwargs["year"], self.kwargs["slug"])

    def get(self, request, *args, **kwargs):
        self.redirect_to = None
        datasets = self.get_datasets()
        if self.redirect_to:
            return redirect(self.redirect_to, permanent=True)
        if datasets is None or not datasets.exists():
            raise Http404("No dataset comes from this publication")
        self.datasets = datasets
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        datasets = (self.datasets.select_related("apparatus")
                    .annotate(datapoint_count=Count("datapoints", distinct=True))
                    .order_by("chemked_file_path"))
        rows = list(datasets)
        first = min(rows, key=lambda dataset: dataset.pk)
        publication = references.publication_of(first)
        publication.dataset_ids = [dataset.pk for dataset in rows]
        for dataset in rows:
            if dataset.experiment_type not in publication.experiment_types:
                publication.experiment_types.append(dataset.experiment_type)
        sources = previews_sources(references.sources_of(publication.doi, self.datasets))
        context.update({
            "publication": publication,
            "datasets": rows,
            "datapoint_total": sum(dataset.datapoint_count for dataset in rows),
            "ranges": references.condition_ranges(self.datasets),
            "sources": sources,
            "model_total": sum(len(source.kineticmodel_set.all()) for source in sources),
            "apparatus": sorted({str(dataset.apparatus) for dataset in rows if dataset.apparatus}),
            "detail": next((d.reference_detail for d in rows if d.reference_detail
                            and not d.reference_detail.lower().startswith("converted from")), ""),
        })
        return context


def previews_sources(sources):
    """The kinetic-model sources of a publication with their models, for the publication page."""
    from database.services.previews import with_counts
    from database.models import KineticModel

    return list(sources.prefetch_related(
        Prefetch("kineticmodel_set", queryset=with_counts(KineticModel.objects.order_by("model_name")))))


class DatapointDetailView(DetailView):
    """
    Detailed view of a single experimental datapoint.
    """
    model = ExperimentDatapoint
    template_name = "chemked_database/datapoint_detail.html"
    context_object_name = "datapoint"

    def get_queryset(self):
        return (
            ExperimentDatapoint.objects
            .select_related(
                "dataset",
                "dataset__apparatus",
                "composition",
                "temperature_quantity",
                "pressure_quantity",
            )
            .prefetch_related(
                "time_histories",
                "composition__species",
                "composition__species__thermo_data",
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        datapoint = self.object

        # Get composition species
        composition = datapoint.get_composition()
        if composition:
            context["composition"] = composition
            context["species_list"] = composition.species.select_related("thermo_data").all()

        # Get experiment-type extension
        if hasattr(datapoint, "ignition_delay"):
            context["ignition_delay"] = datapoint.ignition_delay
        if hasattr(datapoint, "laminar_burning_velocity_measurement"):
            context["laminar_burning_velocity_measurement"] = datapoint.laminar_burning_velocity_measurement
        if hasattr(datapoint, "speciation_measurement"):
            measurement = datapoint.speciation_measurement
            context["speciation_measurement"] = measurement
            context["independent_variables"] = list(measurement.independent_variables.all())
            context["concentration_profiles"] = list(
                measurement.concentration_profiles.select_related("species")
            )
            context["auxiliary_profiles"] = list(measurement.auxiliary_profiles.all())
            context["speciation_conditions"] = speciation_conditions(measurement)
            context["profile_chart"] = profile_chart_data(
                context["independent_variables"],
                context["concentration_profiles"],
                context["auxiliary_profiles"],
            )

        # RCM data
        if hasattr(datapoint, "rcm_data"):
            context["rcm_data"] = datapoint.rcm_data

        # Time histories
        context["time_histories"] = datapoint.time_histories.all()

        # Volume history
        if hasattr(datapoint, "volume_history"):
            context["volume_history"] = datapoint.volume_history

        return context


class SpeciesSearchView(ListView):
    """
    Search for species across all ChemKED compositions.
    """
    model = CompositionSpecies
    template_name = "chemked_database/species_search.html"
    context_object_name = "species_list"
    paginate_by = 50

    def get_queryset(self):
        queryset = (
            CompositionSpecies.objects
            .values("species_name", "inchi", "smiles")
            .annotate(occurrence_count=Count("id"))
            .order_by("-occurrence_count")
        )

        q = self.request.GET.get("q", "").strip()
        if q:
            queryset = queryset.filter(
                Q(species_name__icontains=q) |
                Q(inchi__icontains=q) |
                Q(smiles__icontains=q)
            )

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "")
        return context


class SpeciesDatapointsView(ListView):
    """
    Detailed view of a species with all its attributes and related datapoints.
    """
    model = ExperimentDatapoint
    template_name = "chemked_database/species_datapoints.html"
    context_object_name = "datapoints"
    paginate_by = 25

    def get_queryset(self):
        species_name = self.kwargs.get("species_name", "")
        return (
            ExperimentDatapoint.objects
            .filter(
                Q(composition__species__species_name=species_name) |
                Q(dataset__common_properties__composition__species__species_name=species_name) |
                Q(speciation_measurement__concentration_profiles__species__species_name=species_name)
            )
            .select_related("dataset", "ignition_delay", "temperature_quantity", "pressure_quantity")
            .distinct()
            .order_by("temperature")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        species_name = self.kwargs.get("species_name", "")
        context["species_name"] = species_name

        # Get species info from the first occurrence with complete data
        species_instance = (
            CompositionSpecies.objects
            .filter(species_name=species_name)
            .select_related("thermo_data", "database_species")
            .order_by("-inchi", "-smiles", "-atomic_composition")  # Prefer ones with identifiers
            .first()
        )
        context["species_info"] = species_instance

        # Get thermo data if available
        if species_instance:
            try:
                context["thermo_data"] = species_instance.thermo_data
            except CompositionSpecies.thermo_data.RelatedObjectDoesNotExist:
                context["thermo_data"] = None

            # Link to database Species if matched
            context["database_species"] = species_instance.database_species

        # Aggregate species statistics across all occurrences
        species_stats = (
            CompositionSpecies.objects
            .filter(species_name=species_name)
            .aggregate(
                occurrence_count=Count("id"),
                dataset_count=Count("composition__datapoints__dataset", distinct=True),
                avg_amount=Avg("amount"),
                min_amount=Min("amount"),
                max_amount=Max("amount"),
            )
        )
        context["species_stats"] = species_stats

        # Get all unique identifiers for this species
        identifiers = (
            CompositionSpecies.objects
            .filter(species_name=species_name)
            .filter(Q(inchi__gt="") | Q(smiles__gt=""))
            .values("inchi", "smiles")
            .distinct()
        )
        seen_identifiers = set()
        unique_identifiers = []
        for item in identifiers:
            inchi = (item.get("inchi") or "").strip()
            smiles = (item.get("smiles") or "").strip()
            key = (inchi, smiles)
            if key in seen_identifiers:
                continue
            seen_identifiers.add(key)
            unique_identifiers.append({"inchi": inchi, "smiles": smiles})
        context["all_identifiers"] = unique_identifiers

        primary_inchi = (species_instance.inchi or "").strip() if species_instance else ""
        primary_smiles = (species_instance.smiles or "").strip() if species_instance else ""
        primary_key = (primary_inchi, primary_smiles)
        alternative_identifiers = [
            ident for ident in unique_identifiers
            if (ident["inchi"], ident["smiles"]) != primary_key
        ]
        context["alternative_identifiers"] = alternative_identifiers

        # Temperature/pressure range for this species
        datapoints = self.get_queryset()
        context["temp_range"] = datapoints.aggregate(
            min_temp=Min("temperature"),
            max_temp=Max("temperature"),
        )
        context["pressure_range"] = datapoints.aggregate(
            min_pressure=Min("pressure"),
            max_pressure=Max("pressure"),
        )

        # Experiment type breakdown for this species
        context["experiment_types"] = (
            datapoints
            .values("dataset__experiment_type")
            .annotate(count=Count("id"))
            .order_by("-count")
        )

        return context


class ApparatusListView(ListView):
    """
    List of apparatus with associated datasets.
    """
    model = Apparatus
    template_name = "chemked_database/apparatus_list.html"
    context_object_name = "apparatus_list"

    def get_queryset(self):
        return (
            Apparatus.objects
            .annotate(dataset_count=Count("datasets"))
            .order_by("-dataset_count")
        )


# =============================================================================
# Dataset Creation Views (Multi-Step Wizard)
# =============================================================================

class DatasetCreateWizardView(TemplateView):
    """
    Multi-step wizard for creating a new ChemKED dataset.
    Similar to ChemKED-gui with tabs for different sections.
    """
    template_name = "chemked_database/dataset_create.html"
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        
        # Initialize all forms with session data or empty
        session_data = self.request.session.get('chemked_wizard', {})
        
        # File metadata forms
        context['file_metadata_form'] = FileMetadataForm(
            initial=session_data.get('file_metadata', {})
        )
        context['file_author_formset'] = FileAuthorFormSet(
            initial=session_data.get('file_authors', [{'name': '', 'orcid': ''}]),
            prefix='file_authors'
        )
        
        # Reference forms
        context['reference_form'] = ReferenceForm(
            initial=session_data.get('reference', {})
        )
        context['reference_author_formset'] = ReferenceAuthorFormSet(
            initial=session_data.get('reference_authors', [{'name': '', 'orcid': ''}]),
            prefix='ref_authors'
        )
        
        # Experiment & apparatus form
        context['experiment_form'] = ExperimentForm(
            initial=session_data.get('experiment', {})
        )
        
        # Common properties
        context['common_properties_form'] = CommonPropertiesForm(
            initial=session_data.get('common_properties', {})
        )
        context['ignition_info_form'] = IgnitionInfoForm(
            initial=session_data.get('ignition_info', {})
        )
        context['composition_species_formset'] = CompositionSpeciesFormSet(
            initial=session_data.get('composition_species', []),
            prefix='species'
        )
        
        # Datapoints
        context['datapoint_formset'] = DatapointFormSet(
            initial=session_data.get('datapoints', []),
            prefix='datapoints'
        )
        context['ignition_delay_formset'] = IgnitionDelayFormSet(
            initial=session_data.get('ignition_delays', []),
            prefix='ignition_delays'
        )
        context['lbv_formset'] = LaminarBurningVelocityFormSet(
            initial=session_data.get('lbv_data', []),
            prefix='lbv'
        )
        
        # Active tab (default to first)
        context['active_tab'] = self.request.GET.get('tab', 'metadata')
        
        return context
    
    def post(self, request, *args, **kwargs):
        """Handle form submissions - save to session and validate."""
        action = request.POST.get('action', 'save')
        
        # Parse all forms
        file_metadata_form = FileMetadataForm(request.POST)
        file_author_formset = FileAuthorFormSet(request.POST, prefix='file_authors')
        reference_form = ReferenceForm(request.POST)
        reference_author_formset = ReferenceAuthorFormSet(request.POST, prefix='ref_authors')
        experiment_form = ExperimentForm(request.POST)
        common_properties_form = CommonPropertiesForm(request.POST)
        ignition_info_form = IgnitionInfoForm(request.POST)
        composition_species_formset = CompositionSpeciesFormSet(request.POST, prefix='species')
        datapoint_formset = DatapointFormSet(request.POST, prefix='datapoints')
        ignition_delay_formset = IgnitionDelayFormSet(request.POST, prefix='ignition_delays')
        lbv_formset = LaminarBurningVelocityFormSet(request.POST, prefix='lbv')
        
        # Collect data into session
        wizard_data = {
            'file_metadata': file_metadata_form.data if file_metadata_form.is_valid() else {},
            'file_authors': [f.cleaned_data for f in file_author_formset if f.is_valid() and f.cleaned_data],
            'reference': reference_form.cleaned_data if reference_form.is_valid() else {},
            'reference_authors': [f.cleaned_data for f in reference_author_formset if f.is_valid() and f.cleaned_data],
            'experiment': experiment_form.cleaned_data if experiment_form.is_valid() else {},
            'common_properties': common_properties_form.cleaned_data if common_properties_form.is_valid() else {},
            'ignition_info': ignition_info_form.cleaned_data if ignition_info_form.is_valid() else {},
            'composition_species': [f.cleaned_data for f in composition_species_formset if f.is_valid() and f.cleaned_data],
            'datapoints': [f.cleaned_data for f in datapoint_formset if f.is_valid() and f.cleaned_data],
            'ignition_delays': [f.cleaned_data for f in ignition_delay_formset if f.is_valid() and f.cleaned_data],
            'lbv_data': [f.cleaned_data for f in lbv_formset if f.is_valid() and f.cleaned_data],
        }
        request.session['chemked_wizard'] = wizard_data
        
        if action == 'save_draft':
            messages.success(request, 'Draft saved to session.')
            return redirect(request.path)
        
        elif action == 'export_yaml':
            # Export as ChemKED YAML without saving to database
            return self._export_yaml(wizard_data)
        
        elif action == 'submit':
            # Validate all forms
            all_valid = all([
                file_metadata_form.is_valid(),
                file_author_formset.is_valid(),
                reference_form.is_valid(),
                reference_author_formset.is_valid(),
                experiment_form.is_valid(),
                common_properties_form.is_valid(),
                composition_species_formset.is_valid(),
                datapoint_formset.is_valid(),
            ])
            
            experiment_type = experiment_form.cleaned_data.get('experiment_type', '')
            if experiment_type == ExperimentType.IGNITION_DELAY:
                all_valid = all_valid and ignition_delay_formset.is_valid()
            elif experiment_type == ExperimentType.LAMINAR_BURNING_VELOCITY:
                all_valid = all_valid and lbv_formset.is_valid()
            
            if all_valid:
                from .github_pr_service import GitHubContributionError
                try:
                    submission = self._submit_for_review(wizard_data)
                    del request.session['chemked_wizard']
                    return redirect('chemked_database:submission-status', pk=submission.pk)
                except (ValueError, GitHubContributionError) as e:
                    messages.error(request, f'Not submitted: {e}')
                except Exception as e:
                    logger.exception("Error submitting dataset")
                    messages.error(request, f'Error submitting dataset: {e}')
            else:
                messages.error(request, 'Please correct the errors below.')
        
        # Re-render with errors
        context = self.get_context_data(**kwargs)
        context.update({
            'file_metadata_form': file_metadata_form,
            'file_author_formset': file_author_formset,
            'reference_form': reference_form,
            'reference_author_formset': reference_author_formset,
            'experiment_form': experiment_form,
            'common_properties_form': common_properties_form,
            'ignition_info_form': ignition_info_form,
            'composition_species_formset': composition_species_formset,
            'datapoint_formset': datapoint_formset,
            'ignition_delay_formset': ignition_delay_formset,
            'lbv_formset': lbv_formset,
        })
        return self.render_to_response(context)
    
    def _submit_for_review(self, data):
        """Open a pull request with the entered dataset; nothing is written to the database.

        The first file author named on the form is credited on the pull request.
        """
        from datetime import datetime
        from .chemked_adapter import ChemKEDDictAdapter

        chemked_dict = self._build_chemked_dict(data)
        check_chemked_dict(chemked_dict)
        authors = [a for a in data.get('file_authors', []) if a.get('name')]
        contributor = authors[0] if authors else {}
        adapter = ChemKEDDictAdapter(chemked_dict)
        stamp = datetime.now().strftime('%Y%m%d%H%M%S')
        name = DatasetUploadView()._generate_readable_name(
            adapter, f'entry_{stamp}', adapter.file_type
        ) + '.yaml'
        pr_result, submitted = submit_for_review(
            [(name, chemked_dict, None)], contributor.get('name', ''), contributor.get('orcid', ''),
        )
        messages.success(
            self.request,
            f'Submitted the dataset for review as pull request #{pr_result["pr_number"]}. '
            'It is added to the database when the pull request is merged.'
        )
        return Submission.objects.create(
            status=Submission.Status.PENDING,
            successful_imports=submitted,
            contributor_name=contributor.get('name', ''),
            contributor_orcid=contributor.get('orcid', ''),
            pr_url=pr_result.get('pr_url', ''),
            pr_number=pr_result.get('pr_number'),
            branch=pr_result.get('branch', ''),
        )

    def _export_yaml(self, data):
        """Generate ChemKED YAML from wizard data and return as file download."""
        try:
            from pyked import chemked
            
            # Build the ChemKED dictionary
            chemked_dict = self._build_chemked_dict(data)
            
            # Create ChemKED object and write to temp file
            with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False) as f:
                temp_path = f.name
            
            try:
                ck = chemked.ChemKED(dict_input=chemked_dict, skip_validation=False)
                ck.write_file(temp_path, overwrite=True)
                
                with open(temp_path, 'r') as f:
                    yaml_content = f.read()
                
                response = HttpResponse(yaml_content, content_type='application/x-yaml')
                response['Content-Disposition'] = 'attachment; filename="chemked_dataset.yaml"'
                return response
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
                    
        except ImportError:
            messages.error(self.request, 'PyKED is not installed. Cannot export YAML.')
            return redirect(self.request.path)
        except Exception as e:
            logger.exception("Error exporting YAML")
            messages.error(self.request, f'Error exporting YAML: {str(e)}')
            return redirect(self.request.path)
    
    def _build_chemked_dict(self, data):
        """Build a ChemKED dictionary from wizard data."""
        file_meta = data.get('file_metadata', {})
        ref_data = data.get('reference', {})
        exp_data = data.get('experiment', {})
        common_props = data.get('common_properties', {})
        ignition_info = data.get('ignition_info', {})
        species_data = data.get('composition_species', [])
        datapoints_data = data.get('datapoints', [])
        ignition_delays = data.get('ignition_delays', [])
        lbv_data = data.get('lbv_data', [])
        
        experiment_type = exp_data.get('experiment_type', 'ignition delay')
        
        def authors(entries):
            result = []
            for auth in entries:
                author_dict = {'name': auth.get('name', '')}
                if auth.get('orcid'):
                    author_dict['ORCID'] = auth['orcid']
                result.append(author_dict)
            return result

        def quantity(value, uncertainty=None, uncertainty_type=None):
            """A ChemKED value-unit list: the value with its units, then any uncertainty."""
            entry = [value]
            if uncertainty and uncertainty_type:
                entry.append({'uncertainty-type': uncertainty_type, 'uncertainty': uncertainty})
            return entry

        # Build composition
        composition = {
            'kind': common_props.get('composition_kind', 'mole fraction'),
            'species': []
        }
        for sp in species_data:
            species_entry = {
                'species-name': sp.get('species_name', ''),
                'amount': [float(sp.get('amount', 0))]
            }
            if sp.get('inchi'):
                species_entry['InChI'] = sp['inchi']
            composition['species'].append(species_entry)
        
        # Build ignition type (for ignition delay only)
        ignition_type = {}
        if ignition_info.get('ignition_target'):
            ignition_type['target'] = ignition_info['ignition_target']
        if ignition_info.get('ignition_type'):
            ignition_type['type'] = ignition_info['ignition_type']
        if ignition_type and ignition_info.get('ignition_amount') is not None:
            ignition_type['amount'] = ignition_info['ignition_amount']
        
        # Build common-properties
        common_properties_dict = {
            'composition': composition,
        }
        if ignition_type:
            common_properties_dict['ignition-type'] = ignition_type
        for field, key in (
            ('pressure', 'pressure'),
            ('temperature', 'temperature'),
            ('pressure_rise', 'pressure-rise'),
            ('equivalence_ratio', 'equivalence-ratio'),
            ('reactor_volume', 'reactor-volume'),
            ('residence_time', 'residence-time'),
            ('flow_rate', 'flow-rate'),
        ):
            if common_props.get(field):
                common_properties_dict[key] = quantity(common_props[field])
        
        # Build datapoints
        datapoints = []
        for idx, dp in enumerate(datapoints_data):
            dp_dict = {}
            
            if dp.get('temperature'):
                dp_dict['temperature'] = quantity(
                    dp['temperature'], dp.get('temperature_uncertainty'),
                    dp.get('temperature_uncertainty_type'),
                )
            if dp.get('pressure'):
                dp_dict['pressure'] = quantity(
                    dp['pressure'], dp.get('pressure_uncertainty'), dp.get('pressure_uncertainty_type'),
                )
            if dp.get('equivalence_ratio'):
                dp_dict['equivalence-ratio'] = quantity(dp['equivalence_ratio'])
            
            # Composition (reference to common)
            dp_dict['composition'] = composition
            
            # Experiment-type-specific fields
            if experiment_type == ExperimentType.IGNITION_DELAY:
                ign = ignition_delays[idx] if idx < len(ignition_delays) else {}
                # A datapoint gives its own ignition target and type where it differs
                point_ignition_type = dict(ignition_type)
                if ign.get('ignition_target_override'):
                    point_ignition_type['target'] = ign['ignition_target_override']
                if ign.get('ignition_type_override'):
                    point_ignition_type['type'] = ign['ignition_type_override']
                if point_ignition_type:
                    dp_dict['ignition-type'] = (
                        ignition_type if point_ignition_type == ignition_type else point_ignition_type
                    )
                if ign.get('ignition_delay'):
                    dp_dict['ignition-delay'] = quantity(
                        ign['ignition_delay'], ign.get('ignition_delay_uncertainty'),
                        ign.get('ignition_delay_uncertainty_type'),
                    )
            
            elif experiment_type == ExperimentType.LAMINAR_BURNING_VELOCITY and idx < len(lbv_data):
                lbv = lbv_data[idx]
                if lbv.get('laminar_burning_velocity'):
                    dp_dict['laminar-burning-velocity'] = quantity(
                        lbv['laminar_burning_velocity'],
                        lbv.get('laminar_burning_velocity_uncertainty'),
                        lbv.get('laminar_burning_velocity_uncertainty_type'),
                    )
            
            datapoints.append(dp_dict)
        
        # Build apparatus dict
        apparatus_dict = {
            'kind': exp_data.get('apparatus_kind', ''),
        }
        if exp_data.get('apparatus_institution'):
            apparatus_dict['institution'] = exp_data['apparatus_institution']
        if exp_data.get('apparatus_facility'):
            apparatus_dict['facility'] = exp_data['apparatus_facility']
        
        # The reference block; empty keys are left out (PyKED looks up even an empty DOI)
        reference = {'authors': authors(data.get('reference_authors', []))}
        for key in ('doi', 'journal', 'year', 'volume', 'pages', 'detail'):
            if ref_data.get(key) not in (None, ''):
                reference[key] = ref_data[key]

        chemked = {
            'file-version': int(file_meta.get('file_version') or 0),
            'chemked-version': file_meta.get('chemked_version') or CHEMKED_VERSION,
            'file-authors': authors(data.get('file_authors', [])),
            'reference': reference,
            'experiment-type': experiment_type,
            'apparatus': apparatus_dict,
            'common-properties': common_properties_dict,
            'datapoints': datapoints,
        }
        if exp_data.get('method'):
            chemked['method'] = exp_data['method']
        return chemked


def respecth_to_chemked_dict(path, original_filename='', file_author='', file_author_orcid=''):
    """ChemKED dict of a ReSpecTh XML file.

    Experiment files (ignition delay, burning velocity and the four ReSpecTh speciation types,
    which become one speciation measurement) are converted with PyKED's ReSpecTh_to_ChemKED.
    ReSpecTh's kdetermination and tdetermination files (rate coefficients, thermochemistry) have
    no ChemKED experiment type, so they raise ValueError.
    """
    import xml.etree.ElementTree as ET

    root_tag = ET.parse(path).getroot().tag
    if root_tag != 'experiment':
        raise ValueError(
            f'{original_filename or path} is a ReSpecTh {root_tag} file; ChemKED holds ignition '
            'delays, laminar burning velocities and speciation measurements only.'
        )
    from pyked.converters import ReSpecTh_to_ChemKED

    return ReSpecTh_to_ChemKED(
        path, file_author or '', file_author_orcid if file_author else '', validate=False
    )


class _ChemKEDDumper(yaml.Dumper):
    """YAML dumper of ChemKED-database files: insertion key order, indented block sequences."""

    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow=flow, indentless=False)


_ChemKEDDumper.add_representer(
    dict,
    lambda dumper, data: dumper.represent_mapping(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, data.items()
    ),
)


def format_chemked_yaml(chemked_dict):
    """Serialize a ChemKED property dict to YAML matching database conventions.

    Writes as ``yaml_dump`` of the former ``pyked.batch_convert`` did — the serializer that
    produced every file in ChemKED-database — so output is byte-identical. PyKED no longer
    ships batch_convert.
    """
    d = dict(chemked_dict)
    d.pop('file-type', None)          # internal-only key

    return '---\n' + yaml.dump(
        d, Dumper=_ChemKEDDumper, default_flow_style=False, allow_unicode=True
    ) + '...\n'


def check_chemked_dict(chemked_dict):
    """Validate a ChemKED dict with PyKED, as the pull request checks will.

    Raises ValueError with PyKED's message when the dict is not valid ChemKED.
    """
    from pyked.chemked import ChemKED

    try:
        ChemKED(dict_input=copy.deepcopy(chemked_dict))
    except Exception as exc:
        raise ValueError(f'Not valid ChemKED: {exc}') from exc


def submit_for_review(files, contributor_name, contributor_orcid, run_pyteck=False,
                      description='', github_username=''):
    """Open one pull request on the ChemKED database for the given files.

    Every route that enters experimental data (entry form, web upload, REST API)
    ends here. Nothing is written to the database: a dataset is loaded by the
    ingest after the pull request is merged (chemked-ingest workflow,
    sync_chemked), so every dataset has been reviewed.

    Args:
        files: list of (filename, chemked_dict, content). ``content`` is the
            file as uploaded (bytes), or None to write the dict as YAML with the
            contributor added to the file authors.
        contributor_name, contributor_orcid: attribution on the pull request.

    Returns:
        (pr_result, submitted): the pull request ('pr_url', 'pr_number',
        'branch') and one {'filename', 'repo_path', 'datapoints'} per file.

    Raises:
        ValueError: no contributor name or no valid ORCID iD.
        GitHubContributionError: GitHub is not configured, or the pull request
            could not be made.
    """
    from .github_pr_service import ORCID_PATTERN, GitHubPRService

    if not contributor_name:
        raise ValueError('Give your name: the pull request is attributed to you.')
    if not ORCID_PATTERN.match(contributor_orcid or ''):
        raise ValueError('Give your ORCID iD (0000-0000-0000-000X): the pull request is '
                         'attributed by ORCID.')

    gh = GitHubPRService(
        token=getattr(settings, 'GITHUB_TOKEN', ''),
        owner=getattr(settings, 'GITHUB_REPO_OWNER', ''),
        repo=getattr(settings, 'GITHUB_REPO_NAME', 'ChemKED-database'),
    )
    pr_files, submitted = [], []
    for filename, chemked_dict, content in files:
        if content is None:
            chemked_dict = copy.deepcopy(chemked_dict)
            authors = chemked_dict.get('file-authors') or []
            if not any(isinstance(a, dict) and a.get('name') == contributor_name for a in authors):
                authors.append({'name': contributor_name, 'ORCID': contributor_orcid})
            chemked_dict['file-authors'] = authors
            content = format_chemked_yaml(chemked_dict).encode('utf-8')
        yaml_name = Path(filename).stem + '.yaml'
        repo_path = gh.determine_repo_path(yaml_name, content)
        pr_files.append({'path': repo_path, 'content': content})
        submitted.append({
            'filename': filename,
            'repo_path': repo_path,
            'datapoints': len(chemked_dict.get('datapoints') or []),
        })

    pr_result = gh.contribute_files(
        files=pr_files,
        contributor_name=contributor_name,
        contributor_orcid=contributor_orcid,
        file_type='chemked',
        description=description,
        run_pyteck=run_pyteck,
        github_username=github_username,
        validation_passed=True,
    )
    return pr_result, submitted


def _sort_keys(obj):
    """Recursively sort dict keys so both sides of a diff share the same order."""
    if isinstance(obj, dict):
        return {k: _sort_keys(v) for k, v in sorted(obj.items())}
    elif isinstance(obj, list):
        return [_sort_keys(item) for item in obj]
    return obj


def _normalize_yaml(content):
    """Parse and re-serialize YAML to get consistent formatting for diffing.

    Dict keys are sorted so that key-order differences between files do not
    cause false diff lines.  Returns the normalized string, or the original
    content if parsing fails.
    """
    try:
        parsed = yaml.safe_load(content)
        if isinstance(parsed, dict):
            return format_chemked_yaml(_sort_keys(parsed))
    except Exception:
        pass
    return content


def _repo_folder(gh, filename, content, dup, allow_api=True):
    """Repository folder a contribution goes to, and why, for the upload preview.

    Returns {'dir': str, 'reason': str}, or None when it is not known (no local
    ChemKED-database clone and *allow_api* is False).
    """
    if dup:
        return {'dir': os.path.dirname(dup['path']), 'reason': 'The matching file is in this folder.'}
    suggestion = gh.suggest_folder(content)
    if suggestion is not None:
        return {'dir': suggestion.directory, 'reason': suggestion.reason}
    if not allow_api:
        return None
    return {'dir': os.path.dirname(gh.determine_repo_path(filename, content)), 'reason': ''}


def _compute_diff(existing_content, new_content, from_path, to_path, max_lines=None):
    """Compute a classified diff between two YAML strings.

    Both sides are normalized through ``format_chemked_yaml`` (with sorted
    keys) so that formatting-only differences are eliminated and only
    semantic changes appear in the diff.

    Uses ``SequenceMatcher(autojunk=False)`` so that frequently-repeated
    YAML lines (``species:``, ``amount:``, etc.) are not treated as junk
    and incorrectly shown as changed.

    Returns ``(classified, truncated, total_lines)`` where *classified* is a
    list of ``{'text': str, 'kind': str}`` dicts, *truncated* indicates
    whether the list was capped, and *total_lines* is the count before
    truncation.
    """
    from difflib import SequenceMatcher

    norm_existing = _normalize_yaml(existing_content)
    norm_new = _normalize_yaml(new_content)

    old_lines = norm_existing.splitlines()
    new_lines = norm_new.splitlines()

    sm = SequenceMatcher(None, old_lines, new_lines, autojunk=False)

    classified = [
        {'text': f'--- {from_path}', 'kind': 'header'},
        {'text': f'+++ {to_path}', 'kind': 'header'},
    ]
    for group in sm.get_grouped_opcodes(n=3):
        i1 = group[0][1]
        i2 = group[-1][2]
        j1 = group[0][3]
        j2 = group[-1][4]
        classified.append({
            'text': f'@@ -{i1 + 1},{i2 - i1} +{j1 + 1},{j2 - j1} @@',
            'kind': 'hunk',
        })
        for tag, si1, si2, sj1, sj2 in group:
            if tag == 'equal':
                for line in old_lines[si1:si2]:
                    classified.append({'text': ' ' + line, 'kind': 'ctx'})
            if tag in ('replace', 'delete'):
                for line in old_lines[si1:si2]:
                    classified.append({'text': '-' + line, 'kind': 'del'})
            if tag in ('replace', 'insert'):
                for line in new_lines[sj1:sj2]:
                    classified.append({'text': '+' + line, 'kind': 'add'})

    total_lines = len(classified)
    truncated = False
    if max_lines and total_lines > max_lines:
        truncated = True
        classified = classified[:max_lines]

    return classified, truncated, total_lines


class DatasetUploadView(FormView):
    """
    View for uploading existing ChemKED YAML or ReSpecTh XML files.
    Parses the file and imports into the database.
    Supports both ReSpecTh v1.x (via PyKED) and v2.x (via custom converter).
    
    For ReSpecTh files, shows a preview step where user can edit the dataset name.
    """
    template_name = "chemked_database/dataset_upload.html"
    form_class = ChemKEDUploadForm
    success_url = reverse_lazy('chemked_database:dataset-upload')
    
    def get(self, request, *args, **kwargs):
        """Handle GET request - check if we're in preview mode or cancelling."""
        # Handle cancel - clean up temp file and session
        if 'cancel' in request.GET:
            return self._cancel_preview(request)
        
        if 'preview' in request.GET and request.session.get('respecth_preview'):
            return self._show_preview(request)
        return super().get(request, *args, **kwargs)
    
    def _cancel_preview(self, request):
        """Cancel the preview and clean up temp file."""
        preview_data = request.session.get('respecth_preview', {})
        temp_file_path = preview_data.get('temp_file_path', '')
        
        # Clean up temp file
        if temp_file_path and os.path.exists(temp_file_path):
            os.unlink(temp_file_path)
        
        # Clear session data
        if 'respecth_preview' in request.session:
            del request.session['respecth_preview']
        
        messages.info(request, 'Import cancelled.')
        return redirect('chemked_database:dataset-upload')
    
    def post(self, request, *args, **kwargs):
        """Handle POST - either initial upload or preview confirmation."""
        if 'confirm_import' in request.POST:
            return self._confirm_import(request)
        return super().post(request, *args, **kwargs)
    
    def _show_preview(self, request):
        """Show the preview page with editable dataset name."""
        from .forms import ReSpecThPreviewForm
        
        preview_data = request.session.get('respecth_preview', {})
        form = ReSpecThPreviewForm(initial=preview_data)
        
        context = self.get_context_data()
        context['preview_mode'] = True
        context['preview_form'] = form
        context['preview_data'] = preview_data
        
        return self.render_to_response(context)
    
    def _confirm_import(self, request):
        """Submit the previewed file for review as a pull request."""
        from .forms import ReSpecThPreviewForm
        
        form = ReSpecThPreviewForm(request.POST)
        if not form.is_valid():
            messages.error(request, 'Invalid form data. Please try again.')
            return redirect('chemked_database:dataset-upload')
        
        dataset_name = form.cleaned_data['dataset_name']
        temp_file_path = form.cleaned_data['temp_file_path']
        file_type = form.cleaned_data['file_type']
        original_filename = form.cleaned_data['original_filename']
        file_author = form.cleaned_data.get('file_author', '')
        
        # Retrieve GitHub contribution fields stored during preview
        preview_data = request.session.get('respecth_preview', {})
        run_pyteck = preview_data.get('run_pyteck', False)
        github_username = preview_data.get('github_username', '')
        contribution_description = preview_data.get('contribution_description', '')
        file_author_orcid = form.cleaned_data.get('file_author_orcid', '') or preview_data.get('file_author_orcid', '')
        
        # Clear session data
        if 'respecth_preview' in request.session:
            del request.session['respecth_preview']
        
        # Check if temp file still exists
        if not os.path.exists(temp_file_path):
            messages.error(request, 'Temporary file expired. Please upload the file again.')
            return redirect('chemked_database:dataset-upload')
        
        try:
            from .github_pr_service import GitHubContributionError

            if file_type == 'yaml':
                # YAML files: load directly as ChemKED dict
                with open(temp_file_path, 'r') as fh:
                    chemked_dict = yaml.safe_load(fh)
            else:
                chemked_dict = respecth_to_chemked_dict(
                    temp_file_path, original_filename, file_author, file_author_orcid
                )

            # Every contribution goes through a pull request; the dataset is
            # loaded into the database after the pull request is merged.
            check_chemked_dict(chemked_dict)
            try:
                pr_result, submitted = submit_for_review(
                    [(f'{dataset_name}.yaml', chemked_dict, None)],
                    file_author, file_author_orcid, run_pyteck, contribution_description,
                    github_username=github_username,
                )
            except (ValueError, GitHubContributionError) as exc:
                messages.error(request, f'Not submitted: {exc}')
                return redirect('chemked_database:dataset-upload')

            messages.success(
                request,
                f'Submitted "{original_filename}" for review as pull request '
                f'#{pr_result["pr_number"]}. The dataset is added to the database when the '
                'pull request is merged.'
            )
            submission = Submission.objects.create(
                status=Submission.Status.PENDING,
                successful_imports=submitted,
                contributor_name=file_author,
                contributor_orcid=file_author_orcid,
                pr_url=pr_result.get('pr_url', ''),
                pr_number=pr_result.get('pr_number'),
                branch=pr_result.get('branch', ''),
            )
            return redirect('chemked_database:submission-status', pk=submission.pk)
            
        except Exception as e:
            logger.exception("Error during confirmed import")
            formatted = self._format_import_error(str(e))
            level = messages.warning if formatted['kind'] == 'skipped' else messages.error
            level(request, formatted['message'])
        finally:
            # Clean up temp file
            if os.path.exists(temp_file_path):
                os.unlink(temp_file_path)
        
        return redirect('chemked_database:dataset-upload')
    
    def form_valid(self, form):
        # Check if this is an AJAX request (for SSE-based progress)
        is_ajax = self.request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        
        # Get all uploaded files (supports multiple file upload)
        data_files = self.request.FILES.getlist('data_file')
        file_format = form.cleaned_data.get('file_format', 'auto')
        file_author = form.cleaned_data.get('file_author', '')
        file_author_orcid = form.cleaned_data.get('file_author_orcid', '')
        run_pyteck = form.cleaned_data.get('run_pyteck', False)
        github_username = form.cleaned_data.get('github_username', '')
        contribution_description = form.cleaned_data.get('contribution_description', '')

        if not data_files:
            if is_ajax:
                return JsonResponse(
                    {
                        'success': False,
                        'batch_id': None,
                        'messages': [
                            {
                                'level': 'error',
                                'text': 'No files were received by the server. Please try selecting the files again.'
                            }
                        ]
                    },
                    status=400,
                )
            return self.form_invalid(form)
        
        # Single-file upload: always shows preview first (both XML and YAML).
        # The JS upload handler already follows redirects via xhr.responseURL.
        if len(data_files) == 1:
            return self._process_single_file(
                data_files[0], file_format, file_author, file_author_orcid, form,
                run_pyteck=run_pyteck,
                github_username=github_username,
                contribution_description=contribution_description,
            )
        
        # For AJAX requests: Save files to temp storage and return batch_id for SSE processing
        if is_ajax:
            return self._prepare_batch_for_sse(
                data_files, file_format, file_author, file_author_orcid,
                run_pyteck=run_pyteck,
                github_username=github_username,
                contribution_description=contribution_description,
            )
        
        # Non-AJAX multi-file: validate every file, then open one pull request
        ready, failed_imports = [], []
        for data_file in data_files:
            item, error = self._prepare_upload_for_review(data_file, file_format)
            if error:
                failed_imports.append({'filename': data_file.name, 'error': error})
            else:
                ready.append(item)

        if failed_imports:
            details = "\n".join(f'- {fail["filename"]}: {fail["error"]}' for fail in failed_imports)
            messages.error(
                self.request,
                f'{len(failed_imports)} file(s) are not valid ChemKED and were not submitted:\n{details}'
            )
        if not ready:
            return self.form_invalid(form)

        from .github_pr_service import GitHubContributionError
        try:
            pr_result, submitted = submit_for_review(
                ready, file_author, file_author_orcid, run_pyteck, contribution_description,
                github_username=github_username,
            )
        except (ValueError, GitHubContributionError) as exc:
            messages.error(self.request, f'Not submitted: {exc}')
            return self.form_invalid(form)

        messages.success(
            self.request,
            f'Submitted {len(submitted)} file(s) for review as pull request '
            f'#{pr_result["pr_number"]}. The datasets are added to the database when the pull '
            'request is merged.'
        )
        submission = Submission.objects.create(
            status=Submission.Status.PENDING if not failed_imports else Submission.Status.PARTIAL,
            successful_imports=submitted,
            failed_imports=failed_imports,
            contributor_name=file_author,
            contributor_orcid=file_author_orcid,
            pr_url=pr_result.get('pr_url', ''),
            pr_number=pr_result.get('pr_number'),
            branch=pr_result.get('branch', ''),
        )
        return redirect('chemked_database:submission-status', pk=submission.pk)
    
    def _prepare_batch_for_sse(self, data_files, file_format, file_author, file_author_orcid,
                              run_pyteck=False,
                              github_username='', contribution_description=''):
        """
        Save uploaded files to temp storage and return batch_id for SSE processing.
        This allows the client to track real-time progress via Server-Sent Events.
        """
        batch_id = str(uuid.uuid4())
        temp_files = []
        
        for data_file in data_files:
            filename = data_file.name.lower()
            suffix = '.xml' if filename.endswith('.xml') else '.yaml'
            
            try:
                with tempfile.NamedTemporaryFile(mode='wb', suffix=suffix, delete=False) as f:
                    for chunk in data_file.chunks():
                        f.write(chunk)
                    temp_files.append({
                        'temp_path': f.name,
                        'original_name': data_file.name
                    })
            except Exception as e:
                # Clean up any already-saved files
                for tf in temp_files:
                    if os.path.exists(tf['temp_path']):
                        os.unlink(tf['temp_path'])
                return JsonResponse({
                    'success': False,
                    'batch_id': None,
                    'messages': [{
                        'level': 'error',
                        'text': f'Failed to save file {data_file.name}: {str(e)}'
                    }]
                }, status=500)
        
        # Run duplicate detection on each file for batch preview.
        # Cap detection at 50 files to avoid hammering the GitHub API;
        # files beyond the cap are still processed but skip detection.
        MAX_DETECT = 50
        MAX_DIFF_LINES = 120  # Truncate large diffs in the JSON payload

        preview_files = []
        gh = None
        if len(temp_files) <= MAX_DETECT:
            try:
                from .github_pr_service import GitHubPRService
                gh = GitHubPRService(
                    token=getattr(settings, 'GITHUB_TOKEN', ''),
                    owner=getattr(settings, 'GITHUB_REPO_OWNER', ''),
                    repo=getattr(settings, 'GITHUB_REPO_NAME', 'ChemKED-database'),
                )
            except Exception:
                pass

        detection_skipped = len(temp_files) > MAX_DETECT

        for tf in temp_files:
            is_xml = tf['original_name'].lower().endswith('.xml')
            file_info = {
                'filename': tf['original_name'],
                'type': 'xml' if is_xml else 'yaml',
                'duplicate': None,
            }

            if gh:
                try:
                    with open(tf['temp_path'], 'r') as fh:
                        raw_content = fh.read()

                    if is_xml:
                        chemked_dict = respecth_to_chemked_dict(tf['temp_path'], tf['original_name'])
                        check_content = format_chemked_yaml(chemked_dict)
                        check_filename = os.path.splitext(tf['original_name'])[0] + '.yaml'
                    else:
                        check_content = raw_content
                        check_filename = tf['original_name']

                    dup = gh.check_for_duplicates(check_filename, check_content)
                    file_info['repo_folder'] = _repo_folder(
                        gh, check_filename, check_content, dup, allow_api=False,
                    )
                    if dup:
                        classified, truncated, total_lines = _compute_diff(
                            dup['existing_content'], check_content,
                            dup['path'], check_filename,
                            max_lines=MAX_DIFF_LINES,
                        )

                        file_info['duplicate'] = {
                            'match_type': dup['match_type'],
                            'path': dup['path'],
                            'similarity': round(dup['similarity'] * 100),
                            'diff_lines': classified,
                            'has_diff': any(d['kind'] in ('add', 'del') for d in classified),
                            'diff_truncated': truncated,
                            'diff_total_lines': total_lines,
                        }
                except Exception as exc:
                    logger.debug("Batch detection for %s failed: %s", tf['original_name'], exc)

            preview_files.append(file_info)

        # Store batch data in session
        batch_key = f'upload_batch_{batch_id}'
        self.request.session[batch_key] = {
            'temp_files': temp_files,
            'file_format': file_format,
            'file_author': file_author,
            'file_author_orcid': file_author_orcid,
            'run_pyteck': run_pyteck,
            'github_username': github_username,
            'contribution_description': contribution_description,
        }
        self.request.session.modified = True
        
        # Return batch_id and preview data for client-side review
        return JsonResponse({
            'success': True,
            'batch_id': batch_id,
            'total_files': len(temp_files),
            'sse_url': reverse('chemked_database:dataset-process') + f'?batch_id={batch_id}',
            'preview_files': preview_files,
            'detection_skipped': detection_skipped,
        })
    
    def _prepare_for_review(self, temp_path, original_name, file_format='auto'):
        """Read an uploaded file into a ChemKED dict and validate it for submit_for_review.

        YAML is contributed as uploaded. ReSpecTh XML is converted, and the file
        is named like the datasets of the web upload.

        Returns ((filename, chemked_dict, content), None), or (None, error message).
        """
        is_xml = file_format == 'xml' or (
            file_format == 'auto' and original_name.lower().endswith('.xml')
        )
        try:
            if is_xml:
                from .chemked_adapter import ChemKEDDictAdapter

                chemked_dict = respecth_to_chemked_dict(temp_path, original_name)
                data = ChemKEDDictAdapter(chemked_dict)
                name = self._generate_readable_name(data, original_name, data.file_type) + '.yaml'
                content = None
            else:
                with open(temp_path, 'rb') as fh:
                    content = fh.read()
                chemked_dict = yaml.safe_load(content)
                if not isinstance(chemked_dict, dict):
                    raise ValueError('File does not contain a YAML mapping')
                name = original_name
            check_chemked_dict(chemked_dict)
        except Exception as exc:
            return None, self._format_import_error(str(exc))['message']
        return (name, chemked_dict, content), None

    def _prepare_upload_for_review(self, data_file, file_format):
        """_prepare_for_review for an uploaded file object."""
        suffix = '.xml' if data_file.name.lower().endswith('.xml') else '.yaml'
        with tempfile.NamedTemporaryFile(mode='wb', suffix=suffix, delete=False) as f:
            for chunk in data_file.chunks():
                f.write(chunk)
            temp_path = f.name
        try:
            return self._prepare_for_review(temp_path, data_file.name, file_format)
        finally:
            os.unlink(temp_path)

    def _format_import_error(self, error_msg):
        """Normalize import errors into user-friendly messages."""
        message = str(error_msg or '').strip()
        lower = message.lower()

        if 'skipping duplicate upload' in lower or ('duplicate upload' in lower and 'already exists' in lower):
            clean = message.replace('Skipping duplicate upload.', '').strip()
            if clean:
                return {'kind': 'skipped', 'message': f'Duplicate upload. {clean}'}
            return {'kind': 'skipped', 'message': 'Duplicate upload skipped.'}

        if 'unsupported experiment type' in lower:
            return {
                'kind': 'error',
                'message': f'Unsupported experiment type. {message}'
            }

        if 'value too long for type character varying(100)' in lower:
            return {
                'kind': 'error',
                'message': (
                    'Metadata text is too long for a 100-character field (likely File Author). '
                    'Please shorten the File Author value or contact the admin.'
                )
            }

        if 'chemked_unique_species_per_datapoint' in lower or 'duplicate key value violates unique constraint' in lower:
            return {
                'kind': 'error',
                'message': (
                    'Duplicate species entry in composition. '
                    'The XML file contains the same species listed multiple times in one composition. '
                    'Please check the source file or contact the admin.'
                )
            }

        return {'kind': 'error', 'message': message}
    
    def _process_single_file(self, data_file, file_format, file_author, file_author_orcid, form,
                             run_pyteck=False,
                             github_username='', contribution_description=''):
        """Process a single file upload — always shows preview first."""
        # Determine file format
        filename = data_file.name.lower()
        if file_format == 'auto':
            if filename.endswith('.xml'):
                file_format = 'xml'
            else:
                file_format = 'yaml'
        
        # Determine suffix based on format
        suffix = '.xml' if file_format == 'xml' else '.yaml'
        
        # Save uploaded file temporarily
        with tempfile.NamedTemporaryFile(mode='wb', suffix=suffix, delete=False) as f:
            for chunk in data_file.chunks():
                f.write(chunk)
            temp_path = f.name
        
        try:
            if file_format == 'xml':
                # Try to detect ReSpecTh version
                result = self._import_respecth_xml(
                    temp_path, data_file.name, file_author, file_author_orcid,
                    run_pyteck=run_pyteck,
                    github_username=github_username,
                    contribution_description=contribution_description,
                )
                return result
            else:
                # ChemKED YAML — show preview before importing
                return self._preview_yaml(
                    temp_path, data_file.name,
                    file_author, file_author_orcid,
                    run_pyteck=run_pyteck,
                    github_username=github_username,
                    contribution_description=contribution_description,
                )
                    
        except ValueError as e:
            error_msg = str(e)
            # Provide more user-friendly messages for common errors
            if 'preferredKey' in error_msg or 'bibliographyLink' in error_msg:
                messages.error(
                    self.request, 
                    f'ReSpecTh XML Error: The file is missing required bibliography information. '
                    f'Please ensure the <bibliographyLink> element has "preferredKey" and "doi" attributes. '
                    f'Technical details: {error_msg}'
                )
            elif 'experimentType' in error_msg:
                messages.error(
                    self.request,
                    f'ReSpecTh XML Error: Invalid or missing experiment type. '
                    f'Only "Ignition delay measurement" is currently supported. '
                    f'Technical details: {error_msg}'
                )
            else:
                messages.error(self.request, f'Validation error: {error_msg}')
        except NotImplementedError as e:
            messages.error(self.request, f'Not supported: {str(e)}')
        except KeyError as e:
            messages.error(
                self.request, 
                f'Missing required field in file: {str(e)}. '
                f'Please check that all required elements are present in your file.'
            )
        except Exception as e:
            error_msg = str(e)
            logger.exception("Error importing file")
            # Provide context-specific messages for ReSpecTh errors
            if 'preferredKey' in error_msg or 'bibliographyLink' in error_msg:
                messages.error(
                    self.request,
                    f'ReSpecTh XML Error: Missing bibliography reference. '
                    f'The file requires a <bibliographyLink> element with preferredKey and doi attributes. '
                    f'Details: {error_msg}'
                )
            elif 'attribute' in error_msg.lower() and 'missing' in error_msg.lower():
                messages.error(
                    self.request,
                    f'ReSpecTh XML Error: A required XML attribute is missing. {error_msg}'
                )
            else:
                messages.error(self.request, f'Error importing file: {error_msg}')
        finally:
            # Only clean up temp file if we're NOT showing a preview
            # The preview step will clean it up after confirmation/cancellation
            if not self.request.session.get('respecth_preview'):
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
        
        return self.form_invalid(form)

    def _generate_readable_name(self, data, original_filename, file_type='experiment'):
        """
        Generate a human-readable dataset name following ChemKED database conventions.
        
        Format: {FuelSpecies}/{FirstAuthor}_{Year}_{ApparatusAbbrev}_{ID}.yaml
        
        Examples from ChemKED-database:
        - n-pentane_NOx/Fuller_2021_RCM_1004.yaml
        - n-heptane/Gauthier 2004/st_gauthier_2004-1.yaml
        
        For our flat naming, we use:
        - FuelSpecies_Author_Year_ApparatusAbbrev_ID
        
        Examples:
        - n-pentane_Fuller_2021_RCM_1004
        - n-heptane_Gauthier_2004_ST_1
        """
        import re
        
        parts = []
        
        # 1. Get fuel/parent species from composition
        fuel_species = self._extract_fuel_species(data)
        if fuel_species:
            parts.append(fuel_species)
        
        # 2. Get first author's last name
        author_name = None
        if data.reference and data.reference.authors:
            first_author = data.reference.authors[0].name
            # Extract last name (handle "First Last" and "Last, First" formats)
            if ',' in first_author:
                author_name = first_author.split(',')[0].strip()
            else:
                name_parts = first_author.split()
                author_name = name_parts[-1] if name_parts else None
            if author_name:
                # Clean up the last name (keep only alphanumeric)
                author_name = re.sub(r'[^\w]', '', author_name)
                parts.append(author_name)
        
        # 3. Get year
        year = None
        if data.reference and data.reference.year:
            year = str(data.reference.year)
            parts.append(year)
        
        # 4. Get apparatus abbreviation (following ChemKED convention)
        apparatus_abbrev = self._get_apparatus_abbreviation(data)
        if apparatus_abbrev:
            parts.append(apparatus_abbrev)
        
        # 5. Extract ID from original filename
        # e.g., "x00002001.xml" -> "2001", "Fuller_2021_RCM_1004.yaml" -> "1004"
        base_name = os.path.splitext(os.path.basename(original_filename))[0]
        file_id = None
        
        # Try to extract numeric ID from end of filename
        match = re.search(r'(\d+)$', base_name)
        if match:
            file_id = match.group(1).lstrip('0') or '0'  # Remove leading zeros but keep at least one digit
        else:
            # Use last 4 chars as fallback
            file_id = base_name[-4:] if len(base_name) > 4 else base_name
        
        if file_id:
            parts.append(file_id)
        
        # Join with underscores
        if parts:
            readable_name = '_'.join(parts)
        else:
            # Ultimate fallback: use original filename
            readable_name = base_name
        
        # Ensure uniqueness by checking database
        base_readable_name = readable_name
        counter = 1
        while ExperimentDataset.objects.filter(chemked_file_path=readable_name).exists():
            readable_name = f"{base_readable_name}_{counter}"
            counter += 1
        
        return readable_name
    
    def _get_apparatus_abbreviation(self, data):
        """
        Get standard apparatus abbreviation following ChemKED conventions.
        
        Standard abbreviations:
        - ST = Shock Tube
        - RCM = Rapid Compression Machine  
        - JSR = Jet-Stirred Reactor
        - FR = Flow Reactor
        - FL = Flame
        """
        apparatus_kind = None
        
        # Try to get apparatus kind from data
        if hasattr(data, 'apparatus') and data.apparatus:
            if hasattr(data.apparatus, 'kind') and data.apparatus.kind:
                apparatus_kind = data.apparatus.kind
        
        if not apparatus_kind:
            return None
        
        kind_lower = apparatus_kind.lower()
        
        # Map to standard abbreviations
        if 'shock' in kind_lower or kind_lower == 'st':
            return 'ST'
        elif 'rcm' in kind_lower or 'rapid compression' in kind_lower:
            return 'RCM'
        elif 'jet' in kind_lower and 'stirred' in kind_lower:
            return 'JSR'
        elif 'stirred' in kind_lower:
            return 'SR'
        elif 'flow' in kind_lower:
            return 'FR'
        elif 'flame' in kind_lower:
            return 'FL'
        else:
            # Return first 3 chars capitalized as fallback
            return re.sub(r'[^\w]', '', apparatus_kind)[:3].upper()
    
    def _extract_fuel_species(self, data):
        """
        Extract primary fuel species from parsed data composition.
        
        Returns the species with highest concentration that is not 
        a common oxidizer/diluent (O2, N2, Ar, He, etc.)
        """
        # Common oxidizers and diluents to exclude
        excluded = {'O2', 'N2', 'Ar', 'He', 'CO2', 'H2O', 'air', 'AR', 'N2O', 'Kr', 'Xe'}
        
        species_list = []
        
        # First, try to get composition from initial_composition (ReSpecTh v2.x format)
        if hasattr(data, 'initial_composition') and data.initial_composition:
            for comp in data.initial_composition:
                sp_name = getattr(comp, 'species_name', None)
                amount = getattr(comp, 'amount', 0)
                if sp_name:
                    species_list.append((sp_name, float(amount) if amount else 0))
        
        # Try to get composition from common_properties
        if not species_list and hasattr(data, 'common_properties') and data.common_properties:
            for prop in data.common_properties:
                if hasattr(prop, 'name') and 'composition' in prop.name.lower():
                    if hasattr(prop, 'species') and prop.species:
                        for sp in prop.species:
                            sp_name = getattr(sp, 'name', None) or getattr(sp, 'species_name', None)
                            amount = getattr(sp, 'amount', 0)
                            if isinstance(amount, (list, tuple)):
                                amount = amount[0] if amount else 0
                            if sp_name:
                                species_list.append((sp_name, float(amount) if amount else 0))
        
        # Try to get composition from datapoints if not in common_properties
        if not species_list and hasattr(data, 'datapoints') and data.datapoints:
            # Get composition from first datapoint
            if data.datapoints:
                dp = data.datapoints[0]
                if hasattr(dp, 'composition') and dp.composition:
                    comp = dp.composition
                    if hasattr(comp, 'species') and comp.species:
                        for sp in comp.species:
                            sp_name = getattr(sp, 'name', None) or getattr(sp, 'species_name', None)
                            amount = getattr(sp, 'amount', 0)
                            if isinstance(amount, (list, tuple)):
                                amount = amount[0] if amount else 0
                            if sp_name:
                                species_list.append((sp_name, float(amount) if amount else 0))
        
        if not species_list:
            return None
        
        # Find the fuel (species with highest concentration not in excluded list)
        fuel = None
        max_amount = -1
        
        for sp_name, amount in species_list:
            # Skip excluded species
            if sp_name.upper() in excluded or sp_name in excluded:
                continue
            if amount > max_amount:
                max_amount = amount
                fuel = sp_name
        
        # If no fuel found (all species excluded), just pick the first non-excluded
        if not fuel:
            for sp_name, _ in species_list:
                if sp_name.upper() not in excluded and sp_name not in excluded:
                    fuel = sp_name
                    break
        
        # Clean up the fuel name (replace special chars with dashes)
        if fuel:
            # Handle common naming patterns
            fuel = fuel.replace(' ', '-')
            # Keep reasonable length
            if len(fuel) > 30:
                fuel = fuel[:30]
        
        return fuel

    def _map_experiment_type(self, experiment_type, strict=False):
        """Map ReSpecTh experiment type text to ExperimentType enum."""
        if not experiment_type:
            return ExperimentType.IGNITION_DELAY

        exp_lower = experiment_type.lower()
        # ReSpecTh's jet stirred reactor, outlet concentration, concentration time profile and
        # burner stabilized flame speciation types are one ChemKED speciation measurement
        if (
            'speciation' in exp_lower or 'concentration' in exp_lower
            or 'jet stirred reactor' in exp_lower or 'jsr' in exp_lower
            or ('species' in exp_lower and 'profile' in exp_lower)
        ):
            return ExperimentType.SPECIATION_MEASUREMENT
        if 'ignition' in exp_lower or 'delay' in exp_lower:
            return ExperimentType.IGNITION_DELAY
        if 'flame' in exp_lower or 'speed' in exp_lower or 'burning' in exp_lower or 'velocity' in exp_lower:
            return ExperimentType.LAMINAR_BURNING_VELOCITY

        if strict:
            raise ValueError(
                f'Unsupported experiment type "{experiment_type}". '
                'Please contact the database maintainer to add support.'
            )
        return ExperimentType.IGNITION_DELAY

    def _preview_yaml(self, temp_path, original_filename,
                      file_author, file_author_orcid,
                      run_pyteck=False,
                      github_username='', contribution_description=''):
        """Show a preview for ChemKED YAML files before importing.

        Parses the YAML to extract metadata, runs duplicate detection,
        and stores state in the session so the confirm step can
        proceed identically to the ReSpecTh preview flow.
        """
        try:
            with open(temp_path, 'r') as fh:
                raw_content = fh.read()
            data = yaml.safe_load(raw_content)
            if not isinstance(data, dict):
                raise ValueError('File does not contain a valid YAML mapping')

            # Extract metadata for preview display
            ref = data.get('reference', {}) or {}
            exp_type = data.get('experiment-type', '')
            apparatus = data.get('apparatus', {}) or {}
            dps = data.get('datapoints', []) or []

            # Try to build a readable suggested name
            ref_authors = ref.get('authors', [])
            ref_authors_str = ', '.join(a.get('name', '') for a in ref_authors) if ref_authors else ''

            suggested_name = os.path.splitext(original_filename)[0]
            # Attempt same naming logic as XML path
            try:
                from .chemked_adapter import ChemKEDDictAdapter
                adapter = ChemKEDDictAdapter(data)
                suggested_name = self._generate_readable_name(adapter, original_filename, 'experiment')
            except Exception:
                pass

            preview_info = {
                'dataset_name': suggested_name,
                'original_filename': original_filename,
                'temp_file_path': temp_path,
                'file_type': 'yaml',
                'file_author': file_author or '',
                'datapoints_count': len(dps),
                'reference_doi': ref.get('doi', ''),
                'reference_journal': ref.get('journal', ''),
                'reference_year': ref.get('year', ''),
                'reference_authors': ref_authors_str,
                'experiment_type': exp_type,
                'validation_error': None,
                'can_confirm': True,
                'run_pyteck': run_pyteck,
                'github_username': github_username,
                'contribution_description': contribution_description,
                'file_author_orcid': file_author_orcid,
            }

            # --- Duplicate detection against ChemKED-database repo --------
            try:
                from .github_pr_service import GitHubPRService, GitHubContributionError
                gh = GitHubPRService(
                    token=getattr(settings, 'GITHUB_TOKEN', ''),
                    owner=getattr(settings, 'GITHUB_REPO_OWNER', ''),
                    repo=getattr(settings, 'GITHUB_REPO_NAME', 'ChemKED-database'),
                )
                yaml_filename = os.path.splitext(original_filename)[0] + '.yaml'
                dup = gh.check_for_duplicates(yaml_filename, raw_content)
                preview_info['repo_folder'] = _repo_folder(gh, yaml_filename, raw_content, dup)
                if dup:
                    classified, _, _ = _compute_diff(
                        dup['existing_content'], raw_content,
                        dup['path'], yaml_filename,
                    )
                    preview_info['duplicate_match'] = {
                        'match_type': dup['match_type'],
                        'path': dup['path'],
                        'similarity': round(dup['similarity'] * 100),
                        'diff_lines': classified,
                        'has_diff': any(d['kind'] in ('add', 'del') for d in classified),
                    }
            except Exception as exc:
                logger.debug("Duplicate detection skipped: %s", exc)

            self.request.session['respecth_preview'] = preview_info
            return redirect(f"{self.request.path}?preview=1")

        except Exception as e:
            logger.exception("Error parsing ChemKED YAML file")
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            messages.error(self.request, f'Error parsing YAML file: {e}')
            return self.form_invalid(self.get_form())

    def _import_respecth_xml(self, temp_path, original_filename, file_author, file_author_orcid,
                              run_pyteck=False,
                              github_username='', contribution_description=''):
        """
        Import ReSpecTh XML file. Tries v2.x format first, falls back to v1.x via PyKED.
        """
        import xml.etree.ElementTree as ET
        
        # First, detect the ReSpecTh version by checking the root element
        try:
            tree = ET.parse(temp_path)
            root = tree.getroot()
            root_tag = root.tag
        except ET.ParseError as e:
            messages.error(self.request, f'Invalid XML file: {str(e)}')
            return self.form_invalid(self.get_form())
        
        # ReSpecTh rate coefficient and thermochemistry files have no ChemKED experiment type
        if root_tag in ('kdetermination', 'tdetermination'):
            os.unlink(temp_path)
            messages.error(
                self.request,
                f'"{original_filename}" is a ReSpecTh {root_tag} file. ChemKED holds ignition '
                'delays, laminar burning velocities and speciation measurements only.'
            )
            return self.form_invalid(self.get_form())

        if root_tag == 'experiment':
            # Use our ReSpecTh v2 converter
            return self._import_respecth_v2(
                temp_path, original_filename, root_tag, file_author,
                file_author_orcid=file_author_orcid,
                run_pyteck=run_pyteck,
                github_username=github_username,
                contribution_description=contribution_description,
            )
        else:
            # Try PyKED's converter for v1.x format
            return self._import_respecth_v1(
                temp_path, original_filename, file_author, file_author_orcid,
                run_pyteck=run_pyteck, github_username=github_username,
                contribution_description=contribution_description,
            )
    
    def _import_respecth_v2(self, temp_path, original_filename, file_type, file_author,
                             file_author_orcid='',
                             run_pyteck=False, github_username='',
                             contribution_description=''):
        """
        Import a ReSpecTh v2.x experiment file, converted with PyKED.
        Shows a preview step first so user can edit the dataset name.
        """
        from .chemked_adapter import ChemKEDDictAdapter
        
        try:
            chemked_dict = respecth_to_chemked_dict(
                temp_path, original_filename, file_author, file_author_orcid
            )
            data = ChemKEDDictAdapter(chemked_dict)

            validation_error = None
            if data.file_type == 'experiment':
                # Validate experiment type early so users get clear feedback
                try:
                    self._map_experiment_type(data.experiment_type, strict=True)
                except ValueError as exc:
                    validation_error = str(exc)
            
            # Generate suggested name
            suggested_name = self._generate_readable_name(data, original_filename, data.file_type)
            
            # Build preview info
            ref = data.reference
            _ue = html_mod.unescape  # XML entities like &amp; → &
            preview_info = {
                'dataset_name': suggested_name,
                'original_filename': original_filename,
                'temp_file_path': temp_path,
                'file_type': data.file_type,
                'file_author': file_author or data.file_author or '',
                'datapoints_count': len(data.datapoints),
                'reference_doi': ref.doi if ref else '',
                'reference_journal': _ue(ref.journal) if ref else '',
                'reference_year': ref.year if ref else '',
                'reference_authors': _ue(', '.join([a.name for a in ref.authors])) if ref and ref.authors else '',
                'experiment_type': data.experiment_type or data.file_type,
                'validation_error': validation_error,
                'can_confirm': validation_error is None,
                'supported_experiment_types': [choice.label for choice in ExperimentType],
                'run_pyteck': run_pyteck,
                'github_username': github_username,
                'contribution_description': contribution_description,
                'file_author_orcid': file_author_orcid,
            }

            # --- Duplicate detection against ChemKED-database repo --------
            # Generate the YAML that would be contributed so we can compare.
            try:
                yaml_content = format_chemked_yaml(chemked_dict)
                yaml_filename = os.path.splitext(original_filename)[0] + '.yaml'

                from .github_pr_service import GitHubPRService, GitHubContributionError
                gh = GitHubPRService(
                    token=getattr(settings, 'GITHUB_TOKEN', ''),
                    owner=getattr(settings, 'GITHUB_REPO_OWNER', ''),
                    repo=getattr(settings, 'GITHUB_REPO_NAME', 'ChemKED-database'),
                )
                dup = gh.check_for_duplicates(yaml_filename, yaml_content)
                preview_info['repo_folder'] = _repo_folder(gh, yaml_filename, yaml_content, dup)
                if dup:
                    classified, _, _ = _compute_diff(
                        dup['existing_content'], yaml_content,
                        dup['path'], yaml_filename,
                    )

                    preview_info['duplicate_match'] = {
                        'match_type': dup['match_type'],
                        'path': dup['path'],
                        'similarity': round(dup['similarity'] * 100),
                        'diff_lines': classified,
                        'has_diff': any(d['kind'] in ('add', 'del') for d in classified),
                    }
            except (GitHubContributionError, Exception) as exc:
                # Non-fatal: detection failing shouldn't block the preview
                logger.debug("Duplicate detection skipped: %s", exc)

            # Store in session for preview
            self.request.session['respecth_preview'] = preview_info
            
            # Redirect to preview
            return redirect(f"{self.request.path}?preview=1")
            
        except Exception as e:
            logger.exception("Error parsing ReSpecTh v2 file")
            # Clean up temp file on error
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            messages.error(
                self.request,
                f'Error parsing ReSpecTh v2 file: {str(e)}'
            )
            return self.form_invalid(self.get_form())
            messages.error(
                self.request,
                f'Error importing ReSpecTh v2 file: {str(e)}'
            )
            return self.form_invalid(self.get_form())
    
    def _import_respecth_v1(self, temp_path, original_filename, file_author, file_author_orcid,
                            run_pyteck=False, github_username='', contribution_description=''):
        """Submit a ReSpecTh v1.x file for review as a pull request (converted by PyKED)."""
        from .github_pr_service import GitHubContributionError

        try:
            from pyked.converters import ReSpecTh_to_ChemKED

            chemked_dict = ReSpecTh_to_ChemKED(
                temp_path, file_author=file_author, file_author_orcid=file_author_orcid,
            )
            check_chemked_dict(chemked_dict)
            name = Path(original_filename).stem + '.yaml'
            pr_result, submitted = submit_for_review(
                [(name, chemked_dict, None)], file_author, file_author_orcid, run_pyteck,
                contribution_description, github_username=github_username,
            )
        except ImportError:
            messages.error(self.request, 'PyKED is not installed. Cannot convert ReSpecTh v1.x files.')
            return self.form_invalid(self.get_form())
        except (ValueError, GitHubContributionError) as exc:
            messages.error(self.request, f'Not submitted: {exc}')
            return self.form_invalid(self.get_form())
        except Exception as e:
            logger.exception("Error converting ReSpecTh v1 file")
            messages.error(self.request, f'Error converting ReSpecTh file: {e}')
            return self.form_invalid(self.get_form())
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)

        messages.success(
            self.request,
            f'Submitted "{original_filename}" for review as pull request #{pr_result["pr_number"]}. '
            'The dataset is added to the database when the pull request is merged.'
        )
        submission = Submission.objects.create(
            status=Submission.Status.PENDING,
            successful_imports=submitted,
            contributor_name=file_author,
            contributor_orcid=file_author_orcid,
            pr_url=pr_result.get('pr_url', ''),
            pr_number=pr_result.get('pr_number'),
            branch=pr_result.get('branch', ''),
        )
        return redirect('chemked_database:submission-status', pk=submission.pk)


class DatasetExportView(View):
    """
    Export a dataset to ChemKED YAML or ReSpecTh XML format.
    """
    
    def get(self, request, pk):
        dataset = get_object_or_404(
            ExperimentDataset.objects
            .select_related('apparatus', 'common_properties', 'common_properties__composition')
            .prefetch_related(
                'file_authors',
                'reference_authors',
                'datapoints',
                'datapoints__ignition_delay',
                'datapoints__composition__species__thermo_data',
                'common_properties__composition__species__thermo_data',
                'datapoints__time_histories',
                'datapoints__volume_history',
                'datapoints__rcm_data',
                'datapoints__speciation_measurement__independent_variables',
                'datapoints__speciation_measurement__concentration_profiles__species',
                'datapoints__speciation_measurement__auxiliary_profiles',
            ),
            pk=pk
        )
        
        export_format = request.GET.get('format', 'yaml')
        
        if export_format == 'yaml':
            return self._export_yaml(dataset)
        elif export_format == 'xml':
            return self._export_xml(dataset)
        elif export_format == 'csv':
            return self._export_csv(dataset)
        else:
            messages.error(request, f'Unknown export format: {export_format}')
            return redirect('chemked_database:dataset-detail', pk=pk)
    
    # Top-level key order of ChemKED-database files
    CHEMKED_KEY_ORDER = (
        'file-authors', 'file-version', 'chemked-version', 'reference', 'experiment-type',
        'apparatus', 'comments', 'common-properties', 'datapoints',
    )

    def chemked_yaml(self, dataset, datapoints=None):
        """The dataset as ChemKED YAML, with the datapoints in *datapoints* only when given (a preview)."""
        chemked_dict = self._dataset_to_chemked_dict(dataset, datapoints=datapoints)
        ordered = {key: chemked_dict[key] for key in self.CHEMKED_KEY_ORDER if key in chemked_dict}
        ordered.update(chemked_dict)
        return format_chemked_yaml(ordered)

    def _export_yaml(self, dataset):
        """Export dataset to ChemKED YAML format.

        Written with the serializer of ChemKED-database files (YAML aliases for the values a
        datapoint shares with common-properties), without building a PyKED object, so a
        dataset whose source lacks a required key (e.g. a ReSpecTh file with no inlet
        composition) is still exported rather than failing.
        """
        try:
            yaml_content = self.chemked_yaml(dataset)

            filename = Path(dataset.chemked_file_path).stem + '.yaml'
            response = HttpResponse(yaml_content, content_type='application/x-yaml')
            response['Content-Disposition'] = f'attachment; filename="{filename}"'
            return response
        except Exception as e:
            logger.exception("Error exporting YAML")
            return HttpResponse(f'Error: {str(e)}', status=500)
    
    def _export_xml(self, dataset):
        """Export dataset to ReSpecTh XML format."""
        try:
            from pyked import chemked
            
            chemked_dict = self._dataset_to_chemked_dict(dataset)
            
            with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False) as f:
                yaml_path = f.name
            with tempfile.NamedTemporaryFile(mode='w', suffix='.xml', delete=False) as f:
                xml_path = f.name
            
            try:
                ck = chemked.ChemKED(dict_input=chemked_dict, skip_validation=True)
                ck.write_file(yaml_path, overwrite=True)
                ck.convert_to_ReSpecTh(xml_path)
                
                with open(xml_path, 'r') as f:
                    xml_content = f.read()
                
                filename = Path(dataset.chemked_file_path).stem + '.xml'
                response = HttpResponse(xml_content, content_type='application/xml')
                response['Content-Disposition'] = f'attachment; filename="{filename}"'
                return response
            finally:
                for p in [yaml_path, xml_path]:
                    if os.path.exists(p):
                        os.unlink(p)
                        
        except NotImplementedError as e:
            # PyKED writes ReSpecTh XML for ignition delay datasets only
            return HttpResponse(f'ReSpecTh XML export is not available: {e}', status=501)
        except Exception as e:
            logger.exception("Error exporting XML")
            return HttpResponse(f'Error: {str(e)}', status=500)
    
    def _export_csv(self, dataset):
        """Export datapoints to CSV format."""
        import csv
        from io import StringIO
        
        output = StringIO()
        writer = csv.writer(output)
        
        # Header
        headers = ['Temperature (K)', 'Pressure (Pa)', 'Equivalence Ratio']
        if dataset.experiment_type == ExperimentType.IGNITION_DELAY:
            headers.append('Ignition Delay (s)')
        
        # Add species columns
        species_names = set()
        for dp in dataset.datapoints.all():
            comp = dp.get_composition()
            if comp:
                for sp in comp.species.all():
                    species_names.add(sp.species_name)
        species_names = sorted(species_names)
        headers.extend([f'{sp} (amount)' for sp in species_names])
        
        writer.writerow(headers)
        
        # Data rows
        for dp in dataset.datapoints.select_related('ignition_delay', 'composition').all():
            row = [dp.temperature, dp.pressure, dp.equivalence_ratio or '']
            
            if dataset.experiment_type == ExperimentType.IGNITION_DELAY:
                if hasattr(dp, 'ignition_delay') and dp.ignition_delay:
                    row.append(dp.ignition_delay.ignition_delay or '')
                else:
                    row.append('')
            
            # Species amounts
            comp = dp.get_composition()
            species_amounts = {}
            if comp:
                for sp in comp.species.all():
                    species_amounts[sp.species_name] = sp.amount
            
            for sp_name in species_names:
                row.append(species_amounts.get(sp_name, ''))
            
            writer.writerow(row)
        
        filename = Path(dataset.chemked_file_path).stem + '.csv'
        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response
    
    def _dataset_to_chemked_dict(self, dataset, datapoints=None):
        """Convert database dataset to ChemKED dictionary; *datapoints*, when given, are the only
        datapoints written, in their order."""
        chosen_datapoints = datapoints
        def _authors(rows):
            """ChemKED authors (a name and an optional ORCID), in the order of the file."""
            return [
                {'name': row.name, **({'ORCID': row.orcid} if row.orcid else {})}
                for row in rows
            ]

        file_authors = _authors(dataset.ordered_file_authors())
        ref_authors = _authors(dataset.ordered_reference_authors())

        common = getattr(dataset, 'common_properties', None)

        def _ignition_type(target, kind, amount):
            """A ChemKED ignition-type block, or None when it gives nothing."""
            block = {k: v for k, v in (('target', target), ('type', kind)) if v}
            if amount is not None:
                block['amount'] = amount
            return block or None

        ignition_type = None
        if common:
            ignition_type = _ignition_type(
                common.ignition_target, common.ignition_type, common.ignition_amount
            )

        # Build datapoints
        datapoints = []

        def _uncertainty_entry(number, uncertainty_type, quantity):
            """An uncertainty number as ChemKED writes it.

            The file's text is kept when it gives this number ("25 K", "0.05"). PyKED converts
            an absolute uncertainty to the unit of its value, so without the text an absolute
            uncertainty takes the unit of the value.
            """
            match = re.match(
                r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(.*)$",
                quantity.uncertainty_text or '',
            )
            if match and float(match.group(1)) == number and (
                match.group(2).strip() or uncertainty_type != 'absolute' or not quantity.units
            ):
                return quantity.uncertainty_text.strip()
            if uncertainty_type != 'absolute' or not quantity.units:
                return number
            return f"{number} {quantity.units}"

        def _serialize_quantity(quantity, fallback_value=None, fallback_units=None):
            if quantity and (quantity.value is not None or quantity.value_text):
                raw_value = quantity.value if quantity.value is not None else quantity.value_text
                unit_part = f" {quantity.units}" if quantity.units else ""
                serialized = [f"{raw_value}{unit_part}".strip()]
            elif fallback_value is not None:
                unit_part = f" {fallback_units}" if fallback_units else ""
                serialized = [f"{fallback_value}{unit_part}".strip()]
            else:
                return None

            metadata = {}

            if quantity:
                uncertainties = {
                    'uncertainty': quantity.uncertainty,
                    'upper-uncertainty': quantity.upper_uncertainty,
                    'lower-uncertainty': quantity.lower_uncertainty,
                }
                uncertainties = {k: v for k, v in uncertainties.items() if v is not None}
                # PyKED cannot read an uncertainty without its type
                if quantity.uncertainty_type:
                    metadata['uncertainty-type'] = quantity.uncertainty_type
                    for key, number in uncertainties.items():
                        metadata[key] = _uncertainty_entry(
                            number, quantity.uncertainty_type, quantity
                        )
                    if quantity.uncertainty_sourcetype:
                        metadata['uncertainty-sourcetype'] = quantity.uncertainty_sourcetype
                elif uncertainties:
                    logger.warning(
                        "ValueWithUnit %s has an uncertainty without uncertainty-type;"
                        " left out of the export", quantity.pk,
                    )
                if quantity.evaluated_standard_deviation is not None:
                    metadata['evaluated-standard-deviation'] = _uncertainty_entry(
                        quantity.evaluated_standard_deviation,
                        quantity.evaluated_standard_deviation_type,
                        quantity,
                    )
                if quantity.evaluated_standard_deviation_type:
                    metadata['evaluated-standard-deviation-type'] = quantity.evaluated_standard_deviation_type
                if quantity.evaluated_standard_deviation_sourcetype:
                    metadata['evaluated-standard-deviation-sourcetype'] = quantity.evaluated_standard_deviation_sourcetype
                if quantity.evaluated_standard_deviation_method:
                    metadata['evaluated-standard-deviation-method'] = quantity.evaluated_standard_deviation_method

            if metadata:
                serialized.append(metadata)

            return serialized

        # common-properties, as PyKED files give them; PyKED applies each to every datapoint,
        # which the datapoints below repeat
        common_properties = {}
        if common:
            for key, field in CommonProperties.CHEMKED_QUANTITIES:
                entry = _serialize_quantity(getattr(common, field))
                if entry:
                    common_properties[key] = entry
            if common.composition:
                common_properties['composition'] = self._composition_entry(common.composition)
            if ignition_type:
                common_properties['ignition-type'] = ignition_type

        # A speciation measurement keeps species profiles. Its datapoints are written in file
        # order: a temperature sweep has no datapoint temperature to sort by.
        speciation = dataset.experiment_type == ExperimentType.SPECIATION_MEASUREMENT
        if chosen_datapoints is not None:
            all_datapoints = list(chosen_datapoints)
        else:
            all_datapoints = list(dataset.datapoints.all())
            if speciation:
                all_datapoints.sort(key=lambda dp: dp.pk)

        for dp in all_datapoints:
            dp_dict = {}
            
            # Temperature (a speciation datapoint may give none)
            temp_entry = _serialize_quantity(
                dp.temperature_quantity,
                fallback_value=dp.temperature,
                fallback_units='kelvin',
            )
            if temp_entry:
                dp_dict['temperature'] = temp_entry
            
            pressure_entry = _serialize_quantity(
                dp.pressure_quantity,
                fallback_value=dp.pressure,
                fallback_units='pascal',
            )
            if pressure_entry:
                dp_dict['pressure'] = pressure_entry
            
            # Equivalence ratio (a value-unit list in ChemKED 0.5)
            equiv_entry = _serialize_quantity(
                dp.equivalence_ratio_quantity,
                fallback_value=dp.equivalence_ratio or None,
            )
            if equiv_entry:
                dp_dict['equivalence-ratio'] = equiv_entry
            
            # Composition: the datapoint's own, else the common one
            if dp.composition:
                dp_dict['composition'] = self._composition_entry(dp.composition)
            elif 'composition' in common_properties:
                dp_dict['composition'] = common_properties['composition']
            
            # Ignition type: the datapoint's own where it differs from the common one (some
            # RCM files give it per datapoint only)
            point_ignition_type = None
            if hasattr(dp, 'ignition_delay') and dp.ignition_delay:
                point_ignition_type = _ignition_type(
                    dp.ignition_delay.get_ignition_target(),
                    dp.ignition_delay.get_ignition_type(),
                    dp.ignition_delay.get_ignition_amount(),
                )
            if point_ignition_type and point_ignition_type != ignition_type:
                dp_dict['ignition-type'] = point_ignition_type
            elif ignition_type:
                dp_dict['ignition-type'] = ignition_type

            # Ignition delay
            if hasattr(dp, 'ignition_delay') and dp.ignition_delay:
                ign = dp.ignition_delay
                ign_entry = _serialize_quantity(
                    ign.ignition_delay_quantity,
                    fallback_value=ign.ignition_delay,
                    fallback_units='s',
                )
                if ign_entry:
                    dp_dict['ignition-delay'] = ign_entry

            # Time histories (e.g. the volume profile of a constant U-V reactor). The
            # importer stores the rows as [time, quantity, uncertainty].
            time_histories = [
                {
                    'type': th.history_type,
                    'time': {'units': th.time_units, 'column': 0},
                    'quantity': {'units': th.quantity_units, 'column': 1},
                    **self._time_history_uncertainty(th),
                    'values': (
                        th.values if th.values is not None else {'filename': th.source_filename}
                    ),
                }
                for th in dp.time_histories.all()
            ]
            if time_histories:
                dp_dict['time-histories'] = time_histories
            if hasattr(dp, 'volume_history'):
                dp_dict['volume-history'] = {
                    'time': {'units': dp.volume_history.time_units, 'column': 0},
                    'volume': {'units': dp.volume_history.volume_units, 'column': 1},
                    'values': dp.volume_history.values,
                }

            # RCM data: the conditions at the end of compression and the machine parameters
            if hasattr(dp, 'rcm_data'):
                rcm_entry = {}
                for key, field, si_units in RCMData.CHEMKED_QUANTITIES:
                    entry = _serialize_quantity(
                        getattr(dp.rcm_data, f'{field}_quantity'),
                        fallback_value=getattr(dp.rcm_data, field),
                        fallback_units=si_units or None,
                    )
                    if entry:
                        rcm_entry[key] = entry
                if rcm_entry:
                    dp_dict['rcm-data'] = rcm_entry

            # Laminar burning velocity
            if hasattr(dp, 'laminar_burning_velocity_measurement'):
                try:
                    lbv = dp.laminar_burning_velocity_measurement
                    if lbv and lbv.laminar_burning_velocity is not None:
                        lbv_entry = _serialize_quantity(
                            lbv.laminar_burning_velocity_quantity,
                            fallback_value=lbv.laminar_burning_velocity,
                            fallback_units='m/s',
                        )
                        if lbv_entry:
                            dp_dict['laminar-burning-velocity'] = lbv_entry
                except dp.__class__.laminar_burning_velocity_measurement.RelatedObjectDoesNotExist:
                    pass

            measurement = getattr(dp, 'speciation_measurement', None)
            if measurement:
                dp_dict.update(self._speciation_entries(measurement, _serialize_quantity))

            # A value equal to the common one is the same object, which YAML writes as an alias
            # of the common-properties anchor, as in PyKED files
            for key, value in dp_dict.items():
                if key in common_properties and common_properties[key] == value:
                    dp_dict[key] = common_properties[key]

            datapoints.append(dp_dict)
        
        apparatus = dataset.apparatus
        # The export writes the ChemKED 0.5 structure, whatever version the source file gave.
        # Empty keys are left out (PyKED looks up even an empty DOI and then fails), and no
        # value is invented for a missing one: PyKED then reports what the dataset lacks.
        chemked_dict = {
            'file-version': dataset.file_version or 0,
            'chemked-version': CHEMKED_VERSION,
            'file-authors': file_authors,
            'reference': {k: v for k, v in {
                'doi': dataset.reference_doi,
                'authors': ref_authors,
                'journal': dataset.reference_journal,
                'year': dataset.reference_year,
                'volume': dataset.reference_volume,
                'pages': dataset.reference_pages,
                'detail': dataset.reference_detail,
            }.items() if v not in (None, '', [])},
            'experiment-type': f"{dataset.experiment_type}",
            'apparatus': {k: v for k, v in {
                'kind': f"{apparatus.kind}" if apparatus else '',
                'institution': apparatus.institution if apparatus else '',
                'facility': apparatus.facility if apparatus else '',
            }.items() if v},
            'datapoints': datapoints,
        }
        if common_properties:
            chemked_dict['common-properties'] = common_properties

        if dataset.method:
            chemked_dict['method'] = dataset.method

        if dataset.comments:
            comments = dataset.comments
            chemked_dict['comments'] = [comments] if isinstance(comments, str) else list(comments)

        return chemked_dict

    @staticmethod
    def _time_history_uncertainty(history):
        """The uncertainty of a time history as ChemKED writes it ({} when it has none)."""
        if not history.uncertainty_type:
            return {}
        if history.uncertainty_column is not None:
            return {'uncertainty': {
                'type': history.uncertainty_type,
                'column': history.uncertainty_column,
                'units': history.uncertainty_units,
            }}
        return {'uncertainty': {
            'type': history.uncertainty_type, 'value': history.uncertainty_value,
        }}

    @staticmethod
    def _species_identifiers(sp):
        """The identifiers the source file gave for a species (InChI, SMILES or atomic-composition).

        The app derives a SMILES and an atomic composition from an InChI; ChemKED allows only
        one identifier per species, so the derived ones are not written.
        """
        values = {
            'InChI': sp.inchi,
            'SMILES': sp.smiles,
            'atomic-composition': getattr(sp, 'atomic_composition', None),
        }
        return {key: values[key] for key in sp.chemked_identifiers or [] if values.get(key)}

    @staticmethod
    def _species_thermo(sp):
        """The NASA polynomial of a species as ChemKED writes it, or None."""
        try:
            thermo = sp.thermo_data
        except CompositionSpecies.thermo_data.RelatedObjectDoesNotExist:
            return None
        data = [getattr(thermo, f'coeff_{i}') for i in range(1, 15)]
        t_ranges = [thermo.t_range_1, thermo.t_range_2, thermo.t_range_3]
        if any(c is None for c in data) or not all(t_ranges):
            return None

        def number(text):
            try:
                value = float(text)
            except ValueError:
                return text
            return int(value) if value.is_integer() else value

        entry = {'T_ranges': [number(t) for t in t_ranges], 'data': data}
        if thermo.note:
            entry['note'] = thermo.note
        return entry

    @staticmethod
    def _composition_species_entry(sp):
        """A composition species as ChemKED writes it, with the uncertainty of its amount."""
        entry = {'species-name': sp.species_name}
        entry.update(DatasetExportView._species_identifiers(sp))
        thermo = DatasetExportView._species_thermo(sp)
        if thermo:
            entry['thermo'] = thermo
        metadata = {}
        # PyKED cannot read an uncertainty without its type
        if sp.amount_uncertainty_type:
            metadata['uncertainty-type'] = sp.amount_uncertainty_type
            for key, number in (
                ('uncertainty', sp.amount_uncertainty),
                ('upper-uncertainty', sp.amount_upper_uncertainty),
                ('lower-uncertainty', sp.amount_lower_uncertainty),
            ):
                if number is not None:
                    metadata[key] = number
            if sp.amount_uncertainty_sourcetype:
                metadata['uncertainty-sourcetype'] = sp.amount_uncertainty_sourcetype
        if sp.amount_evaluated_standard_deviation is not None:
            metadata['evaluated-standard-deviation'] = sp.amount_evaluated_standard_deviation
        for key, value in (
            ('evaluated-standard-deviation-type', sp.amount_evaluated_standard_deviation_type),
            ('evaluated-standard-deviation-sourcetype', sp.amount_evaluated_standard_deviation_sourcetype),
            ('evaluated-standard-deviation-method', sp.amount_evaluated_standard_deviation_method),
        ):
            if value:
                metadata[key] = value
        entry['amount'] = [sp.amount, metadata] if metadata else [sp.amount]
        return entry

    @classmethod
    def _composition_entry(cls, composition):
        """A composition block as ChemKED writes it."""
        return {
            'kind': str(composition.kind) if composition.kind else 'mole fraction',
            'species': [cls._composition_species_entry(sp) for sp in composition.species.all()],
        }

    @staticmethod
    def _speciation_entries(measurement, serialize_quantity):
        """The speciation keys of a ChemKED 0.5 datapoint, as sync_chemked stored them."""
        entries = {}
        for key, field, _kind in SpeciationMeasurementDatapoint.CHEMKED_QUANTITIES:
            entry = serialize_quantity(getattr(measurement, f'{field}_quantity'))
            if entry:
                entries[key] = entry

        variables = []
        for variable in measurement.independent_variables.all():
            entry = {'name': variable.name, 'units': variable.units}
            if variable.primary is not None:
                entry['primary'] = variable.primary
            for key, value in (
                ('species-name', variable.species_name),
                ('InChI', variable.inchi),
                ('SMILES', variable.smiles),
            ):
                if value:
                    entry[key] = value
            variables.append(entry)
        entries['independent-variables'] = variables

        profiles = []
        for profile in measurement.concentration_profiles.all():
            species = profile.species
            entry = {'species-name': species.species_name if species else ''}
            if species:
                entry.update(DatasetExportView._species_identifiers(species))
            entry['quantity'] = {'units': profile.quantity_units}
            entry['values'] = stored_rows(profile.values)
            uncertainty = profile_uncertainty_block(profile)
            if uncertainty:
                entry['uncertainty'] = [uncertainty]
            profiles.append(entry)
        entries['concentration-profiles'] = profiles

        auxiliary = [
            {
                'type': profile.profile_type,
                'independent': {
                    'name': profile.independent_name,
                    'units': profile.independent_units,
                },
                'quantity': {'units': profile.quantity_units},
                'values': stored_rows(profile.values),
            }
            for profile in measurement.auxiliary_profiles.all()
        ]
        if auxiliary:
            entries['auxiliary-profiles'] = auxiliary

        if measurement.timeshift_target:
            time_shift = {
                'target': measurement.timeshift_target,
                'type': measurement.timeshift_type,
            }
            amount = serialize_quantity(measurement.timeshift_amount_quantity)
            if amount:
                time_shift['amount'] = amount
            entries['time-shift'] = time_shift

        return entries


class DatasetProcessView(View):
    """
    SSE endpoint for processing uploaded files with real-time progress.
    
    This view receives a batch_id from session, processes files one by one,
    and streams progress updates back to the client.
    """
    
    def get(self, request):
        """Stream processing progress via Server-Sent Events."""
        batch_id = request.GET.get('batch_id')
        
        if not batch_id:
            return JsonResponse({'error': 'No batch_id provided'}, status=400)
        
        # Get batch data from session
        batch_key = f'upload_batch_{batch_id}'
        batch_data = request.session.get(batch_key)
        
        if not batch_data:
            return JsonResponse({'error': 'Batch not found or expired'}, status=404)
        
        # Clear session data immediately
        del request.session[batch_key]
        request.session.modified = True
        
        # Create SSE response
        response = StreamingHttpResponse(
            self._process_files_stream(batch_data, request),
            content_type='text/event-stream'
        )
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'  # Disable nginx buffering
        return response
    
    def _process_files_stream(self, batch_data, request):
        """Generator that validates the files, opens one pull request and yields SSE events.

        Nothing is written to the database: the datasets are loaded after the
        pull request is merged.
        """
        from .github_pr_service import GitHubContributionError

        temp_files = batch_data.get('temp_files', [])
        file_format = batch_data.get('file_format', 'auto')
        file_author = batch_data.get('file_author', '')
        file_author_orcid = batch_data.get('file_author_orcid', '')
        run_pyteck = batch_data.get('run_pyteck', False)
        github_username = batch_data.get('github_username', '')
        contribution_description = batch_data.get('contribution_description', '')

        total_files = len(temp_files)
        ready = []
        failed_imports = []

        yield self._sse_event('start', {
            'total': total_files,
            'message': f'Checking {total_files} file(s)...'
        })

        upload_view = DatasetUploadView()
        upload_view.request = request

        for i, file_info in enumerate(temp_files):
            temp_path = file_info['temp_path']
            original_name = file_info['original_name']
            yield self._sse_event('progress', {
                'current': i + 1,
                'total': total_files,
                'percent': round(((i + 0.5) / total_files) * 90, 1),
                'filename': original_name,
                'message': f'Checking {original_name}...'
            })
            try:
                if not os.path.exists(temp_path):
                    raise FileNotFoundError(f'Temporary file not found: {temp_path}')
                item, error = upload_view._prepare_for_review(temp_path, original_name, file_format)
            except Exception as e:
                logger.exception(f"Error checking {original_name}")
                item, error = None, str(e)
            finally:
                if os.path.exists(temp_path):
                    try:
                        os.unlink(temp_path)
                    except Exception:
                        pass

            if error:
                failed_imports.append({'filename': original_name, 'error': error})
                yield self._sse_event('file_complete', {
                    'filename': original_name, 'status': 'failed', 'error': error,
                })
            else:
                ready.append(item)
                yield self._sse_event('file_complete', {
                    'filename': original_name,
                    'status': 'success',
                    'dataset_name': item[0],
                    'datapoints': len(item[1].get('datapoints') or []),
                })

        pr_result, submitted, submission = None, [], None
        if ready:
            yield self._sse_event('progress', {
                'current': total_files,
                'total': total_files,
                'percent': 95,
                'filename': '',
                'message': 'Opening the pull request for review...'
            })
            try:
                pr_result, submitted = submit_for_review(
                    ready, file_author, file_author_orcid, run_pyteck,
                    contribution_description, github_username=github_username,
                )
                yield self._sse_event('pr_created', {
                    'pr_url': pr_result['pr_url'],
                    'pr_number': pr_result['pr_number'],
                    'branch': pr_result['branch'],
                })
                submission = Submission.objects.create(
                    status=Submission.Status.PENDING if not failed_imports else Submission.Status.PARTIAL,
                    successful_imports=submitted,
                    failed_imports=failed_imports,
                    contributor_name=file_author,
                    contributor_orcid=file_author_orcid,
                    pr_url=pr_result.get('pr_url', ''),
                    pr_number=pr_result.get('pr_number'),
                    branch=pr_result.get('branch', ''),
                )
            except (ValueError, GitHubContributionError) as exc:
                yield self._sse_event('pr_error', {'error': f'Not submitted: {exc}'})
            except Exception as exc:
                logger.exception("Failed to open the contribution pull request")
                yield self._sse_event('pr_error', {'error': str(exc)})

        completion_data = {
            'successful': len(submitted),
            'skipped': 0,
            'failed': len(failed_imports),
            'total_datapoints': sum(r['datapoints'] for r in submitted),
            'redirect_url': (
                reverse('chemked_database:submission-status', kwargs={'pk': submission.pk})
                if submission else None
            ),
        }
        if pr_result:
            completion_data['pr_url'] = pr_result['pr_url']
            completion_data['pr_number'] = pr_result['pr_number']
        yield self._sse_event('complete', completion_data)

    def _sse_event(self, event_type, data):
        """Format a Server-Sent Event."""
        return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"


class ClearWizardView(View):
    """Clear the wizard session data."""
    
    def get(self, request):
        """Allow GET for simple link-based clearing."""
        return self._clear_session(request)
    
    def post(self, request):
        return self._clear_session(request)
    
    def _clear_session(self, request):
        if 'chemked_wizard' in request.session:
            del request.session['chemked_wizard']
        messages.info(request, 'Form data cleared.')
        return redirect('chemked_database:dataset-create')


# ------------------------------------------------------------------
# Submission Status
# ------------------------------------------------------------------

class SubmissionStatusView(DetailView):
    """Show the status of a dataset upload submission."""
    model = Submission
    template_name = 'chemked_database/submission_status.html'
    context_object_name = 'submission'


class SubmissionCheckRunsView(View):
    """AJAX endpoint: poll GitHub Actions check runs for a submission's PR.

    Returns check-run status **and** annotations (validation messages)
    so the submission-status page can show the actual CI output inline.
    """

    def get(self, request, pk):
        submission = get_object_or_404(Submission, pk=pk)
        if not submission.pr_number or not submission.branch:
            return JsonResponse({'check_runs': [], 'status': 'no_pr'})

        import requests as http_requests
        from .github_pr_service import GitHubContributionError

        token = getattr(settings, 'GITHUB_TOKEN', '') or os.environ.get('GITHUB_TOKEN', '')
        owner = getattr(settings, 'GITHUB_REPO_OWNER', '') or os.environ.get('GITHUB_REPO_OWNER', '')
        repo = getattr(settings, 'GITHUB_REPO_NAME', 'ChemKED-database') or os.environ.get('GITHUB_REPO_NAME', 'ChemKED-database')

        if not token or not owner:
            return JsonResponse({'check_runs': [], 'status': 'not_configured'})

        headers = {
            'Authorization': f'token {token}',
            'Accept': 'application/vnd.github+json',
        }
        try:
            # Get HEAD SHA of the branch
            ref_resp = http_requests.get(
                f'https://api.github.com/repos/{owner}/{repo}/git/ref/heads/{submission.branch}',
                headers=headers, timeout=10,
            )
            if ref_resp.status_code != 200:
                return JsonResponse({'check_runs': [], 'status': 'branch_not_found'})
            head_sha = ref_resp.json()['object']['sha']

            # Get check runs for that SHA
            checks_resp = http_requests.get(
                f'https://api.github.com/repos/{owner}/{repo}/commits/{head_sha}/check-runs',
                headers=headers, timeout=10,
            )
            if checks_resp.status_code != 200:
                return JsonResponse({'check_runs': [], 'status': 'api_error'})

            data = checks_resp.json()
            runs = []
            for cr in data.get('check_runs', []):
                run = {
                    'id': cr['id'],
                    'name': cr['name'],
                    'status': cr['status'],           # queued, in_progress, completed
                    'conclusion': cr.get('conclusion'),  # success, failure, ...
                    'html_url': cr.get('html_url', ''),
                    'started_at': cr.get('started_at', ''),
                    'completed_at': cr.get('completed_at', ''),
                    'annotations': [],
                    'output_title': '',
                    'output_summary': '',
                }

                # Include output title/summary if available
                output = cr.get('output') or {}
                run['output_title'] = output.get('title') or ''
                run['output_summary'] = output.get('summary') or ''

                # Fetch annotations (actual validation error messages)
                ann_count = output.get('annotations_count', 0)
                if ann_count and cr['status'] == 'completed':
                    try:
                        ann_resp = http_requests.get(
                            f'https://api.github.com/repos/{owner}/{repo}/check-runs/{cr["id"]}/annotations',
                            headers=headers, timeout=10,
                        )
                        if ann_resp.status_code == 200:
                            for a in ann_resp.json():
                                run['annotations'].append({
                                    'level': a.get('annotation_level', ''),   # notice, warning, failure
                                    'message': a.get('message', ''),
                                    'title': a.get('title', ''),
                                    'path': a.get('path', ''),
                                })
                    except http_requests.RequestException:
                        pass  # annotations are best-effort

                runs.append(run)

            # Also fetch workflow run for a link to the full log page
            workflow_url = ''
            try:
                wf_resp = http_requests.get(
                    f'https://api.github.com/repos/{owner}/{repo}/actions/runs?head_sha={head_sha}',
                    headers=headers, timeout=10,
                )
                if wf_resp.status_code == 200:
                    wf_runs = wf_resp.json().get('workflow_runs', [])
                    if wf_runs:
                        workflow_url = wf_runs[0].get('html_url', '')
            except http_requests.RequestException:
                pass

            # Overall status
            if not runs:
                overall = 'pending'
            elif all(r['status'] == 'completed' for r in runs):
                if all(r['conclusion'] == 'success' for r in runs):
                    overall = 'success'
                else:
                    overall = 'failure'
            else:
                overall = 'in_progress'

            return JsonResponse({
                'check_runs': runs,
                'status': overall,
                'workflow_url': workflow_url,
            })
        except http_requests.RequestException as exc:
            logger.warning('GitHub API error checking runs: %s', exc)
            return JsonResponse({'check_runs': [], 'status': 'api_error'})
