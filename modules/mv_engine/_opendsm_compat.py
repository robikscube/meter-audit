"""Idempotent compatibility loader for ``opendsm 1.2.7`` on Python 3.13 / NumPy 2.5.

All deterministic M&V calculations are performed exclusively by ``opendsm``.
This module applies two minimal, strictly scoped runtime compatibility shims
documented in ``docs/research/mv_engine_research.md`` (Section 3.5):

1. ``multimethod 2.1`` + ``scikit-fda 0.10.1`` metaclass conflict during eager
   ``opendsm`` imports (``subtype`` vs. ``typing_extensions._ProtocolMeta``).
2. ``numpy 2.5`` returning ``complex128`` (with zero imaginary parts) from
   ``np.linalg.eig`` for real symmetric 2x2 covariance matrices in
   ``opendsm.eemeter.models.daily.utilities.ellipsoid_test.confidence_ellipse``.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from typing import Any

_COMPAT_PATCHED = False
_RUNTIME_CACHE: OpenDSMRuntime | None = None


@dataclass(frozen=True)
class OpenDSMRuntime:
    """Loaded ``opendsm`` classes and metadata."""

    opendsm_version: str
    DailyModel: Any
    DailyBaselineData: Any
    DailyReportingData: Any
    BillingModel: Any
    BillingBaselineData: Any
    BillingReportingData: Any
    HourlyModel: Any
    HourlyBaselineData: Any
    HourlyReportingData: Any
    HourlyNonSolarSettings: Any
    BaselineMetrics: Any
    ReportingMetrics: Any
    ModelChoice: Any
    DataSufficiencyError: type[Exception]
    DisqualifiedModelError: type[Exception]


def ensure_opendsm_compat() -> None:
    """Apply idempotent runtime compatibility shims before importing ``opendsm``."""
    global _COMPAT_PATCHED
    if _COMPAT_PATCHED:
        return

    os.environ.setdefault("MPLCONFIGDIR", tempfile.gettempdir())

    import multimethod
    import numpy as np

    orig_new: Any = multimethod.subtype.__new__
    meta_cache: dict[tuple[type, ...], type] = {}

    def _compat_subtype_new(cls: type, tp: Any) -> Any:
        try:
            return orig_new(cls, tp)
        except TypeError as exc:
            if "metaclass conflict" not in str(exc):
                raise
            origin = multimethod.get_origin(tp) or tp  # type: ignore[no-untyped-call]
            args = tuple(map(cls, multimethod.get_args(tp)))
            bases = (origin,)
            base_metas = tuple(
                dict.fromkeys(type(b) for b in bases if not issubclass(cls, type(b)))
            )
            key = (cls, *base_metas)
            combined = meta_cache.get(key)
            if combined is None:
                combined = type(f"_{cls.__name__}_compat", key, {})
                meta_cache[key] = combined
            namespace = {"__origin__": origin, "__args__": args}
            return type.__new__(combined, str(tp), bases, namespace)

    if getattr(multimethod.subtype.__new__, "__name__", "") != "_compat_subtype_new":
        multimethod.subtype.__new__ = staticmethod(_compat_subtype_new)  # type: ignore[method-assign]

    from opendsm.eemeter.models.daily.utilities import ellipsoid_test  # type: ignore[import-untyped]

    orig_eig = np.linalg.eig
    orig_conf = ellipsoid_test.confidence_ellipse

    def _compat_eig(a: Any) -> tuple[Any, Any]:
        w, v = orig_eig(a)
        if np.iscomplexobj(w) and np.all(np.isreal(w)):
            w = w.real
        if np.iscomplexobj(v) and np.all(np.isreal(v)):
            v = v.real
        return w, v

    def _compat_confidence_ellipse(*args: Any, **kwargs: Any) -> Any:
        prev = ellipsoid_test.np.linalg.eig
        ellipsoid_test.np.linalg.eig = _compat_eig
        try:
            return orig_conf(*args, **kwargs)
        finally:
            ellipsoid_test.np.linalg.eig = prev

    if getattr(orig_conf, "__name__", "") != "_compat_confidence_ellipse":
        ellipsoid_test.confidence_ellipse = _compat_confidence_ellipse

    _COMPAT_PATCHED = True


def load_opendsm_runtime() -> OpenDSMRuntime:
    """Return cached ``opendsm`` runtime handles with compatibility shims active."""
    global _RUNTIME_CACHE
    if _RUNTIME_CACHE is not None:
        return _RUNTIME_CACHE

    ensure_opendsm_compat()

    import opendsm  # type: ignore[import-untyped]
    from opendsm.common.metrics import (  # type: ignore[import-untyped]
        BaselineMetrics,
        ModelChoice,
        ReportingMetrics,
    )
    from opendsm.eemeter.common.exceptions import (  # type: ignore[import-untyped]
        DataSufficiencyError,
        DisqualifiedModelError,
    )
    from opendsm.eemeter.models.billing import (  # type: ignore[import-untyped]
        BillingBaselineData,
        BillingModel,
        BillingReportingData,
    )
    from opendsm.eemeter.models.daily import (  # type: ignore[import-untyped]
        DailyBaselineData,
        DailyModel,
        DailyReportingData,
    )
    from opendsm.eemeter.models.hourly import (  # type: ignore[import-untyped]
        HourlyBaselineData,
        HourlyModel,
        HourlyNonSolarSettings,
        HourlyReportingData,
    )

    _RUNTIME_CACHE = OpenDSMRuntime(
        opendsm_version=str(opendsm.__version__),
        DailyModel=DailyModel,
        DailyBaselineData=DailyBaselineData,
        DailyReportingData=DailyReportingData,
        BillingModel=BillingModel,
        BillingBaselineData=BillingBaselineData,
        BillingReportingData=BillingReportingData,
        HourlyModel=HourlyModel,
        HourlyBaselineData=HourlyBaselineData,
        HourlyReportingData=HourlyReportingData,
        HourlyNonSolarSettings=HourlyNonSolarSettings,
        BaselineMetrics=BaselineMetrics,
        ReportingMetrics=ReportingMetrics,
        ModelChoice=ModelChoice,
        DataSufficiencyError=DataSufficiencyError,
        DisqualifiedModelError=DisqualifiedModelError,
    )
    return _RUNTIME_CACHE
