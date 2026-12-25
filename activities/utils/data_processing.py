import numpy as np


def get_turning_points(data, prominence):
    """Find the peaks and valleys of ``data``, alternating, as (index, "peak" or "valley") tuples.

    Neighbours of the same kind have no turning point of the other kind between them (equal maxima at a
    summit, for example) and are merged: the highest peak, the latest of equals, since a run starts there;
    the lowest valley, the earliest of equals, since a run ends there.
    """
    # Here and not at the top: scipy.signal is large, and most processes never analyse a track
    from scipy.signal import find_peaks

    data = np.asarray(data)
    candidates = sorted(
        [(int(i), "peak") for i in find_peaks(data, prominence=prominence)[0]]
        + [(int(i), "valley") for i in find_peaks(-data, prominence=prominence)[0]]
    )
    result = []
    for index, kind in candidates:
        if not result or result[-1][1] != kind:
            result.append((index, kind))
            continue
        kept = data[result[-1][0]]
        if (data[index] >= kept) if kind == "peak" else (data[index] < kept):
            result[-1] = (index, kind)
    return result
