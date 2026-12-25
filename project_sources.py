"""Select and stage a Shorts project from either supported source repository.

This module only locates/copies project folders and fetches selected Git LFS media.
It deliberately does not validate or rewrite product facts.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import yaml

PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,39}$")
SOURCE_NAMES = ("amazon-video-agent", "affiliate-control-center")


class ProjectSourceError(RuntimeError):
    """Raised when a requested source project cannot be located or staged."""


def _find_folder(projects_root: Path, name: str) -> Path:
    """Resolve exact folder names first, then case-insensitively."""
    projects_root = Path(projects_root)
    exact = projects_root / name
    if exact.is_dir():
        return exact
    if not projects_root.is_dir():
        return exact
    matches = [
        item for item in projects_root.iterdir()
        if item.is_dir() and item.name.casefold() == name.casefold()
    ]
    if len(matches) > 1:
        raise ProjectSourceError(
            f"Multiple project folders in {projects_root} match {name!r} ignoring case."
        )
    return matches[0] if matches else exact


def resolve_project_source(
    project_name: str,
    source_choice: str,
    video_agent_projects: Path,
    affiliate_control_center_projects: Path,
) -> tuple[str, Path]:
    """Resolve a project source. Auto preserves existing video-agent preference on collisions."""
    project_name = str(project_name or "").strip()
    if not PROJECT_NAME_RE.fullmatch(project_name):
        raise ProjectSourceError(
            "Project must be 3–40 letters, digits, underscores or hyphens."
        )

    roots = {
        "amazon-video-agent": Path(video_agent_projects),
        "affiliate-control-center": Path(affiliate_control_center_projects),
    }
    choice = str(source_choice or "auto").strip().lower()
    if choice not in ("auto", *SOURCE_NAMES):
        raise ProjectSourceError(
            "project_source must be auto, amazon-video-agent, or affiliate-control-center."
        )

    found = {
        source: _find_folder(root, project_name)
        for source, root in roots.items()
    }
    if choice == "auto":
        # Keep existing runs stable when an ASIN exists in both repositories.
        selected_source = next(
            (source for source in SOURCE_NAMES if found[source].is_dir()),
            None,
        )
    else:
        selected_source = choice if found[choice].is_dir() else None

    if selected_source is None:
        locations = ", ".join(str(root / project_name) for root in roots.values())
        if choice == "auto":
            raise ProjectSourceError(
                f"Project {project_name!r} was not found in either source repository: {locations}"
            )
        raise ProjectSourceError(
            f"Project {project_name!r} was not found in {choice}/projects."
        )

    selected = found[selected_source]
    return selected_source, selected


def linked_product_names(project_dir: Path) -> list[str]:
    """Read product IDs from list.yaml or compare.yaml without changing source data."""
    config_path = next(
        (Path(project_dir) / filename for filename in ("list.yaml", "compare.yaml")
         if (Path(project_dir) / filename).is_file()),
        None,
    )
    if config_path is None:
        return []

    data = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        return []
    names = []
    for item in data.get("products") or []:
        value = (item.get("id") or item.get("asin")) if isinstance(item, dict) else item
        value = str(value or "").strip()
        if value:
            if not PROJECT_NAME_RE.fullmatch(value):
                raise ProjectSourceError(
                    f"Invalid linked product folder name {value!r} in {config_path}."
                )
            names.append(value)
    return names


def _fetch_selected_lfs_media(repo_root: Path, folders: list[Path]) -> None:
    """Download only selected project folders' LFS objects, if the checkout uses LFS."""
    repo_root = Path(repo_root)
    if not (repo_root / ".git").exists():
        return
    relative_paths = [f"projects/{folder.name}/**" for folder in folders]
    include = ",".join(relative_paths)
    subprocess.run(["git", "lfs", "install", "--local"], cwd=repo_root, check=True)
    subprocess.run(
        ["git", "lfs", "pull", f"--include={include}", "--exclude="],
        cwd=repo_root,
        check=True,
    )


def _copy_project_folder(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination)


def prepare_project(
    project_name: str,
    source_choice: str,
    *,
    shorts_root: Path,
    video_agent_root: Path,
    affiliate_control_center_root: Path,
    fetch_lfs: bool = False,
) -> dict:
    """Stage the selected project and linked product folders for script generation/rendering."""
    shorts_root = Path(shorts_root)
    video_agent_root = Path(video_agent_root)
    affiliate_control_center_root = Path(affiliate_control_center_root)
    video_projects = video_agent_root / "projects"
    affiliate_projects = affiliate_control_center_root / "projects"

    source_name, selected = resolve_project_source(
        project_name, source_choice, video_projects, affiliate_projects
    )
    source_repo = (
        video_agent_root if source_name == "amazon-video-agent"
        else affiliate_control_center_root
    )
    source_projects = source_repo / "projects"

    linked = []
    for linked_name in linked_product_names(selected):
        folder = _find_folder(source_projects, linked_name)
        if not folder.is_dir():
            raise ProjectSourceError(
                f"Referenced product folder is missing from {source_name}: "
                f"projects/{linked_name}/"
            )
        linked.append(folder)

    # Fetch the chosen source's selected media only; no other project's LFS files.
    staged_sources = [selected]
    seen = {selected.name.casefold()}
    for folder in linked:
        if folder.name.casefold() not in seen:
            staged_sources.append(folder)
            seen.add(folder.name.casefold())
    if fetch_lfs:
        _fetch_selected_lfs_media(source_repo, staged_sources)

    # Script generation reads from the Shorts workspace's projects/ directory.
    shorts_projects = shorts_root / "projects"
    for folder in staged_sources:
        _copy_project_folder(folder, shorts_projects / folder.name)

    # Rendering always runs from the checked-out video-agent package. When the
    # control-center is selected, stage its exact folders there, replacing any
    # same-named video-agent folders so facts/assets cannot be mixed.
    if source_name == "affiliate-control-center":
        for folder in staged_sources:
            _copy_project_folder(folder, video_projects / folder.name)

    return {
        "source": source_name,
        "project": selected.name,
        "linked_products": [folder.name for folder in linked],
        "source_project_dir": str(selected),
    }


def main() -> None:
    root = Path(__file__).resolve().parent
    result = prepare_project(
        os.environ.get("PROJECT", ""),
        os.environ.get("PROJECT_SOURCE", "auto"),
        shorts_root=root,
        video_agent_root=root / "video-agent",
        affiliate_control_center_root=root / "affiliate-control-center",
        fetch_lfs=True,
    )
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as output:
            output.write(f"project={result['project']}\n")
            output.write(f"source={result['source']}\n")
    print(
        f"Prepared {result['project']} from {result['source']}; "
        f"linked product folders: {len(result['linked_products'])}"
    )


if __name__ == "__main__":
    main()
