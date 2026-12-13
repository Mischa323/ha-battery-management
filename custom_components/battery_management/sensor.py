"""Sensor entities: the control setpoint, the status, and a per-unit target."""
from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    PERCENTAGE,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    ASSISTANT_STATES,
    DOMAIN,
    EXPECTED_LEAD_HOURS,
    PERIOD_DAY,
    PERIOD_MONTH,
    PERIOD_WEEK,
    PHASE_DETECT_STATES,
    POLICIES,
    TRADE_STATES,
)
from .coordinator import BatteryCoordinator, UnitConfig
from .phases import legs_of


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: BatteryCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            SetpointSensor(coordinator, entry),
            StatusSensor(coordinator, entry),
            ActivePolicySensor(coordinator, entry),
            MinutesToFullSensor(coordinator, entry),
            SolarRemainingSensor(coordinator, entry),
            ChargeCeilingSensor(coordinator, entry),
            PlanSensor(coordinator, entry),
            ExpectedSocSensor(coordinator, entry),
            CurrentPriceSensor(coordinator, entry),
            MarketPriceSensor(coordinator, entry),
            UntaxedPriceSensor(coordinator, entry),
            GasPriceSensor(coordinator, entry),
            GasUntaxedPriceSensor(coordinator, entry),
            GridObservedSensor(coordinator, entry),
            GridUsedSensor(coordinator, entry),
            OtherControllerSensor(coordinator, entry),
            FuseHeadroomSensor(coordinator, entry),
            PhaseDetectionSensor(coordinator, entry),
            ChargedTotalSensor(coordinator, entry),
            ChargedFromGridSensor(coordinator, entry),
            ChargedTodaySensor(coordinator, entry),
            ChargedFromGridTodaySensor(coordinator, entry),
            ChargedThisWeekSensor(coordinator, entry),
            ChargedFromGridThisWeekSensor(coordinator, entry),
            ChargedThisMonthSensor(coordinator, entry),
            ChargedFromGridThisMonthSensor(coordinator, entry),
            SavingsTodaySensor(coordinator, entry),
            SavingsThisMonthSensor(coordinator, entry),
            SavingsTotalSensor(coordinator, entry),
            PaybackSensor(coordinator, entry),
            BaseLoadSensor(coordinator, entry),
            TradeStatusSensor(coordinator, entry),
            AiAdviceSensor(coordinator, entry),
            AiAssistantSensor(coordinator, entry),
            AiProfileSensor(coordinator, entry),
            PlanWordsSensor(coordinator, entry),
            ChangesSensor(coordinator, entry),
        ]
        + [
            entity
            for index, unit in enumerate(coordinator.units)
            for entity in (
                UnitTargetSensor(coordinator, entry, index, unit),
                UnitPhaseSensor(coordinator, entry, index, unit),
            )
        ]
    )


class _BaseSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: BatteryCoordinator, entry: ConfigEntry) -> None:
        self.coordinator = coordinator
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Battery Management",
            manufacturer="Battery Management",
        )

    async def async_added_to_hass(self) -> None:
        self.coordinator.async_add_listener(self.async_write_ha_state)


class SetpointSensor(_BaseSensor):
    _attr_name = "Setpoint"
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:sine-wave"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_setpoint"

    @property
    def native_value(self) -> int:
        # positive = total discharge, negative = total charge
        return int(round(self.coordinator.setpoint))


class StatusSensor(_BaseSensor):
    _attr_name = "Status"
    _attr_icon = "mdi:state-machine"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_status"

    @property
    def native_value(self) -> str:
        return self.coordinator.status

    @property
    def extra_state_attributes(self) -> dict:
        # the first place anyone looks, so do not make them hunt for this
        return {
            "dry_run": self.coordinator.dry_run,
            "suppressed_commands": self.coordinator.suppressed_commands,
        }


