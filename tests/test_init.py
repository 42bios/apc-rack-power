"""Setup, entities and commands of APC Rack Power."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from pysnmp.hlapi.v3arch.asyncio import Integer32, OctetString, TimeTicks
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import voluptuous as vol

from custom_components.apc_rack_power.const import DOMAIN
from custom_components.apc_rack_power.snmp_client import (
    ApcSnmpAuthError,
    ApcSnmpError,
    ApcSnmpValueError,
    _encode,
)

from .conftest import FakeAgent, make_entry


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} missing"
    return state.state


async def test_ups_entities(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A Smart-UPS SRT with AP9641 card and two temperature probes."""
    agent.use("ups")
    entry = make_entry("UPS")
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    # Legacy host-based unique id is replaced by the card's MAC
    assert entry.unique_id == "28:29:86:00:00:01"

    assert _state(hass, "sensor.ups_output_power") == "228"
    assert _state(hass, "sensor.ups_output_apparent_power") == "279"
    assert _state(hass, "sensor.ups_output_energy") == "1286.82"
    assert _state(hass, "sensor.ups_output_current") == "1.2"
    assert _state(hass, "sensor.ups_battery_charge") == "100"
    assert _state(hass, "sensor.ups_output_source") == "normal"
    assert _state(hass, "sensor.ups_output_status") == "on_line"
    assert _state(hass, "sensor.ups_battery_status") == "normal"
    assert _state(hass, "sensor.ups_self_test_result") == "passed"
    assert _state(hass, "sensor.ups_last_transfer_cause") == "self_test"
    assert _state(hass, "sensor.ups_battery_installed") == "2024-07-12"
    assert _state(hass, "sensor.ups_battery_replacement_due") == "2030-07-11"
    assert _state(hass, "sensor.ups_external_battery_model") == "XBP48RM1U2-LI"
    assert _state(hass, "sensor.ups_port_1_temp_1_temperature") == "25"
    assert _state(hass, "sensor.ups_port_2_temp_2_temperature") == "27"
    assert hass.states.get("sensor.ups_port_1_temp_1_humidity") is None

    assert _state(hass, "binary_sensor.ups_on_battery") == STATE_OFF
    assert _state(hass, "binary_sensor.ups_replace_battery") == STATE_OFF
    assert _state(hass, "binary_sensor.ups_overload") == STATE_OFF
    assert _state(hass, "binary_sensor.ups_ups_communication") == STATE_ON

    assert _state(hass, "switch.ups_outlet_group_1") == STATE_ON
    assert _state(hass, "switch.ups_outlet_group_2") == STATE_OFF
    assert hass.states.get("button.ups_start_self_test") is not None
    assert hass.states.get("button.ups_outlet_group_1_reboot") is not None
    assert _state(hass, "select.ups_alarm_beeper") == "timed"
    # No PDU entities on a UPS
    assert hass.states.get("sensor.ups_phase_current") is None


async def test_pdu_entities(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A switched Rack PDU AP8959EU3 (rPDU2)."""
    agent.use("pdu")
    entry = make_entry("PDU", host="192.0.2.11")
    await _setup(hass, entry)

    assert _state(hass, "sensor.pdu_phase_current") == "1.2"
    assert _state(hass, "sensor.pdu_phase_voltage") == "230"
    assert _state(hass, "sensor.pdu_power") == "220"
    assert _state(hass, "sensor.pdu_energy") == "4801.5"
    assert _state(hass, "sensor.pdu_load") == "5.9"
    assert _state(hass, "sensor.pdu_power_factor") == "0.8"
    assert _state(hass, "sensor.pdu_load_state") == "normal"
    assert _state(hass, "binary_sensor.pdu_overload") == STATE_OFF

    outlets = [state for state in hass.states.async_all("switch")]
    assert len(outlets) == 24
    assert all(state.state == STATE_ON for state in outlets)
    # The UPS-only entities and the legacy tables are not used
    assert hass.states.get("sensor.pdu_output_power") is None
    assert hass.states.get("switch.pdu_outlet_group_1") is None


async def test_outlet_commands(hass: HomeAssistant, agent: FakeAgent) -> None:
    """Switching and rebooting write rPDU2OutletSwitchedControlCommand."""
    agent.use("pdu")
    await _setup(hass, make_entry("PDU", host="192.0.2.11"))

    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.pdu_outlet_3"}, blocking=True)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.pdu_outlet_3"}, blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": "button.pdu_outlet_3_reboot"}, blocking=True)
    command = "1.3.6.1.4.1.318.1.1.26.9.2.4.1.5.3"
    assert agent.writes == [(command, 2), (command, 1), (command, 3)]


async def test_ups_commands(hass: HomeAssistant, agent: FakeAgent) -> None:
    """Self test and beeper write the PowerNet control OIDs."""
    agent.use("ups")
    await _setup(hass, make_entry("UPS"))

    await hass.services.async_call("button", "press", {"entity_id": "button.ups_start_self_test"}, blocking=True)
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.ups_alarm_beeper", "option": "mute"}, blocking=True
    )
    assert agent.writes == [("1.3.6.1.4.1.318.1.1.1.7.2.2.0", 2), ("1.3.6.1.4.1.318.1.1.1.5.2.4.0", 4)]


async def test_write_failure_creates_issue(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A rejected command raises and creates a repair issue."""
    agent.use("pdu")
    entry = make_entry("PDU", host="192.0.2.11")
    await _setup(hass, entry)
    agent.set_error = ApcSnmpError("timeout")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.pdu_outlet_1"}, blocking=True)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"write_failed_{entry.entry_id}")


async def test_battery_replace_issue(hass: HomeAssistant, agent: FakeAgent) -> None:
    """upsAdvBatteryReplaceIndicator = 2 raises a repair issue."""
    agent.use("ups")
    agent.values["1.3.6.1.4.1.318.1.1.1.2.2.4.0"] = 2
    entry = make_entry("UPS")
    await _setup(hass, entry)
    assert _state(hass, "binary_sensor.ups_replace_battery") == STATE_ON
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"battery_replace_{entry.entry_id}")


