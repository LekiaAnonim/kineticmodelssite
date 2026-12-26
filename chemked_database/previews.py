"""What the preview of an experimental dataset shows without its page or a download: its
apparatus, conditions, mixture and reference, and the start of its ChemKED YAML.

The YAML is the export of the dataset record (the YAML download) with only its first datapoints,
so a preview costs the same few queries for 5 datapoints as for 500.
"""

from django.db.models import Count, Max, Min

from .models import ExperimentType, IgnitionDelayDatapoint

PREVIEW_DATAPOINTS = 2
YAML_LINES = 60


def conditions(dataset):
    """Count and ranges of the dataset's datapoints, in one query."""
    return dataset.datapoints.aggregate(
        count=Count("pk"),
        min_temp=Min("temperature"), max_temp=Max("temperature"),
        min_pressure=Min("pressure"), max_pressure=Max("pressure"),
        min_phi=Min("equivalence_ratio"), max_phi=Max("equivalence_ratio"),
    )


def ignition_delays(dataset):
    """The range of the ignition delays of an ignition-delay dataset, or None."""
    if dataset.experiment_type != ExperimentType.IGNITION_DELAY:
        return None
    return IgnitionDelayDatapoint.objects.filter(datapoint__dataset=dataset).aggregate(
        min_delay=Min("ignition_delay"), max_delay=Max("ignition_delay"))


def yaml_excerpt(dataset, total_points, lines=YAML_LINES, datapoints=PREVIEW_DATAPOINTS):
    """The first *lines* lines of the dataset's ChemKED YAML written with its first *datapoints*
    datapoints, in file order: {"lines": [(number, text)], "more_lines", "shown_points", "total_points"}."""
    from .views import DatasetExportView

    # The relations the export reads, as its YAML download prefetches them
    points = dataset.datapoints.select_related(
        "temperature_quantity", "pressure_quantity", "equivalence_ratio_quantity", "composition",
    ).prefetch_related(
        "ignition_delay", "composition__species__thermo_data", "time_histories", "volume_history", "rcm_data",
        "speciation_measurement__independent_variables",
        "speciation_measurement__concentration_profiles__species",
        "speciation_measurement__auxiliary_profiles",
    )
    if dataset.experiment_type == ExperimentType.SPECIATION_MEASUREMENT:
        points = points.order_by("pk")
    points = list(points[:datapoints])
    text = DatasetExportView().chemked_yaml(dataset, datapoints=points)
    all_lines = text.splitlines()
    return {
        "lines": list(enumerate(all_lines[:lines], start=1)),
        "more_lines": max(0, len(all_lines) - lines),
        "shown_points": len(points),
        "total_points": total_points,
    }