class ActivePolicySensor(_BaseSensor):
    """Why the coordinator is doing what it is doing, right now.

    Once there is more than one rule that can hold the packs back, "the battery
    just sits there" becomes an unanswerable question at a site you do not live
    at. This turns it into a readable state instead of a log dig.
    """

    _attr_translation_key = "active_policy"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = POLICIES
    _attr_icon = "mdi:help-circle-outline"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_active_policy"

    @property
    def native_value(self) -> str:
        return self.coordinator.active_policy


class MinutesToFullSensor(_BaseSensor):
    """How long a fast charge would take from right now.

    Unavailable until the empty-to-full time has been measured and entered - a
    "be full by 18:00" built on a guessed duration is worse than none at all.

    The integration does the arithmetic because it knows the state of charge and
    the limits; deciding *when* to act is left to an automation, the same split
    as the schedule blueprints.
    """

    _attr_name = "Fast charge duration"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:battery-clock"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_minutes_to_full"

    @property
    def available(self) -> bool:
        return self.coordinator.minutes_to_full() is not None

    @property
    def native_value(self) -> int | None:
        return self.coordinator.minutes_to_full()


class _GridSensor(_BaseSensor):
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT


class GridObservedSensor(_GridSensor):
    """The meter reading as the coordinator actually read it.

    A mirror of your own P1 sensor, and that is the point: it proves the right
    entity was picked, that it parses, and that the sign convention matches
    (+ import). If this disagrees with your meter, nothing downstream can be
    trusted. Goes unavailable the moment the meter cannot be read, which is the
    fastest way to notice.
    """

    _attr_translation_key = "grid_observed"
    _attr_icon = "mdi:transmission-tower"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_grid_observed"

    @property
    def available(self) -> bool:
        return self.coordinator.last_grid_observed is not None

    @property
    def native_value(self):
        return self.coordinator.last_grid_observed


class GridUsedSensor(_GridSensor):
    """What it actually regulated against.

    Equal to the reading above when live. During a shadow run it is the
    reconstruction - the meter as it would read if this coordinator were in
    charge instead of the site's own automations - and comparing the two is how
    you check the reconstruction is sane.
    """

    _attr_translation_key = "grid_used"
    _attr_icon = "mdi:transmission-tower-import"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_grid_used"

    @property
    def available(self) -> bool:
        return self.coordinator.last_grid_used is not None

    @property
    def native_value(self):
        return self.coordinator.last_grid_used


class OtherControllerSensor(_GridSensor):
    """What the packs are being told to do by whoever is in charge.

    Only meaningful during a shadow run: it is read back from the target and
    flow entities, so it is the *other* system's command. Signed like our own
    targets, + discharging.
    """

    _attr_translation_key = "other_controller"
    _attr_icon = "mdi:account-arrow-left"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_other_controller"

    @property
    def available(self) -> bool:
        return self.coordinator.last_other_power is not None

    @property
    def native_value(self):
        return self.coordinator.last_other_power


class SolarRemainingSensor(_BaseSensor):
    """Sun still to come today. What the buy ceiling is computed from."""

    _attr_translation_key = "solar_remaining"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:weather-sunny"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_solar_remaining"

    @property
    def available(self) -> bool:
        return self.coordinator.solar_remaining() is not None

    @property
    def native_value(self):
        return self.coordinator.solar_remaining()

    @property
    def extra_state_attributes(self) -> dict:
        # the parts, so "0 kWh remaining" can be told apart from a sensor that
        # simply is not reading
        return self.coordinator.solar_breakdown()


