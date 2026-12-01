"""Convert physical input times to HTC's integer clock without silently shifting demand."""
import math


class ImportClock:
    def __init__(self, seconds_per_tick, micro_step):
        self.seconds_per_tick = seconds_per_tick
        if (not math.isfinite(seconds_per_tick) or not 0 < seconds_per_tick <= 1
                or not math.isclose(1 / seconds_per_tick, round(1 / seconds_per_tick), rel_tol=0, abs_tol=1e-8)):
            raise ValueError('tick-duration must divide one second exactly and lie in (0, 1]')
        if (not math.isfinite(micro_step) or micro_step <= 0
                or not math.isclose(seconds_per_tick / micro_step, round(seconds_per_tick / micro_step), rel_tol=0, abs_tol=1e-8)
                or seconds_per_tick < micro_step):
            raise ValueError('micro-step must divide the runtime tick duration exactly')
        self.micro_steps_per_tick = round(seconds_per_tick / micro_step)

    def exact_ticks(self, seconds, label='Time'):
        value = seconds / self.seconds_per_tick
        if not math.isfinite(value) or value < 0 or value >= 2**63:
            raise ValueError(f'{label} is outside the supported integer clock range')
        nearest = round(value)
        if not math.isclose(value, nearest, rel_tol=0, abs_tol=1e-8):
            raise ValueError(f'{label} {seconds} is not aligned to tick-duration {self.seconds_per_tick}')
        return nearest
