"""A two-approach classroom signal simulation with fixed synthetic arrivals."""

CYCLE_SECONDS = 90
CYCLES = 20
CLEARANCE_SECONDS = 5
ARRIVALS_PER_HOUR = (660, 330)
DISCHARGE_PER_HOUR = 1600


def _compare_split(main_green: int) -> dict:
    side_green = CYCLE_SECONDS - main_green - 2 * CLEARANCE_SECONDS
    queues = [0.0, 0.0]
    peaks = [0.0, 0.0]
    accrued_wait = 0.0
    arrivals = 0.0
    for second in range(CYCLE_SECONDS * CYCLES):
        phase = second % CYCLE_SECONDS
        active = None
        if phase < main_green:
            active = 0
        elif main_green + CLEARANCE_SECONDS <= phase < CYCLE_SECONDS - CLEARANCE_SECONDS:
            active = 1
        for approach, rate in enumerate(ARRIVALS_PER_HOUR):
            new_arrivals = rate / 3600
            arrivals += new_arrivals
            queues[approach] += new_arrivals
            if approach == active:
                queues[approach] = max(0, queues[approach] - DISCHARGE_PER_HOUR / 3600)
            peaks[approach] = max(peaks[approach], queues[approach])
        accrued_wait += sum(queues)
    return {
        "main_green_seconds": main_green,
        "side_green_seconds": side_green,
        "average_accumulated_delay_seconds": round(accrued_wait / arrivals, 1),
        "peak_queue_vehicles": [round(peak, 1) for peak in peaks],
    }


def simulate_signal() -> dict:
    return {
        "scenario": "合成双向路口",
        "cycle_seconds": CYCLE_SECONDS,
        "minutes_tested": CYCLE_SECONDS * CYCLES // 60,
        "arrivals_per_hour": list(ARRIVALS_PER_HOUR),
        "baseline": _compare_split(40),
        "alternative": _compare_split(50),
    }
