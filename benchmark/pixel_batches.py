"""Optional buffered pixel operations for long clips with NumPy available."""

import numpy as np

BATCH_SIZE = 64


def rgb_batches(frames):
    for start in range(0, len(frames), BATCH_SIZE):
        batch = frames[start:start + BATCH_SIZE]
        yield np.frombuffer(b"".join(batch), dtype=np.uint8).reshape(len(batch), -1, 3)


def grayscale(frames):
    # The weighted sum stays below 2**16.
    weights = np.array((77, 150, 29), dtype=np.uint16)
    return [frame.tobytes() for batch in rgb_batches(frames)
            for frame in ((batch @ weights) >> 8).astype(np.uint8)]


def differences(frames, first=False):
    changes = []
    for start in range(1, len(frames), BATCH_SIZE):
        batch = frames[start:start + BATCH_SIZE]
        previous = frames[:1] if first else frames[start - 1:start + len(batch) - 1]
        # Widen before subtracting so negative pixel deltas never wrap.
        current, reference = (np.frombuffer(b"".join(rows), dtype=np.uint8)
                              .reshape(len(rows), -1).astype(np.int16) for rows in (batch, previous))
        changes.extend((np.abs(current - reference).mean(axis=1) / 255).tolist())
    return changes


def color_fractions(frames, thresholds):
    fractions = []
    for batch in rgb_batches(frames):
        channels = batch.astype(np.int16).transpose(2, 0, 1)
        counts = []
        for index, (minimum, margin) in enumerate(thresholds):
            channel = channels[index]
            other = np.maximum(channels[(index + 1) % 3], channels[(index + 2) % 3])
            counts.append(((channel >= minimum) & (channel - other >= margin)).mean(axis=1))
        fractions.extend(np.column_stack(counts).tolist())
    return fractions