class ChargeCeilingSensor(_BaseSensor):
    """How full it is worth buying to, after the hand-set bounds.

    Unavailable until the empty-to-full time is measured: without a capacity
    there is no way to turn kWh of expected sun into a percentage.
    """

    _attr_translation_key = "charge_ceiling"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:battery-arrow-up"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charge_ceiling"

    @property
    def available(self) -> bool:
        return self.coordinator.charge_ceiling() is not None

    @property
    def native_value(self):
        ceiling = self.coordinator.charge_ceiling()
        return None if ceiling is None else round(ceiling)

    @property
    def extra_state_attributes(self):
        """Why the ceiling is where it is.

        The number on its own invites the wrong reading - "it stopped buying at
        45 %" looks like a setting rather than a forecast being trusted. These
        two say how much of that forecast is expected to reach a pack, and on
        how many measured days that expectation rests. Empty means no
        measurement yet and the whole forecast is being reserved for.
        """
        share, days = self.coordinator.solar_capture()
        # The state is today's ceiling. While a cheaper window after the peak
        # is holding the purchase back, the packs stop lower until then - and
        # that is worth graphing too, so it is here rather than lost.
        held = self.coordinator.held_ceiling()
        return {
            "solar_remaining_kwh": self.coordinator.solar_remaining(),
            "solar_capture_share": None if share is None else round(share, 3),
            "solar_capture_days": days,
            "held_to": None if held is None else held["held_to"],
            "held_until": None if held is None else held["until"].isoformat(),
        }


class PlanSensor(_BaseSensor):
    """Today's intentions, for a dashboard to render.

    A summary of the inputs and the hours they pick out - not a prediction of
    the setpoint. That depends on the house minute by minute, and a graph
    claiming otherwise would look authoritative and be wrong.
    """

    _attr_translation_key = "plan"
    _attr_icon = "mdi:calendar-clock"
    #: Two days of quarters is some 50 kB of attributes, and the recorder
    #: refuses anything over 16: it stored none of them and said so in the
    #: log. The cards read the live state; history has no use for the series.
    _unrecorded_attributes = frozenset({"hours", "forecast", "cheap_hours", "dear_hours"})

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_plan"

    @property
    def native_value(self) -> str:
        plan = self.coordinator.plan()
        if not plan["has_prices"]:
            return "no prices"
        return f"{len(plan['cheap_hours'])} cheap, {len(plan['dear_hours'])} dear"

    @property
    def extra_state_attributes(self) -> dict:
        return self.coordinator.plan()


class ExpectedSocSensor(_BaseSensor):
    """The charge the forecast expected for now, a few hours before.

    Asked for on 10 November: "waarom kan ik net als een entiteit in HA niet
    de grafiek van de verwacht accu niveau openen". As a sensor its history is
    the expected line, which Home Assistant draws and keeps like any other -
    beside the packs' own charge it shows whether they run above or below
    what was expected.
    """

    _attr_translation_key = "expected_soc"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:battery-clock"
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_expected_soc"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.coordinator.expected_entity_id = self.entity_id

    @property
    def native_value(self):
        return self.coordinator.expected_now()

    @property
    def extra_state_attributes(self) -> dict:
        expected = self.coordinator.expected_now()
        actual = self.coordinator.actual_soc()
        return {
            "actual_soc": actual,
            "deviation": (
                None if expected is None or actual is None else round(actual - expected, 1)
            ),
            "lead_hours": EXPECTED_LEAD_HOURS,
        }


class CurrentPriceSensor(_BaseSensor):
    """What this hour costs. The first thing anyone looks for, and it was
    only reachable by reading an attribute of the Plan sensor."""

    _attr_name = "Current price"
    _attr_native_unit_of_measurement = "EUR/kWh"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _attr_icon = "mdi:cash-clock"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_current_price"

    @property
    def available(self) -> bool:
        return self.coordinator.current_price() is not None

    @property
    def native_value(self) -> float | None:
        now = self.coordinator.current_price()
        return None if now is None else now["price"]

    @property
    def extra_state_attributes(self) -> dict:
        now = self.coordinator.current_price()
        if now is None:
            return {}
        # the role is the same one the chart colours by, so a dashboard never
        # has to invent its own idea of "expensive"
        return {k: v for k, v in now.items() if k != "price"}


