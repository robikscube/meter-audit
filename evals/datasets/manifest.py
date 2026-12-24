"""Pinned upstream dataset manifests and shared download/timestamp helpers.

All URLs, Figshare file IDs, byte sizes, and MD5 checksums were verified live
against Figshare API v2, GitHub REST API, and Zenodo REST API. See
``docs/research/evals_research.md`` for full provenance and caveats.
"""

from __future__ import annotations

import hashlib
import math
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

USER_AGENT: Final[str] = "Automated-MV2-Eval-Suite/0.1 (+https://github.com/opendsm/opendsm)"
GIT_LFS_PREFIX: Final[bytes] = b"version https://git-lfs.github.com/spec/v1"
CHUNK_SIZE: Final[int] = 1024 * 1024  # 1 MiB

EVALS_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
DATASETS_ROOT: Final[Path] = Path(__file__).resolve().parent
RAW_ROOT: Final[Path] = DATASETS_ROOT / "raw"
CACHE_ROOT: Final[Path] = DATASETS_ROOT / "cache"
OUTPUTS_ROOT: Final[Path] = EVALS_ROOT / "outputs"


@dataclass(frozen=True, slots=True)
class RemoteFileSpec:
    """Pinned specification for one upstream downloadable file."""

    name: str
    url: str
    relative_path: str
    expected_bytes: int | None = None
    expected_md5: str | None = None
    reject_git_lfs: bool = False


@dataclass(frozen=True, slots=True)
class SyracuseFileSpec:
    """Pinned specification for one Syracuse Figshare 27155988 CSV file."""

    unit_id: str
    period: str  # "before" or "after"
    file_id: int
    filename: str
    expected_bytes: int
    expected_md5: str
    expected_cols: int

    @property
    def url(self) -> str:
        return f"https://ndownloader.figshare.com/files/{self.file_id}"

    @property
    def relative_path(self) -> str:
        return f"{self.period}/{self.filename}"


@dataclass(frozen=True, slots=True)
class BDG2BuildingSpec:
    """Verified default commercial building entry from BDG2 metadata.csv."""

    building_id: str
    site_id: str
    primary_use: str
    sqft: float
    lat: float
    lng: float
    timezone: str


# ---------------------------------------------------------------------------
# Syracuse University Dormitory Retrofit Dataset (doi:10.1038/s41597-025-05166-7)
# Figshare v1: doi:10.6084/m9.figshare.27155988.v1
# ---------------------------------------------------------------------------
SYRACUSE_ARTICLE_ID: Final[int] = 27155988
SYRACUSE_DOI: Final[str] = "10.1038/s41597-025-05166-7"
SYRACUSE_FIGSHARE_DOI: Final[str] = "10.6084/m9.figshare.27155988.v1"
SYRACUSE_API_URL: Final[str] = f"https://api.figshare.com/v2/articles/{SYRACUSE_ARTICLE_ID}"
SYRACUSE_DEFAULT_UNITS: Final[tuple[str, ...]] = ("341_1", "341_2")
SYRACUSE_ALL_UNITS: Final[tuple[str, ...]] = tuple(f"341_{i}" for i in range(1, 9))

