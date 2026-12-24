"""quran-align: word-level timestamps for Quran recitations, offline.

Library use::

    from quran_align import align_file, run, RunOptions

    result = align_file("002255.mp3")              # one file -> FileResult
    for ayah in result.ayahs:
        print(ayah.key, [w.segment() for w in ayah.words])

    run(["./surahs/"], RunOptions(out_dir="./out", output="both", verify=True))
"""

from __future__ import annotations

__version__ = "0.1.0"

from pathlib import Path


def align_file(path, engine: str = "qwa", layout: str = "auto", surah: int | None = None,
               first_ayah: int | None = None, listener=None):
    """Align one file and return its FileResult (nothing is written)."""
    from .pipeline import FileOptions
    from .pipeline import align_file as _align
    from .progress import Progress
    from .runner import _engine

    p = Progress(listener).scoped(file=str(path), index=0, total=1, phase="align") if listener else None
    return _align(Path(path), _engine(engine, None, None), FileOptions(layout, surah, first_ayah), p)


def run(inputs, options, listener=None):
    """Align a batch into ``options.out_dir``; see ``runner.run``."""
    from .runner import run as _run
    return _run([Path(i) for i in inputs], options, listener)


def __getattr__(name):
    if name == "RunOptions":
        from .runner import RunOptions
        return RunOptions
    raise AttributeError(name)


__all__ = ["__version__", "align_file", "run", "RunOptions"]