class MarketPriceSensor(_BaseSensor):
    """The exchange price this hour, without tax or markup.

    For the Energy dashboard: import is billed all-in, export is not, so the
    two want different entities. What a supplier pays back is calculated from
    this - check your own contract for what they add or take off.
    """

    _attr_name = "Market price"
    _attr_native_unit_of_measurement = "EUR/kWh"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _attr_icon = "mdi:transmission-tower-export"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_market_price"

    @property
    def available(self) -> bool:
        return self.coordinator.current_market_price() is not None

    @property
    def native_value(self) -> float | None:
        return self.coordinator.current_market_price()


class UntaxedPriceSensor(_BaseSensor):
    """This hour's price without the energy tax.

    What Frank's app shows as "het dynamische deel": the tax is the same every
    hour and billed apart, so the app leaves it out and the all-in price here
    does not. Point the Energy dashboard at this one to make the two agree -
    and remember that the tax is still paid, on the invoice.
    """

    _attr_translation_key = "untaxed_price"
    _attr_native_unit_of_measurement = "EUR/kWh"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _attr_icon = "mdi:cash-minus"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_untaxed_price"

    @property
    def available(self) -> bool:
        return self.coordinator.current_untaxed_price() is not None

    @property
    def native_value(self) -> float | None:
        return self.coordinator.current_untaxed_price()


class _GasSensor(_BaseSensor):
    """Gas, for the Energy dashboard. Nothing in the control loop reads it."""

    _attr_native_unit_of_measurement = "EUR/m³"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _attr_icon = "mdi:fire"

    def _value(self) -> float | None:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        return self._value() is not None

    @property
    def native_value(self) -> float | None:
        return self._value()


class GasPriceSensor(_GasSensor):
    """This gas day's all-in price, what the Energy dashboard bills gas at."""

    _attr_translation_key = "gas_price"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_gas_price"

    def _value(self) -> float | None:
        return self.coordinator.current_gas_price()


class GasUntaxedPriceSensor(_GasSensor):
    """The gas price without the energy tax, to agree with Frank's app."""

    _attr_translation_key = "gas_untaxed_price"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_gas_untaxed_price"

    def _value(self) -> float | None:
        return self.coordinator.current_gas_untaxed_price()


class _ChargedSensor(_BaseSensor):
    """A cumulative kilowatt-hour counter kept by the coordinator.

    Energy, not power, so Home Assistant records it as a total and it can go
    straight onto the Energy dashboard. TOTAL_INCREASING because it only ever
    goes up: nothing resets it but a reinstall. For a monthly figure use the
    `…_this_month` pair below - counted here rather than left to a
    `utility_meter` helper, because that would be per-site YAML carrying each
    house's own entity ids, and this is installed at several sites from one
    repo.

    Deliberately **unavailable** rather than 0 while no pack has a charging
    power sensor configured. Zero is a measurement, and a graph flat at zero
    reads as "nothing was charged" rather than "nobody is counting" - the same
    reasoning that leaves minutes-to-full unavailable without a measured
    charge time.
    """

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 2

    @property
    def available(self) -> bool:
        return self.coordinator.counts_charge_energy


class ChargedTotalSensor(_ChargedSensor):
    _attr_name = "Charged"
    _attr_icon = "mdi:battery-plus-variant"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charged"

    @property
    def native_value(self) -> float:
        return round(self.coordinator.charged_wh / 1000.0, 3)


class ChargedFromGridSensor(_ChargedSensor):
    """The bought half. Whatever is left over came off the roof.

    The sun is published as the remainder rather than counted separately, so
    the two halves always add up to the total that really went in - two
    independent counters would drift apart within a day, and then the split
    would be a split of something that is not the whole.
    """

    _attr_name = "Charged from grid"
    _attr_icon = "mdi:transmission-tower-import"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charged_from_grid"

    @property
    def native_value(self) -> float:
        return round(self.coordinator.charged_grid_wh / 1000.0, 3)

    @property
    def extra_state_attributes(self) -> dict:
        solar = max(self.coordinator.charged_wh - self.coordinator.charged_grid_wh, 0.0)
        return {"charged_from_solar_kwh": round(solar / 1000.0, 3)}


