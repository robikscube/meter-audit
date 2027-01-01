"""Tests for hardened offline Green Button Download My Data (ESPI XML) parser."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from contracts import (
    EnergyUnit,
    FuelType,
    Granularity,
    ProfileMeterFileInput,
    ToolStatus,
)
from modules.ingestion import (
    FileLoadError,
    SchemaMappingError,
    UnsupportedUnitError,
    parse_green_button_xml,
    profile_meter_file,
    profile_meter_file_tool,
)


def _espi_feed_xml(
    *,
    commodity: int = 1,
    uom: int = 72,
    power_of_ten: int = 0,
    readings: Sequence[tuple[int, int, int | float, int | None]],
    include_links: bool = True,
    tz_offset: int | None = -18000,
    dst_offset: int | None = 3600,
) -> bytes:
    """Build a valid Atom/ESPI XML document for testing."""
    rt_links = (
        '<link rel="self" href="https://api.utility.example/espi/1_1/resource/ReadingType/1"/>'
        if include_links
        else ""
    )
    mr_links = (
        '<link rel="self" href="https://api.utility.example/espi/1_1/resource/MeterReading/1"/>'
        '<link rel="related" href="https://api.utility.example/espi/1_1/resource/ReadingType/1"/>'
        if include_links
        else ""
    )
    ib_links = (
        '<link rel="up" href="https://api.utility.example/espi/1_1/resource/MeterReading/1"/>'
        if include_links
        else ""
    )
    ltp_entry = ""
    if tz_offset is not None:
        ltp_entry = f"""
  <entry>
    <content>
      <LocalTimeParameters xmlns="http://naesb.org/espi">
        <dstOffset>{dst_offset or 0}</dstOffset>
        <tzOffset>{tz_offset}</tzOffset>
      </LocalTimeParameters>
    </content>
  </entry>"""

    ir_xml_parts: list[str] = []
    for start_ep, dur_s, val, quality in readings:
        q_xml = (
            f"<ReadingQuality><quality>{quality}</quality></ReadingQuality>"
            if quality is not None
            else ""
        )
        ir_xml_parts.append(
            f"""
        <IntervalReading>
          <timePeriod>
            <duration>{dur_s}</duration>
            <start>{start_ep}</start>
          </timePeriod>
          <value>{val}</value>
          {q_xml}
        </IntervalReading>"""
        )

    xml_str = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:espi="http://naesb.org/espi">
  <title>Green Button DMD Test Feed</title>
  <entry>
    {rt_links}
    <content>
      <ReadingType xmlns="http://naesb.org/espi">
        <commodity>{commodity}</commodity>
        <powerOfTenMultiplier>{power_of_ten}</powerOfTenMultiplier>
        <uom>{uom}</uom>
      </ReadingType>
    </content>
  </entry>
  <entry>
    {mr_links}
    <content>
      <MeterReading xmlns="http://naesb.org/espi"/>
    </content>
  </entry>{ltp_entry}
  <entry>
    {ib_links}
    <content>
      <IntervalBlock xmlns="http://naesb.org/espi">
        {"".join(ir_xml_parts)}
      </IntervalBlock>
    </content>
  </entry>
</feed>
"""
    return xml_str.encode("utf-8")


def test_parse_us_green_button_electricity_wh_and_multiplier() -> None:
    base_epoch = int(datetime(2024, 1, 1, 0, 0, tzinfo=UTC).timestamp())
    readings = [(base_epoch + h * 3600, 3600, 1500 + h * 100, None) for h in range(24)]
    xml_bytes = _espi_feed_xml(commodity=1, uom=72, power_of_ten=0, readings=readings)

    parsed = parse_green_button_xml(xml_bytes)
    assert parsed.fuel_type == FuelType.ELECTRICITY
    assert parsed.source_unit == "Wh"
    assert parsed.espi_uom == 72
    assert parsed.espi_commodity == 1
    assert parsed.converted_from_power_w is False
    assert len(parsed.readings) == 24
    assert parsed.readings[0].value == pytest.approx(1500.0)
    assert parsed.readings[0].start == datetime(2024, 1, 1, 0, 0, tzinfo=UTC)
    assert parsed.readings[0].end == datetime(2024, 1, 1, 1, 0, tzinfo=UTC)

    # powerOfTenMultiplier=3 -> kWh
    xml_kwh = _espi_feed_xml(commodity=1, uom=72, power_of_ten=3, readings=readings)
    parsed_kwh = parse_green_button_xml(xml_kwh)
    assert parsed_kwh.source_unit == "kWh"
    assert parsed_kwh.readings[0].value == pytest.approx(1500.0)

    # powerOfTenMultiplier=-3 -> Wh scaled by 10^-3
    xml_mwh_neg = _espi_feed_xml(commodity=1, uom=72, power_of_ten=-3, readings=readings)
    parsed_neg = parse_green_button_xml(xml_mwh_neg)
    assert parsed_neg.source_unit == "Wh"
    assert parsed_neg.readings[0].value == pytest.approx(1.5)


