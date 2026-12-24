"""Meter data ingestion module: profiling, normalization, flagging, and audit trail."""

from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import (
    FileLoadError,
    IngestionError,
    SchemaMappingError,
    TimestampNormalizationError,
    UnsupportedUnitError,
)
from modules.ingestion.io_loader import RawTable, load_raw_table
from modules.ingestion.profiler import (
    clean_meter_file,
    profile_meter_file,
    profile_meter_file_tool,
)
from modules.ingestion.quality import QualityAssessment, assess_quality_and_sufficiency
from modules.ingestion.schema_mapper import ColumnMapping, extract_unit_from_header, map_columns
from modules.ingestion.timestamps import (
    AlignedRow,
    NormalizedTimeSeriesData,
    normalize_timestamps_and_deduplicate,
)
from modules.ingestion.units import (
    DEFAULT_EIA_THERM_FACTOR_PER_CCF,
    DEFAULT_NRCAN_HHV_KWH_PER_M3,
    NormalizedValuesResult,
    convert_energy_value,
    normalize_unit_token,
    parse_and_normalize_values,
)

__all__ = [
    "DEFAULT_EIA_THERM_FACTOR_PER_CCF",
    "DEFAULT_NRCAN_HHV_KWH_PER_M3",
    "AlignedRow",
    "AuditTrailBuilder",
    "ColumnMapping",
    "FileLoadError",
    "IngestionError",
    "NormalizedTimeSeriesData",
    "NormalizedValuesResult",
    "QualityAssessment",
    "RawTable",
    "SchemaMappingError",
    "TimestampNormalizationError",
    "UnsupportedUnitError",
    "assess_quality_and_sufficiency",
    "clean_meter_file",
    "convert_energy_value",
    "extract_unit_from_header",
    "load_raw_table",
    "map_columns",
    "normalize_timestamps_and_deduplicate",
    "normalize_unit_token",
    "parse_and_normalize_values",
    "profile_meter_file",
    "profile_meter_file_tool",
]