class _PeriodChargedSensor(_ChargedSensor):
    """The same measurement, over one calendar period.

    `TOTAL` rather than `TOTAL_INCREASING`, paired with `last_reset`. That pair
    is how Home Assistant is told "a drop to nought here is a new period, not a
    broken sensor" - without it the statistics engine would read every 1st of
    the month, and every Monday, and every midnight, as a meter that had been
    replaced, and the long-term sums would be wrong in a way that only shows up
    much later on a figure nobody can check by eye.

    Three lengths of the *same* accumulation, not three measurements - the
    coordinator counts once and these read it at day, week and month. The
    lifetime counters stay exactly as they were; they are the ones the Energy
    dashboard wants, and none of this replaces them.
    """

    _attr_state_class = SensorStateClass.TOTAL
    #: which period this one reads, from `const.PERIODS`
    _period: str

    @property
    def last_reset(self):
        return self.coordinator.period_started_at(self._period)


class _PeriodTotalSensor(_PeriodChargedSensor):
    """A period's total, carrying the periods before it as attributes.

    The history rides on the total rather than being published as its own
    state, because it is a record and not a measurement: it changes once per
    period, and Home Assistant stores an unchanged attribute set once however
    many state rows point at it. All three figures of every closed period are
    in the one dict, so a period can never be read with its total from one
    place and its grid share from another.
    """

    _attr_icon = "mdi:battery-plus-variant"

    @property
    def native_value(self) -> float:
        return self.coordinator.period_charged_kwh(self._period)

    @property
    def extra_state_attributes(self) -> dict:
        # shape owned by the coordinator, so the stubbed test run can pin it -
        # see `period_attributes` for why that matters here in particular
        return self.coordinator.period_attributes(self._period)


class _PeriodGridSensor(_PeriodChargedSensor):
    """The bought half of a period. The remainder came off the roof."""

    _attr_icon = "mdi:transmission-tower-import"

    @property
    def native_value(self) -> float:
        return self.coordinator.period_charged_kwh(self._period, grid=True)

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "charged_from_solar_kwh": self.coordinator.period_solar_kwh(self._period)
        }


# Written out rather than generated in a loop. Six short classes are greppable
# from an entity id, which is what somebody staring at a dashboard actually
# has to work backwards from; a factory would leave nothing to search for.


class ChargedTodaySensor(_PeriodTotalSensor):
    _attr_name = "Charged today"
    _period = PERIOD_DAY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charged_today"


class ChargedFromGridTodaySensor(_PeriodGridSensor):
    _attr_name = "Charged from grid today"
    _period = PERIOD_DAY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charged_from_grid_today"


class ChargedThisWeekSensor(_PeriodTotalSensor):
    _attr_name = "Charged this week"
    _period = PERIOD_WEEK

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charged_this_week"


class ChargedFromGridThisWeekSensor(_PeriodGridSensor):
    _attr_name = "Charged from grid this week"
    _period = PERIOD_WEEK

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charged_from_grid_this_week"


class ChargedThisMonthSensor(_PeriodTotalSensor):
    _attr_name = "Charged this month"
    _period = PERIOD_MONTH

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charged_this_month"


class ChargedFromGridThisMonthSensor(_PeriodGridSensor):
    _attr_name = "Charged from grid this month"
    _period = PERIOD_MONTH

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_charged_from_grid_this_month"