def test_parse_ontario_oeb_missing_links_and_power_w_quirk() -> None:
    base_epoch = int(datetime(2024, 3, 1, 0, 0, tzinfo=UTC).timestamp())
    # Ontario distributor quirk: no REST <link> anchors + uom=38 (average Watts)
    readings = [(base_epoch + h * 3600, 3600, 2000, 7 if h == 0 else 14) for h in range(48)]
    xml_bytes = _espi_feed_xml(
        commodity=1,
        uom=38,
        power_of_ten=0,
        readings=readings,
        include_links=False,
        tz_offset=-18000,
    )

    parsed = parse_green_button_xml(xml_bytes)
    assert parsed.fuel_type == FuelType.ELECTRICITY
    assert parsed.converted_from_power_w is True
    assert parsed.source_unit == "Wh"
    # 2000 W * (3600 / 3600) s = 2000 Wh = 2.0 kWh
    assert parsed.readings[0].value == pytest.approx(2000.0)
    assert parsed.readings[0].is_estimated is True
    assert parsed.readings[1].is_estimated is False
    assert parsed.tz_offset_seconds == -18000


def test_parse_ontario_oeb_gas_m3_with_hhv_region_end_to_end(tmp_path: Path) -> None:
    base_epoch = int(datetime(2024, 1, 1, 0, 0, tzinfo=UTC).timestamp())
    readings = [(base_epoch + d * 86400, 86400, 25 + (d % 5), None) for d in range(365)]
    xml_bytes = _espi_feed_xml(
        commodity=7,
        uom=42,  # cubic meters (m3)
        power_of_ten=0,
        readings=readings,
        include_links=False,
    )
    xml_path = tmp_path / "enbridge_on_gas.xml"
    xml_path.write_bytes(xml_bytes)

    profile = profile_meter_file(xml_path, country_code="CA", region_code="ON")
    assert profile.granularity == Granularity.DAILY
    assert profile.detected_unit == EnergyUnit.M3
    assert profile.normalized_series is not None
    assert profile.normalized_series.fuel_type == FuelType.NATURAL_GAS
    assert profile.normalized_series.source_unit == EnergyUnit.M3
    assert profile.normalized_series.hhv_region == "CA-ON"
    expected_factor = 38.80 / 3.6
    assert profile.normalized_series.hhv_factor_kwh_per_unit == pytest.approx(expected_factor)
    assert profile.normalized_series.points[0].value == pytest.approx(25.0 * expected_factor)


def test_parse_us_gas_therms_and_ccf_and_inline_base64() -> None:
    base_epoch = int(datetime(2024, 1, 1, 0, 0, tzinfo=UTC).timestamp())
    readings = [(base_epoch + d * 86400, 86400, 1200, None) for d in range(10)]
    # uom=119 (ft3), powerOfTenMultiplier=0 -> CCF = value / 100 = 12.0 CCF
    xml_bytes = _espi_feed_xml(commodity=7, uom=119, power_of_ten=0, readings=readings)

    parsed = parse_green_button_xml(xml_bytes)
    assert parsed.fuel_type == FuelType.NATURAL_GAS
    assert parsed.source_unit == "ccf"
    assert parsed.readings[0].value == pytest.approx(12.0)

    # Inline base64 via ProfileMeterFileInput
    b64 = base64.b64encode(xml_bytes).decode("ascii")
    out = profile_meter_file_tool(
        ProfileMeterFileInput(
            inline_content_base64=b64,
            filename="us_gas.xml",
            country_code="US",
        )
    )
    assert out.status == ToolStatus.INSUFFICIENT_DATA  # only 10 days
    assert out.profile is not None
    assert out.profile.file_path.startswith("raw/gas_src_")
    assert out.profile.file_path.endswith(".xml")
    assert "us_gas" not in out.profile.file_path
    assert out.profile.detected_unit == EnergyUnit.CCF
    assert out.profile.normalized_series is not None
    assert out.profile.normalized_series.hhv_region == "US"
    # 12 CCF * 1.038 therms/CCF * 29.307107 kWh/therm
    assert out.profile.normalized_series.points[0].value == pytest.approx(
        12.0 * 1.038 * 29.307107017222222, rel=1e-5
    )