SYRACUSE_FILES: Final[tuple[SyracuseFileSpec, ...]] = (
    # Before Retrofit (48 cols, Aug 2021 - May 2022)
    SyracuseFileSpec(
        "341_1",
        "before",
        49643052,
        "All_Files_Combined_341_1.csv",
        148106757,
        "940a425a5d01cb5620af4684244fc8d2",
        48,
    ),
    SyracuseFileSpec(
        "341_2",
        "before",
        49643061,
        "All_Files_Combined_341_2.csv",
        166247523,
        "7b65be776b0ad961aeb2f747ab42ba39",
        48,
    ),
    SyracuseFileSpec(
        "341_3",
        "before",
        49643064,
        "All_Files_Combined_341_3.csv",
        167576403,
        "09f5b12b334207054d27d663943ae169",
        48,
    ),
    SyracuseFileSpec(
        "341_4",
        "before",
        49643055,
        "All_Files_Combined_341_4.csv",
        155495736,
        "668f52f82a6ea18fa894fd7f7ff378e6",
        48,
    ),
    SyracuseFileSpec(
        "341_5",
        "before",
        49643058,
        "All_Files_Combined_341_5.csv",
        155059844,
        "7fdaa817c3ac70ecf2345479001cb6ec",
        48,
    ),
    SyracuseFileSpec(
        "341_6",
        "before",
        49643067,
        "All_Files_Combined_341_6.csv",
        163117782,
        "3f9ca6c35c131cb85fba46c58e0e6677",
        48,
    ),
    SyracuseFileSpec(
        "341_7",
        "before",
        49643070,
        "All_Files_Combined_341_7.csv",
        169289596,
        "97d336e569e37d6dd3105d4a5912f4ce",
        48,
    ),
    SyracuseFileSpec(
        "341_8",
        "before",
        49643073,
        "All_Files_Combined_341_8.csv",
        164322182,
        "d5225815b166a5b8cdffe46b3b62e811",
        48,
    ),
    # After Retrofit (49 cols, Aug 2022 - May 2023)
    SyracuseFileSpec(
        "341_1",
        "after",
        49643085,
        "All_Files_Combined_341_1.csv",
        180892433,
        "2db07cd40fd737890801bf6612155613",
        49,
    ),
    SyracuseFileSpec(
        "341_2",
        "after",
        49643088,
        "All_Files_Combined_341_2.csv",
        180288270,
        "b6bd9eec419fdae15b86efa6f2054d3c",
        49,
    ),
    SyracuseFileSpec(
        "341_3",
        "after",
        49643079,
        "All_Files_Combined_341_3.csv",
        141415942,
        "4527011bcd189a4bae4cbfe95a2803e3",
        49,
    ),
    SyracuseFileSpec(
        "341_4",
        "after",
        49643082,
        "All_Files_Combined_341_4.csv",
        157889170,
        "8df7a642e523eb928d8dd81d1bd34d05",
        49,
    ),
    SyracuseFileSpec(
        "341_5",
        "after",
        49643091,
        "All_Files_Combined_341_5.csv",
        181887224,
        "bd46cb5ddd2f7fb4f46821e4fe35d3e5",
        49,
    ),
    SyracuseFileSpec(
        "341_6",
        "after",
        49643094,
        "All_Files_Combined_341_6.csv",
        180094771,
        "ef925e271702229b3fb05da3cb355d71",
        49,
    ),
    SyracuseFileSpec(
        "341_7",
        "after",
        49643097,
        "All_Files_Combined_341_7.csv",
        182096803,
        "490dbaef9f244e7d05242e042b9631ce",
        49,
    ),
    SyracuseFileSpec(
        "341_8",
        "after",
        49643100,
        "All_Files_Combined_341_8.csv",
        182373365,
        "280f1a12ffe45cdbf63a5240e9f91db2",
        49,
    ),
)


# ---------------------------------------------------------------------------
# Building Data Genome Project 2 (BDG2)
# ---------------------------------------------------------------------------
BDG2_MEDIA_BASE: Final[str] = (
    "https://media.githubusercontent.com/media/buds-lab/building-data-genome-project-2/master/data"
)
BDG2_FILES: Final[tuple[RemoteFileSpec, ...]] = (
    RemoteFileSpec(
        name="metadata",
        url=f"{BDG2_MEDIA_BASE}/metadata/metadata.csv",
        relative_path="metadata.csv",
        reject_git_lfs=True,
    ),
    RemoteFileSpec(
        name="weather",
        url=f"{BDG2_MEDIA_BASE}/weather/weather.csv",
        relative_path="weather.csv",
        reject_git_lfs=True,
    ),
    RemoteFileSpec(
        name="electricity_raw",
        url=f"{BDG2_MEDIA_BASE}/meters/raw/electricity.csv",
        relative_path="electricity.csv",
        reject_git_lfs=True,
    ),
)
BDG2_ZENODO_RECORD_ID: Final[int] = 3887306
BDG2_ZENODO_CONCEPT_DOI: Final[str] = "10.5281/zenodo.3887305"
BDG2_ZENODO_ARCHIVE: Final[RemoteFileSpec] = RemoteFileSpec(
    name="bdg2_zenodo_v1",
    url=(
        f"https://zenodo.org/api/records/{BDG2_ZENODO_RECORD_ID}/files/"
        "buds-lab/building-data-genome-project-2-v1.0.zip/content"
    ),
    relative_path="building-data-genome-project-2-v1.0.zip",
    expected_bytes=595266464,
    expected_md5="44393dc4cf61e84dec105e955368c890",
)