class _SavingsSensor(_BaseSensor):
    """What the packs saved against the same house without them, in EUR.

    The state is on the footing that applies today - with saldering until it
    ends, without after - and the attributes carry both, plus what selling
    earned over its refill and wear and what shadow would have. A day can
    come out negative (a refill bought for a peak that never came), so these
    are `TOTAL`, never `TOTAL_INCREASING`.
    """

    _attr_native_unit_of_measurement = "EUR"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:piggy-bank-outline"


class _PeriodSavingsSensor(_SavingsSensor):
    _period: str

    @property
    def last_reset(self):
        return self.coordinator.period_started_at(self._period)

    @property
    def native_value(self) -> float:
        return self.coordinator.period_saved_eur(self._period)

    @property
    def extra_state_attributes(self) -> dict:
        return self.coordinator.money_attributes(self._period)


class SavingsTodaySensor(_PeriodSavingsSensor):
    _attr_translation_key = "savings_today"
    _period = PERIOD_DAY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_savings_today"


class SavingsThisMonthSensor(_PeriodSavingsSensor):
    _attr_translation_key = "savings_this_month"
    _period = PERIOD_MONTH

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_savings_this_month"


class SavingsTotalSensor(_SavingsSensor):
    """Since counting began: what a payback time is read from."""

    _attr_translation_key = "savings_total"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_savings_total"

    @property
    def native_value(self) -> float:
        return self.coordinator.saved_total_eur()

    @property
    def extra_state_attributes(self) -> dict:
        return self.coordinator.money_total_attributes()


class PaybackSensor(_BaseSensor):
    """In how many years the packs pay for themselves without saldering.

    The owner's question, on the footing that will hold for most of the
    packs' life. The same with saldering, and the realistic "years to go"
    from today, are in the attributes. `reliable` turns true after a month,
    and even then a summer-only figure flatters the winter.

    Always available, with no value (unknown) until there is a purchase price
    and a day's measurement. Not unavailable: Home Assistant drops the
    attributes of an unavailable entity, and without them the card can
    neither find this sensor nor say which of the two it is still waiting for.
    """

    _attr_translation_key = "payback"
    _attr_native_unit_of_measurement = UnitOfTime.YEARS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:cash-clock"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_payback"

    @property
    def native_value(self) -> float | None:
        return self.coordinator.payback()["years_without_saldering"]

    @property
    def extra_state_attributes(self) -> dict:
        return self.coordinator.payback()


class BaseLoadSensor(_BaseSensor):
    """What the house draws while everyone sleeps: last night's lowest five
    minutes between 01:00 and 05:00, meter plus packs.

    Always available, unknown until the first night is measured - like the
    payback time, so the attributes (tonight so far, the nights before) are
    there from the first evening.
    """

    _attr_translation_key = "base_load"
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:power-sleep"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_base_load"

    @property
    def native_value(self) -> int | None:
        return (self.coordinator.base_load or {}).get("w")

    @property
    def extra_state_attributes(self) -> dict:
        return self.coordinator.base_load_attributes()


class TradeStatusSensor(_BaseSensor):
    """What selling is doing, and the three prices it weighed."""

    _attr_translation_key = "trade_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(TRADE_STATES)
    _attr_icon = "mdi:swap-vertical-bold"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_trade_status"

    @property
    def native_value(self) -> str:
        return self.coordinator.trade_state()

    @property
    def extra_state_attributes(self) -> dict:
        return self.coordinator.trade_attributes()


class AiAdviceSensor(_BaseSensor):
    """The advice standing, from a language model or anyone else (3 December).

    `none`, `shadow` (shown and traced, not applied) or `live`. The attributes
    carry what it advises, why, until when, and beside it the owner's own
    values, the values the algorithm works with, and the bounds.
    """

    _attr_translation_key = "ai_advice"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["none", "shadow", "live"]
    _attr_icon = "mdi:robot-outline"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_ai_advice"

    @property
    def native_value(self) -> str:
        return self.coordinator.advice_report()["state"]

    @property
    def extra_state_attributes(self) -> dict:
        report = self.coordinator.advice_report()
        report.pop("state", None)
        return report


