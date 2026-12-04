"""Перевод напряжения датчика Холла в литры.

Две точки с циферблата задают прямую «вольты → проценты» от 1 % и выше.
Ниже 1 % прямая упирается в ноль слишком рано (около 0,68 В).
На этом участке шкала задана явно: 0,07 В = 0 %, 0,70 В = 1 %, шаг 0,1 %.
Выше 95 % циферблат не размечен.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from app.domain.policy import (
    DIAL_MAX_PERCENT,
    DIAL_MIN_PERCENT,
    FINE_PERCENT_QUANTUM,
    FINE_PERCENT_UNTIL,
    LEVEL_STEP_VOLTS,
    PERCENT_QUANTUM,
    SENSOR_FLOOR_VOLTS,
    SENSOR_ONE_PERCENT_VOLTS,
    VOLT_QUANTUM,
)


@dataclass(frozen=True)
class LevelCalibration:
    capacity_liters: float
    low_volts: float
    low_percent: float
    high_volts: float
    high_percent: float


def round_volts(volts: float) -> float:
    """Шаг volt_quantum из level_policy.json: 3,19 → 3,2 при шаге 0,1."""

    return float(Decimal(str(volts)).quantize(VOLT_QUANTUM, rounding=ROUND_HALF_UP))


def round_percent(percent: float) -> float:
    """Ниже 1 % шаг 0,1. Выше — percent_quantum из level_policy.json."""

    quantum = FINE_PERCENT_QUANTUM if percent < FINE_PERCENT_UNTIL else PERCENT_QUANTUM
    return float(Decimal(str(percent)).quantize(quantum, rounding=ROUND_HALF_UP))


def remainder_fill_percent(remainder: float | None, capacity: float) -> float | None:
    """Процент витрины тем же округлением, что и журнал."""

    if remainder is None or capacity <= 0:
        return None
    return float(round_percent(remainder / capacity * 100))


def percent_to_liters(percent: float, calibration: LevelCalibration) -> float:
    """Литры = процент циферблата от полной ёмкости. Ёмкость уже в литрах."""

    return percent / 100 * calibration.capacity_liters


def _millivolts(volts: float) -> int:
    return int((Decimal(str(volts)) * 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def level_volts_changed(previous: float, current: float, step: float = LEVEL_STEP_VOLTS) -> bool:
    """True, когда напряжение ушло от последнего записанного замера не меньше чем на step."""

    return abs(_millivolts(current) - _millivolts(previous)) >= _millivolts(step)


def same_published_level(
    previous_volts: float | None,
    volts: float | None,
    previous_percent: float | None,
    percent: float | None,
) -> bool:
    """Та же ступень журнала: сдвиг меньше 0,02 В — шум, не новая строка."""

    if volts is not None and previous_volts is not None:
        return not level_volts_changed(previous_volts, volts)
    if percent is not None and previous_percent is not None:
        return round_percent(percent) == round_percent(previous_percent)
    return False


def _volts_at_percent(percent: float, calibration: LevelCalibration) -> float:
    span = calibration.high_percent - calibration.low_percent
    if span == 0:
        raise ValueError("точки калибровки совпадают по проценту")
    return calibration.low_volts + (percent - calibration.low_percent) / span * (
        calibration.high_volts - calibration.low_volts
    )


def volts_to_percent(volts: float, calibration: LevelCalibration) -> float:
    span = calibration.high_volts - calibration.low_volts
    if span == 0:
        raise ValueError("точки калибровки совпадают по напряжению")
    percent = calibration.low_percent + (volts - calibration.low_volts) / span * (
        calibration.high_percent - calibration.low_percent
    )
    if percent > DIAL_MAX_PERCENT:
        return DIAL_MAX_PERCENT
    if percent >= FINE_PERCENT_UNTIL:
        return percent
    positive_slope = (calibration.high_volts - calibration.low_volts) * (
        calibration.high_percent - calibration.low_percent
    ) > 0
    # Прямая уже доходит до 1 % не позже 0,70 В или склон обратный — низ шкалы не подменяем.
    if not positive_slope or _volts_at_percent(FINE_PERCENT_UNTIL, calibration) <= SENSOR_ONE_PERCENT_VOLTS:
        if percent < DIAL_MIN_PERCENT:
            return DIAL_MIN_PERCENT
        return percent
    if volts <= SENSOR_FLOOR_VOLTS:
        return 0.0
    if volts >= SENSOR_ONE_PERCENT_VOLTS:
        return FINE_PERCENT_UNTIL
    span = SENSOR_ONE_PERCENT_VOLTS - SENSOR_FLOOR_VOLTS
    return (volts - SENSOR_FLOOR_VOLTS) / span * FINE_PERCENT_UNTIL


def volts_to_liters(volts: float, calibration: LevelCalibration) -> float:
    return percent_to_liters(volts_to_percent(volts, calibration), calibration)