async def test_unreachable_device_retries(hass: HomeAssistant, agent: FakeAgent) -> None:
    """No answer -> setup is retried."""
    agent.get_error = ApcSnmpError("timeout")
    entry = make_entry("UPS")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_auth_error_starts_reauth(hass: HomeAssistant, agent: FakeAgent) -> None:
    """Rejected SNMPv3 credentials start a reauth flow."""
    agent.get_error = ApcSnmpAuthError("wrong digest")
    entry = make_entry("UPS", snmp_version="v3", v3_username="ha")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(flow["context"]["source"] == "reauth" for flow in hass.config_entries.flow.async_progress())


async def test_migration_moves_credentials(hass: HomeAssistant, agent: FakeAgent) -> None:
    """Entries of 0.3.x kept credentials in the options."""
    agent.use("ups")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="UPS",
        unique_id="192.0.2.10",
        version=1,
        minor_version=1,
        data={
            "host": "192.0.2.10",
            "port": 161,
            "name": "UPS",
            "snmp_version": "v2c",
            "community": "old",
            "scan_interval": 30,
            "pdu_nominal_watts": 0,
        },
        options={"community": "new", "write_community": "private", "scan_interval": 60, "temperature_scale": "celsius"},
    )
    await _setup(hass, entry)
    assert entry.minor_version == 2
    assert entry.data["community"] == "new"
    assert entry.data["write_community"] == "private"
    assert "scan_interval" not in entry.data
    assert entry.options == {"scan_interval": 60}