class AiAssistantSensor(_BaseSensor):
    """The assistant inside the integration (6 December): who answers and how.

    `off` without a provider, `downloading` while Ollama fetches the model,
    `busy` while a question is out, `error` when the last one failed, and
    `ready` otherwise. The attributes say which provider and model, what it
    may do, what it last answered and why, and what the airco steward did.
    """

    _attr_translation_key = "ai_assistant"
    _attr_device_class = SensorDeviceClass.ENUM
    # the history is for the card, not for the database
    _unrecorded_attributes = frozenset({"history", "last_answer"})
    _attr_options = list(ASSISTANT_STATES)
    _attr_icon = "mdi:robot-happy-outline"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_ai_assistant"

    @property
    def native_value(self) -> str:
        assistant = self.coordinator.assistant
        return assistant.state if assistant is not None else "off"

    @property
    def extra_state_attributes(self) -> dict:
        assistant = self.coordinator.assistant
        return assistant.report() if assistant is not None else {}


class AiProfileSensor(_BaseSensor):
    """What the assistant learned about the house (6 December).

    The state is when the patterns were last worked out; the attributes are
    what the model reads: when somebody is home, how long the airco runs
    against the outdoor temperature, and the diary of the days gone by.
    """

    _attr_translation_key = "ai_profile"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:home-analytics"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_ai_profile"

    @property
    def native_value(self):
        assistant = self.coordinator.assistant
        updated = (assistant.profile.get("updated") if assistant is not None else None)
        if not updated:
            return None
        try:
            return datetime.fromisoformat(updated)
        except ValueError:
            return None

    @property
    def extra_state_attributes(self) -> dict:
        assistant = self.coordinator.assistant
        return assistant.profile_report() if assistant is not None else {}


class PlanWordsSensor(_BaseSensor):
    """What the packs will do, hour by hour, in words (11 December).

    The state is what they do this hour - "levert aan het huis", "houdt vast
    voor de piek van 17:00", "laadt van het net" - and the attributes the
    stretches of the next 24 hours, and the same as one sentence.
    """

    _attr_translation_key = "plan_words"
    _attr_icon = "mdi:text-box-outline"
    # the stretches change every quarter: not worth a row in the database each time
    _unrecorded_attributes = frozenset({"blocks", "text"})

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_plan_words"

    @property
    def native_value(self) -> str | None:
        return (self.coordinator.plan_words().get("now") or "")[:255] or None

    @property
    def extra_state_attributes(self) -> dict:
        words = self.coordinator.plan_words()
        return {"blocks": words.get("blocks"), "text": words.get("text")}


class ChangesSensor(_BaseSensor):
    """Who changed which setting, and when (13 December).

    The state is the last change in one line - "13-12 18:02 Mischa:
    SoC-reserve 60 → 0 %" - and the attributes the last fifty, for the AI
    card. The full record is in `config/battery_management_changes/`.
    """

    _attr_translation_key = "changes"
    _attr_icon = "mdi:account-clock-outline"
    # the list is for the card; the state already goes into the database
    _unrecorded_attributes = frozenset({"changes"})

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_changes"

    @property
    def native_value(self) -> str | None:
        log = self.coordinator.change_log
        return log.last() if log is not None else None

    @property
    def extra_state_attributes(self) -> dict:
        log = self.coordinator.change_log
        return log.report() if log is not None else {"changes": []}


