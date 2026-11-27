"""Return complete numeric feature cases from the latest successful sample per item."""
import json

import numpy as np

from shortform.core import config
from shortform.ledger import connect, latest

FEATURE_COLUMNS = ("duration_seconds", "cuts_per_minute", "loudness_lufs", "silence_ratio")


def load_feature_matrix(path, platform=None):
    with connect(path) as connection:
        rows = [
            row for row in latest(connection, platform)
            if row["status"] == "ok" and all(row[column] is not None for column in FEATURE_COLUMNS)
        ]
    keys = [(row["platform"], row["item_id"], row["sampled_at"]) for row in rows]
    matrix = np.array([[row[column] for column in FEATURE_COLUMNS] for row in rows], dtype=float)
    return keys, FEATURE_COLUMNS, matrix.reshape(-1, len(FEATURE_COLUMNS))


if __name__ == "__main__":
    keys, columns, values = load_feature_matrix(config()["database"])
    print(json.dumps({"keys": keys, "columns": columns, "values": values.tolist()}))