async def test_unload(hass: HomeAssistant, agent: FakeAgent) -> None:
    """The entry unloads cleanly."""
    agent.use("ups")
    entry = make_entry("UPS")
    await _setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_custom_oid_does_not_shadow_builtin(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A custom OID named like a built-in value gets its own sensor."""
    agent.use("ups")
    entry = make_entry("UPS")
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={"custom_oids": "ups_last_transfer_cause=.1.3.6.1.4.1.318.1.1.1.3.2.5.0"}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, "sensor.ups_last_transfer_cause") == "self_test"
    assert _state(hass, "sensor.ups_custom_ups_last_transfer_cause") == "9"


def _add_nps_guest(agent: FakeAgent) -> None:
    """Clone device, phase and outlet rows of the PDU as NPS module 2."""
    base = "1.3.6.1.4.1.318.1.1.26"
    extra: dict[str, object] = {}
    for oid, value in agent.values.items():
        for table in (f"{base}.2.1.", f"{base}.4.2.1.", f"{base}.4.3.1."):
            if oid.startswith(table) and oid.endswith(".1"):
                extra[oid[:-2] + ".2"] = value
        if oid.startswith(f"{base}.6.3.1.") and oid.endswith(".1"):
            extra[oid[:-2] + ".2"] = value
        for table in (f"{base}.9.2.3.1.", f"{base}.9.2.4.1."):
            if oid.startswith(table):
                prefix, index = oid.rsplit(".", 1)
                extra[f"{prefix}.{int(index) + 24}"] = value
    extra[f"{base}.2.1.2.2"] = 2  # ident module
    extra[f"{base}.2.1.3.2"] = "Rack B"  # name
    extra[f"{base}.2.1.9.2"] = "ZA0000000009"
    extra[f"{base}.6.3.1.2.2"] = 2  # phase row 2 belongs to module 2
    extra[f"{base}.6.3.1.3.2"] = 1  # ... and is its phase 1
    extra[f"{base}.6.3.1.5.2"] = 37  # 3.7 A
    extra[f"{base}.4.3.1.5.2"] = 50  # 500 W
    for outlet in range(25, 49):
        extra[f"{base}.9.2.3.1.2.{outlet}"] = 2
    agent.values.update(extra)


async def test_nps_guest_pdu_gets_own_device(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A chained PDU becomes a sub-device with its own power, phase and outlets."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    agent.use("pdu")
    _add_nps_guest(agent)
    entry = make_entry("PDU", host="192.0.2.11")
    await _setup(hass, entry)

    assert _state(hass, "sensor.pdu_power") == "220"
    assert _state(hass, "sensor.pdu_phase_current") == "1.2"
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    guest = next(d for d in devices if (DOMAIN, f"{entry.entry_id}_module_2") in d.identifiers)
    main = next(d for d in devices if (DOMAIN, entry.entry_id) in d.identifiers)
    assert guest.via_device_id == main.id
    assert guest.name == "PDU Rack B"
    assert guest.serial_number == "ZA0000000009"
    guest_entities = {
        e.unique_id.removeprefix(f"{entry.entry_id}_")
        for e in er.async_entries_for_device(er.async_get(hass), guest.id)
    }
    assert {"m2_pdu_load_watts", "m2_pdu_phase_current", "rpdu2_outlet_25", "rpdu2_outlet_48"} <= guest_entities
    assert "rpdu2_outlet_1" not in guest_entities
    assert _state(hass, "sensor.pdu_rack_b_power") == "500"
    assert _state(hass, "sensor.pdu_rack_b_phase_current") == "3.7"
    assert len(hass.states.async_all("switch")) == 48


async def test_set_oid_service_types(hass: HomeAssistant, agent: FakeAgent) -> None:
    """set_oid writes integers by default and text or time ticks on request."""
    agent.use("ups")
    entry = make_entry("UPS")
    await _setup(hass, entry)
    oid = "1.3.6.1.4.1.318.9.9.9.0"
    call = {"entry_id": entry.entry_id, "oid": f".{oid}"}

    await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": 2}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": "7"}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": "007", "type": "text"}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": "500", "type": "timeticks"}, blocking=True)
    assert agent.writes == [(oid, 2), (oid, 7), (oid, "007"), (oid, 500)]

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": "abc"}, blocking=True)


@pytest.mark.parametrize(
    "data",
    [
        {"value": 2**31},
        {"value": -(2**31) - 1},
        {"value": 2.5},
        {"value": "-1", "type": "timeticks"},
        {"value": 2**32, "type": "timeticks"},
        {"value": "Rack \u20ac", "type": "text"},
        {"value": 1, "oid": "sysName.0"},
        {"value": 1, "oid": "1"},
    ],
)
async def test_set_oid_rejects_invalid_values(hass: HomeAssistant, agent: FakeAgent, data: dict) -> None:
    """Values the SNMP type cannot hold and malformed OIDs are refused before anything is sent."""
    agent.use("ups")
    entry = make_entry("UPS")
    await _setup(hass, entry)
    call = {"entry_id": entry.entry_id, "oid": "1.3.6.1.4.1.318.9.9.9.0", **data}
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "set_oid", call, blocking=True)
    assert agent.writes == []


async def test_set_oid_accepts_range_limits(hass: HomeAssistant, agent: FakeAgent) -> None:
    agent.use("ups")
    entry = make_entry("UPS")
    await _setup(hass, entry)
    oid = "1.3.6.1.4.1.318.9.9.9.0"
    call = {"entry_id": entry.entry_id, "oid": f" {oid} "}
    await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": -(2**31)}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": 4.0}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": 2**32 - 1, "type": "timeticks"}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_oid", {**call, "value": "K\u00fcche", "type": "text"}, blocking=True)
    assert agent.writes == [(oid, -(2**31)), (oid, 4), (oid, 2**32 - 1), (oid, "K\u00fcche")]


async def test_invalid_value_is_no_device_problem(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A value the SNMP type cannot hold is reported to the caller without a repair issue."""
    agent.use("ups")
    entry = make_entry("UPS")
    await _setup(hass, entry)
    agent.set_error = ApcSnmpValueError("bad value")
    with pytest.raises(ServiceValidationError):
        await entry.runtime_data.async_write("1.3.6.1.4.1.318.9.9.9.0", 1)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"write_failed_{entry.entry_id}") is None


@pytest.mark.parametrize(
    ("syntax", "value"),
    [(Integer32, 2**31), (TimeTicks, -1), (OctetString, "Rack \u20ac")],
)
def test_encode_wraps_asn1_errors(syntax: type, value: object) -> None:
    with pytest.raises(ApcSnmpValueError):
        _encode(syntax, value)


async def test_output_power_prefers_powernet(hass: HomeAssistant, agent: FakeAgent) -> None:
    """Some cards answer 0 W in the UPS-MIB although the PowerNet-MIB has the real value."""
    agent.use("ups")
    agent.values["1.3.6.1.2.1.33.1.4.4.1.4.1"] = 0
    agent.values["1.3.6.1.4.1.318.1.1.1.4.2.8.0"] = 120
    await _setup(hass, make_entry())
    assert _state(hass, "sensor.ups_output_power") == "120"


@pytest.mark.parametrize("powernet", [None, -1])
async def test_output_power_falls_back_to_ups_mib(hass: HomeAssistant, agent: FakeAgent, powernet: int | None) -> None:
    """Without a PowerNet value the UPS-MIB value is used."""
    agent.use("ups")
    agent.values["1.3.6.1.2.1.33.1.4.4.1.4.1"] = 95
    agent.values["1.3.6.1.4.1.318.1.1.1.4.2.8.0"] = powernet
    await _setup(hass, make_entry())
    assert _state(hass, "sensor.ups_output_power") == "95"