class UnitTargetSensor(_BaseSensor):
    """What this unit was last commanded to do, signed like the setpoint.

    This is the coordinator's own command, not a reading back from the unit:
    the Modbus power sensors lag by 10-30 s, so comparing this against them is
    exactly how you spot a unit that is not following orders.
    """

    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:battery-charging-outline"

    def __init__(
        self,
        coordinator: BatteryCoordinator,
        entry: ConfigEntry,
        index: int,
        unit: UnitConfig,
    ) -> None:
        super().__init__(coordinator, entry)
        self._unit_name = unit.name
        self._attr_name = f"{unit.name} target"
        # keyed on position, so renaming a unit keeps its history
        self._attr_unique_id = f"{entry.entry_id}_unit{index}_target"

    @property
    def native_value(self) -> int:
        return self.coordinator.unit_status[self._unit_name].target

    @property
    def extra_state_attributes(self) -> dict:
        status = self.coordinator.unit_status[self._unit_name]
        return {
            "grid_flow": status.flow,
            "commanded_watts": abs(status.target),
            "soc": status.soc,
            # which leg of the supply this pack sits on, once known - the fuse
            # protection is only as good as this answer
            "phase": self.coordinator._phase_shown(
                self.coordinator.unit_phase.get(self._unit_name)
            ),
        }


class FuseHeadroomSensor(_BaseSensor):
    """How close the busiest leg is to its main fuse.

    One number, because that is the one worth putting on a dashboard: the
    tightest leg is the one that trips. The per-leg detail is in the attributes,
    including which packs are believed to be on each.
    """

    _attr_name = "Fuse headroom"
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:fuse"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_fuse_headroom"

    @property
    def available(self) -> bool:
        return self.coordinator.fuse_headroom_amps() is not None

    @property
    def native_value(self) -> float | None:
        return self.coordinator.fuse_headroom_amps()

    @property
    def extra_state_attributes(self) -> dict:
        if not self.coordinator.phase_protection:
            return {}
        return self.coordinator.phase_report()


class PhaseDetectionSensor(_BaseSensor):
    """Whether we know which pack is on which leg, and how we found out."""

    # a translation key, not a name: without one Home Assistant never applies
    # the state translations and the dashboard shows the bare slug
    _attr_translation_key = "phase_detection"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = list(PHASE_DETECT_STATES)
    _attr_icon = "mdi:transmission-tower"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_phase_detection"

    @property
    def native_value(self) -> str:
        return self.coordinator.phase_detection

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "unit_phase": {
                name: self.coordinator._phase_shown(phase)
                for name, phase in self.coordinator.unit_phase.items()
            },
            "detected_at": self.coordinator.phase_detected_at,
            # the deltas each probe saw - the only way to tell a confident
            # placement from a lucky one
            "probes": self.coordinator.phase_probe_detail,
        }


class UnitPhaseSensor(_BaseSensor):
    """Which leg of the supply this pack sits on.

    It is already an attribute on the target sensor and in the fuse-headroom
    detail, but an attribute is not something you can put on a dashboard
    without writing a template - and "which pack is on which phase" is exactly
    the thing somebody wants to check at a glance after a detection run.

    Not translated on purpose: L1, L2 and L3 read the same in every language.
    """

    _attr_icon = "mdi:transmission-tower"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: BatteryCoordinator,
        entry: ConfigEntry,
        index: int,
        unit: UnitConfig,
    ) -> None:
        super().__init__(coordinator, entry)
        self._unit_name = unit.name
        self._attr_name = f"{unit.name} phase"
        self._attr_unique_id = f"{entry.entry_id}_unit{index}_phase"

    @property
    def available(self) -> bool:
        return self.coordinator.phase_protection

    @property
    def native_value(self) -> str | None:
        phase = self.coordinator.unit_phase.get(self._unit_name)
        if phase is None:
            return None
        # a unit on several legs, two packs joined into one home: "L1+L3"
        return "+".join(f"L{leg}" for leg in legs_of(phase))

    @property
    def extra_state_attributes(self) -> dict:
        return {
            # a measured placement can be wrong; the evidence says how sure it is
            "source": self.coordinator.phase_source(self._unit_name),
            "detection": self.coordinator.phase_detection,
            "probe": self.coordinator.phase_probe_detail.get(self._unit_name),
        }
