"""Meter data ingestion module: profiling, normalization, PDF extraction, and audit trail."""

from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import (
    FileLoadError,
    IngestionError,
    PdfExtractionError,
    SchemaMappingError,
    TimestampNormalizationError,
    UnsupportedUnitError,
)
from modules.ingestion.io_loader import RawTable, load_raw_table
from modules.ingestion.pdf_extractor import (
    DEFAULT_RENDER_DPI,
    ExtractedBillRow,
    PdfExtractionResult,
    VlmPageExtractor,
    extract_utility_bill_pdf,
    pdf_result_to_dataframe,
    redact_account_numbers,
    render_pdf_pages,
)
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
    "DEFAULT_RENDER_DPI",
    "AlignedRow",
    "AuditTrailBuilder",
    "ColumnMapping",
    "ExtractedBillRow",
    "FileLoadError",
    "IngestionError",
    "NormalizedTimeSeriesData",
    "NormalizedValuesResult",
    "PdfExtractionError",
    "PdfExtractionResult",
    "QualityAssessment",
    "RawTable",
    "SchemaMappingError",
    "TimestampNormalizationError",
    "UnsupportedUnitError",
    "VlmPageExtractor",
    "assess_quality_and_sufficiency",
    "clean_meter_file",
    "convert_energy_value",
    "extract_unit_from_header",
    "extract_utility_bill_pdf",
    "load_raw_table",
    "map_columns",
    "normalize_timestamps_and_deduplicate",
    "normalize_unit_token",
    "parse_and_normalize_values",
    "pdf_result_to_dataframe",
    "profile_meter_file",
    "profile_meter_file_tool",
    "redact_account_numbers",
    "render_pdf_pages",
]
