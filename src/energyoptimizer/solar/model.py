"""Physical PV model: irradiance and temperature -> power.

power = kWp * (GTI / 1000) * (1 + temp_coefficient * (T_cell - 25)) * (1 - system_loss)
T_cell = T_ambient + (NOCT - 20) / 800 * GTI

The temperature coefficient of both panel types is about -0.45 %/K (poly-Si); NOCT is 45 C.
Output is clipped at the inverter's AC limit (SB 1300TL-10: 1300 W); clipping only happens
on bright, cold summer days for the larger array.
"""

from __future__ import annotations

NOCT_C = 45.0
TEMP_COEFFICIENT_PER_K = -0.0045


def cell_temperature(ambient_c: float, gti_wm2: float) -> float:
    return ambient_c + (NOCT_C - 20.0) / 800.0 * gti_wm2


def pv_power_kw(
    kwp: float,
    gti_wm2: float,
    ambient_c: float,
    system_loss: float,
    max_ac_kw: float | None = None,
    correction: float = 1.0,
) -> float:
    if gti_wm2 <= 0:
        return 0.0
    temp_factor = 1 + TEMP_COEFFICIENT_PER_K * (cell_temperature(ambient_c, gti_wm2) - 25.0)
    power = kwp * (gti_wm2 / 1000.0) * temp_factor * (1.0 - system_loss) * correction
    return power if max_ac_kw is None else min(power, max_ac_kw)