BDG2_DEFAULT_BUILDINGS: Final[tuple[BDG2BuildingSpec, ...]] = (
    BDG2BuildingSpec(
        "Fox_office_Clayton",
        "Fox",
        "Office",
        5258.0,
        33.42442530000004,
        -111.92814039999979,
        "US/Mountain",
    ),
    BDG2BuildingSpec(
        "Peacock_office_Effie",
        "Peacock",
        "Office",
        104667.0,
        40.349999999999966,
        -74.69999999999995,
        "US/Eastern",
    ),
    BDG2BuildingSpec(
        "Robin_office_Gayle",
        "Robin",
        "Office",
        44789.0,
        51.51878965384613,
        -0.1345562307692307,
        "Europe/London",
    ),
)

# Staged for V2 Non-Routine Event (NRE) / change-point testing (not stationary 2016 vs. 2017):
# Rat_office_Adele exhibited a +33.09% year-over-year load shift in 2017 vs. 2016.
BDG2_V2_NRE_STAGING_BUILDINGS: Final[tuple[BDG2BuildingSpec, ...]] = (
    BDG2BuildingSpec(
        "Rat_office_Adele",
        "Rat",
        "Office",
        408000.0,
        38.9035039800032,
        -77.0053494170663,
        "US/Eastern",
    ),
)


# ---------------------------------------------------------------------------
# LBNL RMV2.0 Sample Data
# ---------------------------------------------------------------------------
RMV2_RAW_BASE: Final[str] = "https://raw.githubusercontent.com/LBNL-ETA/RMV2.0/master"
RMV2_HOLIDAYS_FILE: Final[RemoteFileSpec] = RemoteFileSpec(
    name="usa_fed_holidays",
    url=f"{RMV2_RAW_BASE}/inst/extdata/USA_Fed_Holidays.csv",
    relative_path="USA_Fed_Holidays.csv",
    expected_bytes=1574,
)
RMV2_DEFAULT_BUILDINGS: Final[tuple[int, ...]] = (1,)
RMV2_ALL_BUILDINGS: Final[tuple[int, ...]] = (1, 2, 3)


def rmv2_building_files(building_num: int) -> tuple[RemoteFileSpec, RemoteFileSpec]:
    """Return pinned pre/post RemoteFileSpec pair for an RMV2.0 sample building."""
    if building_num not in RMV2_ALL_BUILDINGS:
        raise ValueError(
            f"Unsupported RMV2.0 building_num={building_num}; expected one of {RMV2_ALL_BUILDINGS}"
        )
    return (
        RemoteFileSpec(
            name=f"pre_{building_num}",
            url=f"{RMV2_RAW_BASE}/data/Pre_simu/Data_pre_{building_num}.csv",
            relative_path=f"Data_pre_{building_num}.csv",
        ),
        RemoteFileSpec(
            name=f"post_{building_num}",
            url=f"{RMV2_RAW_BASE}/data/Post_simu/Data_post_{building_num}.csv",
            relative_path=f"Data_post_{building_num}.csv",
        ),
    )


# ---------------------------------------------------------------------------
# OpenDSM Built-In Test Data
# ---------------------------------------------------------------------------
OPENDSM_RAW_BASE: Final[str] = "https://raw.githubusercontent.com/opendsm/opendsm/master"
OPENDSM_CSV_FIXTURE: Final[RemoteFileSpec] = RemoteFileSpec(
    name="daily_model_test_data_csv",
    url=f"{OPENDSM_RAW_BASE}/tests/eemeter/daily_model/test_data.csv",
    relative_path="daily_model_test_data.csv",
    expected_bytes=25214,
)
OPENDSM_HOURLY_PARQUET: Final[RemoteFileSpec] = RemoteFileSpec(
    name="hourly_data_0_parquet",
    url=f"{OPENDSM_RAW_BASE}/data/hourly_data_0.parquet",
    relative_path="hourly_data_0.parquet",
    expected_bytes=7401595,
)
# First 4 full-year (365-day) NREL ComStock treatment meters in hourly_data_0.parquet.
OPENDSM_DEFAULT_TREATMENT_IDS: Final[tuple[int, ...]] = (110596, 120841, 116750, 116756)


