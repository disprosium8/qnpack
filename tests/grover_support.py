"""Shared checks for the physical four-qubit Grover regression circuits."""

from collections import Counter


GROVER_COLUMNS = {
    ("cisco", 2): ["m_3", "m_2", "m_1", "m_0"],
    ("tket", 2): ["QPU_1_q21", "QPU_1_q20", "QPU_2_q21", "QPU_2_q20"],
    ("tket", 3): ["QPU_1_q21", "QPU_1_q20", "QPU_2_q20", "QPU_3_q20"],
}


def checked_grover_result(results, runs, mode, qpus=2):
    """Require the intended readout and a real completed shot for each row."""
    result, = results
    columns = GROVER_COLUMNS[mode, qpus]
    assert result["col_names"] == columns, result["col_names"]
    rows = result["results"]
    assert len(rows) == runs, f"Expected {runs} shots, got {len(rows)}"
    # Until V44, the ordinary sweep fills a discarded shot with a zero row.
    discarded = [r["run"] for r in rows if r["worker_pid"] == 0]
    assert not discarded, f"Discarded shots in {mode} Grover: {discarded}"
    counts = Counter()
    for row in rows:
        assert row["sim_duration_s"] > 0
        assert all(row[c] in (0, 1) for c in columns)
        bits = "".join(str(int(row[c])) for c in columns)
        assert row["bitstring"] == bits
        counts[bits] += 1
    assert counts == result["counts"]
    return result
