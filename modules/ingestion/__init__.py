"""Meter data ingestion module: profiling, Green Button XML, PDF extraction, and audit trail."""

from modules.ingestion.audit import AuditTrailBuilder
from modules.ingestion.exceptions import (
    FileLoadError,
    IngestionError,
    PdfExtractionError,
    SchemaMappingError,
    TimestampNormalizationError,
    UnsupportedUnitError,
)
from modules.ingestion.green_button import (
    MAX_GREEN_BUTTON_XML_BYTES,
    GreenButtonParseResult,
    GreenButtonReading,
    green_button_result_to_dataframe,
    parse_green_button_xml,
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
from modules.ingestion.pii_scrubber import (
    PII_TOKEN_MAP_REL_PATH,
    PiiCategory,
    PiiTokenizer,
    build_pii_redaction_summary,
    load_or_create_tokenizer,
    persist_pii_token_map,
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
    PROVINCIAL_GAS_HHV_MJ_PER_M3,
    REGION_GAS_HHV_KWH_PER_M3,
    NormalizedValuesResult,
    convert_energy_value,
    get_regional_hhv_kwh_per_m3,
    normalize_unit_token,
    parse_and_normalize_values,
    resolve_hhv_region,
)

__all__ = [
    "DEFAULT_EIA_THERM_FACTOR_PER_CCF",
    "DEFAULT_NRCAN_HHV_KWH_PER_M3",
    "DEFAULT_RENDER_DPI",
    "MAX_GREEN_BUTTON_XML_BYTES",
    "PII_TOKEN_MAP_REL_PATH",
    "PROVINCIAL_GAS_HHV_MJ_PER_M3",
    "REGION_GAS_HHV_KWH_PER_M3",
    "AlignedRow",
    "AuditTrailBuilder",
    "ColumnMapping",
    "ExtractedBillRow",
    "FileLoadError",
    "GreenButtonParseResult",
    "GreenButtonReading",
    "IngestionError",
    "NormalizedTimeSeriesData",
    "NormalizedValuesResult",
    "PdfExtractionError",
    "PdfExtractionResult",
    "PiiCategory",
    "PiiTokenizer",
    "QualityAssessment",
    "RawTable",
    "SchemaMappingError",
    "TimestampNormalizationError",
    "UnsupportedUnitError",
    "VlmPageExtractor",
    "assess_quality_and_sufficiency",
    "build_pii_redaction_summary",
    "clean_meter_file",
    "convert_energy_value",
    "extract_unit_from_header",
    "extract_utility_bill_pdf",
    "get_regional_hhv_kwh_per_m3",
    "green_button_result_to_dataframe",
    "load_or_create_tokenizer",
    "load_raw_table",
    "map_columns",
    "normalize_timestamps_and_deduplicate",
    "normalize_unit_token",
    "parse_and_normalize_values",
    "parse_green_button_xml",
    "pdf_result_to_dataframe",
    "persist_pii_token_map",
    "profile_meter_file",
    "profile_meter_file_tool",
    "redact_account_numbers",
    "render_pdf_pages",
    "resolve_hhv_region",
]