# ---------------------------------------------------------------------------
# Shared Helpers
# ---------------------------------------------------------------------------
def raw_dir(dataset: str, base: Path | None = None) -> Path:
    """Return gitignored raw storage path for a named dataset."""
    return (base or RAW_ROOT) / dataset


def cache_dir(dataset: str, base: Path | None = None) -> Path:
    """Return gitignored prepared-cache path for a named dataset."""
    return (base or CACHE_ROOT) / dataset


def md5_file(path: Path) -> str:
    """Compute hexadecimal MD5 digest of a file using streaming reads."""
    digest = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path: Path) -> str:
    """Compute hexadecimal SHA-256 digest of a file using streaming reads."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_git_lfs_pointer(data_or_path: bytes | Path) -> bool:
    """Return True if bytes or file content begins with a Git LFS pointer header."""
    if isinstance(data_or_path, Path):
        with data_or_path.open("rb") as fh:
            head = fh.read(128)
    else:
        head = data_or_path[:128]
    return head.lstrip().startswith(GIT_LFS_PREFIX)


class DownloadError(RuntimeError):
    """Raised when an upstream fetch fails checksum, LFS, or HTTP checks."""


def download_file(
    url: str,
    dest: Path,
    *,
    expected_md5: str | None = None,
    expected_bytes: int | None = None,
    reject_git_lfs: bool = False,
    overwrite: bool = False,
    timeout_s: int = 120,
) -> Path:
    """Stream-download ``url`` to ``dest`` atomically with optional MD5/LFS checks."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not overwrite:
        if reject_git_lfs and is_git_lfs_pointer(dest):
            raise DownloadError(f"Existing file is a Git LFS pointer, not real data: {dest}")
        if expected_md5:
            actual = md5_file(dest)
            if actual.lower() != expected_md5.lower():
                raise DownloadError(
                    f"Existing file MD5 mismatch for {dest}: expected {expected_md5}, got {actual}"
                )
        return dest

    part_path = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.md5()
    bytes_written = 0
    first_chunk_checked = False

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp, part_path.open("wb") as out:
            while True:
                chunk = resp.read(CHUNK_SIZE)
                if not chunk:
                    break
                if not first_chunk_checked:
                    first_chunk_checked = True
                    if reject_git_lfs and is_git_lfs_pointer(chunk):
                        raise DownloadError(
                            f"Refusing Git LFS pointer payload from {url} "
                            "(use media.githubusercontent.com or Zenodo archive instead)."
                        )
                out.write(chunk)
                digest.update(chunk)
                bytes_written += len(chunk)
    except urllib.error.URLError as exc:
        if part_path.exists():
            part_path.unlink()
        raise DownloadError(f"Failed downloading {url}: {exc}") from exc
    except Exception:
        if part_path.exists():
            part_path.unlink()
        raise

    if expected_bytes is not None and bytes_written != expected_bytes:
        part_path.unlink(missing_ok=True)
        raise DownloadError(
            f"Size mismatch downloading {url}: expected {expected_bytes} bytes, got {bytes_written}"
        )

    actual_md5 = digest.hexdigest()
    if expected_md5 and actual_md5.lower() != expected_md5.lower():
        part_path.unlink(missing_ok=True)
        raise DownloadError(
            f"MD5 mismatch downloading {url}: expected {expected_md5}, got {actual_md5}"
        )

    part_path.replace(dest)
    return dest


_TIMESTAMP_FORMATS: Final[tuple[str, ...]] = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%y %H:%M",
    "%m/%d/%y %H:%M:%S",
)


def parse_flexible_timestamp(raw: str) -> datetime:
    """Parse mixed upstream timestamp formats without external dependencies."""
    text = raw.strip()
    if not text:
        raise ValueError("Empty timestamp string")
    for fmt in _TIMESTAMP_FORMATS:
        try:
            return datetime.strptime(text, fmt)  # noqa: DTZ007 — upstream CSVs carry local naive timestamps
        except ValueError:
            continue
    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    return datetime.fromisoformat(iso_candidate)


def parse_optional_float(raw: str | None) -> float | None:
    """Parse numeric CSV cell; return None for blank, NA, null, or NaN tokens."""
    if raw is None:
        return None
    text = raw.strip()
    if not text or text.upper() in {"NA", "N/A", "NULL", "NONE", "NAN"}:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return value
