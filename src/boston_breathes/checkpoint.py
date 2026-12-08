"""Long runs saved task by task, so that a run stopped part-way resumes where it stopped.

run() computes a function for every task in a pool of processes and saves each result to
data/interim/checkpoints/<name>/<version>/ as soon as it is done; a later run reads the saved results back instead
of computing them again, so a machine restart costs only the tasks that were running. The version is a hash of the
code and the data files the results depend on (version()), so a change to either starts afresh, and results saved
under any other version are deleted. The results are the same as from one uninterrupted run.

Do not edit the modules a run depends on while it is running: its workers import them as they start.
"""

import hashlib
import multiprocessing
import os
import pickle
import shutil
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from types import ModuleType

from boston_breathes.paths import INTERIM

# Where results are saved; BOSTON_BREATHES_CHECKPOINTS names another folder, e.g. one that is committed as it fills.
CHECKPOINTS = Path(os.environ.get("BOSTON_BREATHES_CHECKPOINTS", INTERIM / "checkpoints"))


def version(modules: list[ModuleType], files: list[Path]) -> str:
    """A hash of the modules' source code and the files' contents."""
    digest = hashlib.sha256()
    for path in [*(Path(m.__file__) for m in modules), *files]:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def task_file(folder: Path, task: tuple) -> Path:
    return folder / f"{hashlib.sha256(repr(task).encode()).hexdigest()[:24]}.pkl"


def run(name: str, run_version: str, func: Callable, tasks: list[tuple]) -> dict[tuple, object]:
    """func(*task) for every task, in a pool of spawned processes, with the results saved under this version read
    back instead of computed."""
    folder = CHECKPOINTS / name / run_version
    if (CHECKPOINTS / name).exists():
        for old in (CHECKPOINTS / name).iterdir():
            if old != folder:
                shutil.rmtree(old)
    folder.mkdir(parents=True, exist_ok=True)
    results = {t: pickle.loads(task_file(folder, t).read_bytes()) for t in tasks if task_file(folder, t).exists()}
    todo = [t for t in tasks if t not in results]
    print(f"{name}: {len(results)} of {len(tasks)} tasks saved by an earlier run, {len(todo)} to run", flush=True)
    if todo:
        # Spawned, not forked: a worker forked after this process has read tables can hang inside polars.
        with ProcessPoolExecutor(max_workers=os.cpu_count(), mp_context=multiprocessing.get_context("spawn")) as pool:
            futures = {pool.submit(func, *t): t for t in todo}
            for future in as_completed(futures):
                task = futures[future]
                results[task] = future.result()
                temporary = task_file(folder, task).with_suffix(".tmp")
                temporary.write_bytes(pickle.dumps(results[task]))
                temporary.replace(task_file(folder, task))
    return {t: results[t] for t in tasks}
