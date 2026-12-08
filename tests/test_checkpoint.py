import math
import pickle

from boston_breathes import checkpoint


def test_run_saves_each_result_and_reads_it_back(tmp_path, monkeypatch):
    monkeypatch.setattr(checkpoint, "CHECKPOINTS", tmp_path)
    tasks = [(3,), (4,)]
    assert checkpoint.run("demo", "v1", math.factorial, tasks) == {(3,): 6, (4,): 24}
    # A saved result is read back instead of computed again.
    checkpoint.task_file(tmp_path / "demo" / "v1", (4,)).write_bytes(pickle.dumps("read back"))
    assert checkpoint.run("demo", "v1", math.factorial, tasks) == {(3,): 6, (4,): "read back"}
    # Another version starts afresh, and the results of the old one are deleted.
    assert checkpoint.run("demo", "v2", math.factorial, tasks) == {(3,): 6, (4,): 24}
    assert not (tmp_path / "demo" / "v1").exists()


def test_version_follows_the_code_and_the_data(tmp_path):
    data = tmp_path / "data.csv"
    data.write_text("a")
    before = checkpoint.version([checkpoint], [data])
    assert checkpoint.version([checkpoint], [data]) == before
    data.write_text("b")
    assert checkpoint.version([checkpoint], [data]) != before
