"""Build answer tables from the SQL that is still in eavs_clc.

    uv run python answers.py TABLE ...

It reads the sources that `ddk run` built in `out/data` and, for the rest, today's published files.
This program goes away once that SQL moves here and `ddk run` builds these tables too.
"""

import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import httpx

HERE = Path(__file__).resolve().parent
WORK, OUT = HERE / "work", HERE / "out"
DATA = OUT / "data"
DOCSPEC = os.environ.get("DOCSPEC", "docspec")
PUBLISHED = "https://ddk.spicygov.ai/api/catalogs/eavs-clc"
EAVS = ("https://github.com/mikewolfd/eavs_clc", "36a2b56")


def run_docspec(job: dict, folder: Path, cwd: Path, runner: list[str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    spec = folder / "job.json"
    spec.write_text(json.dumps(job, indent=1))
    command = [*runner, DOCSPEC, "--limits", str(HERE / "limits.json"), "job", "--spec", str(spec)]
    done = subprocess.run(command, check=False, cwd=cwd, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"DocSpec failed on {spec}\n{done.stderr[-3000:]}{done.stdout[-3000:]}")
    (folder / "result.json").write_text(done.stdout)


def published_files() -> list[str]:
    """The addresses of the tables in today's public catalog."""
    saved = WORK / "published.json"
    if not saved.exists():
        page = httpx.get(PUBLISHED, timeout=120, follow_redirects=True).raise_for_status().text
        found = re.findall(r"https://dad\.spicygov\.ai/data/[^\"\\ ]+?\.parquet", page)
        WORK.mkdir(exist_ok=True)
        saved.write_text(json.dumps(sorted(set(found)), indent=1))
    return json.loads(saved.read_text())


def published(address: str) -> Path:
    """Today's published copy of a table, for what isn't built here yet."""
    path = WORK / "published" / address.split("/data/")[1]
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(httpx.get(address, timeout=300).raise_for_status().content)
    return path


def eavs() -> Path:
    """The pinned copy of eavs_clc, which holds the survey's rules and, for now, the answer SQL."""
    address, commit = EAVS
    folder = WORK / f"eavs_clc-{commit}"
    if not folder.exists():
        half = folder.with_suffix(".part")
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", address, half], check=True)
        subprocess.run(["git", "-C", half, "checkout", "-q", commit], check=True)
        half.rename(folder)
    return folder


def matching(source: dict, addresses: list[str]) -> list[str]:
    """The files that eavs_clc's `sources.json` means, by its own rule: last name first."""
    if "path" in source:
        return [a for a in addresses if a.endswith(f"/data/{source['path']}")]
    for pattern in source.get("files", []):
        found = [
            address
            for address in addresses
            if fnmatch.fnmatch(address.lower(), f"*/{pattern}")
            and not any(
                fnmatch.fnmatch(address.lower(), f"*/{bad}") for bad in source.get("except", [])
            )
        ]
        if found:
            found.sort(key=lambda address: address.rsplit("/", 1)[1].lower())
            return found if source.get("all") else found[-1:]
    return []


def build_answers(names: list[str]) -> None:
    code, data, folder = eavs(), WORK / "data", WORK / "answers"
    python = ["uv", "run", "-q", "--project", str(code)]

    def plan(source_folder: Path) -> dict:
        command = ["python", "docspec/build.py", source_folder, OUT / "answers", folder / "tmp"]
        done = subprocess.run(
            [*python, *command, *names], check=False, cwd=code, capture_output=True, text=True
        )
        if done.returncode:
            sys.exit(f"eavs_clc couldn't plan {', '.join(names)}\n{done.stderr[-3000:]}")
        return json.loads(done.stdout)

    for path in (data, folder / "empty", folder / "tmp", OUT / "answers"):
        path.mkdir(parents=True, exist_ok=True)
    sources = json.loads((code / "docspec" / "sources.json").read_text())
    needed = [step["name"] for step in plan(folder / "empty")["steps"] if step["name"] in sources]
    shutil.rmtree(data)
    ours = [f"{path.as_posix()}" for path in sorted(DATA.glob("*.parquet"))]
    absent = []
    for name in needed:
        built = matching(sources[name], ours)
        files = built or [published(a) for a in matching(sources[name], published_files())]
        for path in map(Path, files):
            home = sources[name].get("path", f"external/{path.name}")
            (data / home).parent.mkdir(parents=True, exist_ok=True)
            (data / home).unlink(missing_ok=True)
            (data / home).symlink_to(path)
        if not files and "asset" not in sources[name]:
            absent.append(name)
    for name in names:
        (OUT / "answers" / f"{name}.parquet").unlink(missing_ok=True)
    run_docspec(plan(data), folder, code, python)
    print(f"Built {', '.join(names)} from {len(needed)} sources.")
    if absent:
        print(f"Not public, so left empty: {', '.join(absent)}.")


if __name__ == "__main__":
    build_answers(sys.argv[1:] or sys.exit(__doc__))