def test_multi_commodity_feed_requires_or_uses_fuel_type_hint() -> None:
    base_epoch = int(datetime(2024, 1, 1, 0, 0, tzinfo=UTC).timestamp())
    xml_bytes = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:espi="http://naesb.org/espi">
  <entry>
    <link rel="self" href="/rt/elec"/>
    <content><ReadingType><commodity>1</commodity><uom>72</uom><powerOfTenMultiplier>3</powerOfTenMultiplier></ReadingType></content>
  </entry>
  <entry>
    <link rel="self" href="/rt/gas"/>
    <content><ReadingType><commodity>7</commodity><uom>169</uom><powerOfTenMultiplier>0</powerOfTenMultiplier></ReadingType></content>
  </entry>
  <entry>
    <link rel="self" href="/mr/elec"/>
    <link rel="related" href="/rt/elec"/>
    <content><MeterReading/></content>
  </entry>
  <entry>
    <link rel="self" href="/mr/gas"/>
    <link rel="related" href="/rt/gas"/>
    <content><MeterReading/></content>
  </entry>
  <entry>
    <link rel="up" href="/mr/elec"/>
    <content><IntervalBlock>
      <IntervalReading>
        <timePeriod><start>{base_epoch}</start><duration>86400</duration></timePeriod>
        <value>45</value>
      </IntervalReading>
      <IntervalReading>
        <timePeriod><start>{base_epoch + 86400}</start><duration>86400</duration></timePeriod>
        <value>50</value>
      </IntervalReading>
    </IntervalBlock></content>
  </entry>
  <entry>
    <link rel="up" href="/mr/gas"/>
    <content><IntervalBlock>
      <IntervalReading>
        <timePeriod><start>{base_epoch}</start><duration>86400</duration></timePeriod>
        <value>12</value>
      </IntervalReading>
      <IntervalReading>
        <timePeriod><start>{base_epoch + 86400}</start><duration>86400</duration></timePeriod>
        <value>14</value>
      </IntervalReading>
    </IntervalBlock></content>
  </entry>
</feed>
""".encode()

    with pytest.raises(SchemaMappingError, match="multiple commodities"):
        parse_green_button_xml(xml_bytes)

    elec = parse_green_button_xml(xml_bytes, fuel_type="electricity")
    assert elec.fuel_type == FuelType.ELECTRICITY
    assert elec.readings[0].value == pytest.approx(45.0)

    gas = parse_green_button_xml(xml_bytes, fuel_type="natural_gas")
    assert gas.fuel_type == FuelType.NATURAL_GAS
    assert gas.readings[0].value == pytest.approx(12.0)


@pytest.mark.parametrize(
    "malicious_xml",
    [
        b'<?xml version="1.0"?><!DOCTYPE foo '
        b'[<!ENTITY xxe SYSTEM "file:///etc/passwd">]><feed>&xxe;</feed>',
        b'<?xml version="1.0"?><!DOCTYPE lolz '
        b'[<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]><feed>&lol2;</feed>',
        b'<?xml version="1.0"?><!DOCTYPE feed SYSTEM "http://evil.example/dtd"><feed/>',
    ],
)
def test_xml_security_rejects_dtd_xxe_and_billion_laughs(malicious_xml: bytes) -> None:
    with pytest.raises(FileLoadError, match="forbidden"):
        parse_green_button_xml(malicious_xml)


def test_unsupported_espi_uom_rejected() -> None:
    base_epoch = int(datetime(2024, 1, 1, 0, 0, tzinfo=UTC).timestamp())
    xml_bytes = _espi_feed_xml(
        commodity=1,
        uom=999,
        power_of_ten=0,
        readings=[(base_epoch, 3600, 100, None)],
    )
    with pytest.raises(UnsupportedUnitError, match="Unsupported ESPI ReadingType uom"):
        parse_green_button_xml(xml_bytes)
