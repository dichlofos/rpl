from itertools import groupby
from math import isfinite
from statistics import median

REVERSAL_M = 10


def turning_heights(heights):
    """Keep endpoints and confirm a turning point only after a sufficient reversal."""
    anchor = extreme = heights[0]
    yield anchor
    for i in range(1, len(heights)):
        value = heights[i] if i == len(heights) - 1 else median(heights[i - 1 : i + 2])
        if extreme == anchor:
            if abs(value - anchor) > REVERSAL_M:
                extreme = value
        elif (extreme > anchor and value >= extreme) or (extreme < anchor and value <= extreme):
            extreme = value
        elif abs(value - extreme) > REVERSAL_M:
            yield extreme
            anchor, extreme = extreme, value
    yield heights[-1]


def elevation_totals(segments):
    gain = loss = 0.0
    for segment in segments:
        # Never connect separate segments or interpolate across missing elevations.
        heights = (p[2] if len(p) > 2 else None for p in segment)
        for valid, run in groupby(heights, lambda h: h is not None and isfinite(h)):
            if not valid:
                continue
            turns = turning_heights(list(run))
            previous = next(turns)
            for height in turns:
                gain += max(0, height - previous)
                loss += max(0, previous - height)
                previous = height
    return gain, loss
