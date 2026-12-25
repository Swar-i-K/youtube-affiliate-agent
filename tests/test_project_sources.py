"""Tests for staging Shorts projects from either source repository."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import project as proj
from project_sources import prepare_project, resolve_project_source


FACTS_TEMPLATE = """asin: {asin}
product_name: "{brand} Heated Coffee Mug"
brand: "{brand}"
short_name: "{brand}"
category: heated coffee mug
audience: shoppers comparing temperature-controlled coffee mugs
affiliate_url: https://link.amazon/example
specs:
  - "Three temperature settings"
  - "Rechargeable battery"
"""


def write_product(projects: Path, asin: str, brand: str) -> Path:
    folder = projects / asin
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "facts.yaml").write_text(
        FACTS_TEMPLATE.format(asin=asin, brand=brand),
        encoding="utf-8",
    )
    (folder / "assets").mkdir(exist_ok=True)
    (folder / "assets" / "product-image-01.jpg").write_bytes(
        f"{brand}-image".encode("utf-8")
    )
    return folder


class ProjectSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.shorts_root = self.root / "shorts-agent"
        self.video_root = self.root / "amazon-video-agent"
        self.control_root = self.root / "affiliate-control-center"
        for path in (self.shorts_root / "projects", self.video_root / "projects",
                     self.control_root / "projects"):
            path.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_control_center_list_stages_project_and_all_linked_facts(self):
        # A same-ASIN video-agent folder already exists. Explicit source choice
        # must replace it in the render workspace rather than mix old assets.
        write_product(self.video_root / "projects", "B0TEST0001", "OldVideoAgent")
        write_product(self.control_root / "projects", "B0TEST0001", "ControlFirst")
        write_product(self.control_root / "projects", "B0TEST0002", "ControlSecond")
        write_product(self.control_root / "projects", "B0TEST0003", "ControlThird")

        project_folder = self.control_root / "projects" / "5-Heated-Coffee-Mugs"
        project_folder.mkdir()
        (project_folder / "list.yaml").write_text(
            "title: Test list\nproducts:\n  - id: B0TEST0002\n  - id: B0TEST0003\n  - id: B0TEST0001\n"
            "order: ascending\n",
            encoding="utf-8",
        )

        result = prepare_project(
            "5-Heated-Coffee-Mugs",
            "affiliate-control-center",
            shorts_root=self.shorts_root,
            video_agent_root=self.video_root,
            affiliate_control_center_root=self.control_root,
            fetch_lfs=False,
        )

        self.assertEqual(result["source"], "affiliate-control-center")
        self.assertEqual(result["project"], "5-Heated-Coffee-Mugs")
        self.assertEqual(result["linked_products"], ["B0TEST0002", "B0TEST0003", "B0TEST0001"])

        # Script-generation and renderer workspaces both receive the selected
        # source's project files and all linked product folders.
        for projects_root in (
            self.shorts_root / "projects",
            self.video_root / "projects",
        ):
            self.assertTrue((projects_root / "5-Heated-Coffee-Mugs" / "list.yaml").is_file())
            self.assertTrue((projects_root / "B0TEST0001" / "facts.yaml").is_file())
            self.assertTrue((projects_root / "B0TEST0002" / "facts.yaml").is_file())
            self.assertTrue((projects_root / "B0TEST0003" / "facts.yaml").is_file())
            self.assertEqual(
                (projects_root / "B0TEST0001" / "assets" / "product-image-01.jpg").read_bytes(),
                b"ControlFirst-image",
            )

        # Mixed-case list folder names and linked facts load through the same
        # existing project reader; no new facts validator is applied here.
        loaded = proj.load_project(self.shorts_root, "5-heated-coffee-mugs")
        self.assertEqual(loaded.name, "5-Heated-Coffee-Mugs")
        self.assertEqual([item.name for item in loaded.products], ["B0TEST0002", "B0TEST0003", "B0TEST0001"])
        errors, _warnings = proj.validate(loaded)
        self.assertEqual(errors, [])

    def test_auto_uses_control_center_when_project_exists_only_there(self):
        write_product(self.control_root / "projects", "B0TEST0001", "ControlOnly")
        source, folder = resolve_project_source(
            "B0TEST0001",
            "auto",
            self.video_root / "projects",
            self.control_root / "projects",
        )
        self.assertEqual(source, "affiliate-control-center")
        self.assertEqual(folder.name, "B0TEST0001")

    def test_auto_preserves_video_agent_precedence_for_duplicate_names(self):
        write_product(self.video_root / "projects", "B0TEST0001", "VideoAgent")
        write_product(self.control_root / "projects", "B0TEST0001", "ControlCenter")
        source, folder = resolve_project_source(
            "B0TEST0001",
            "auto",
            self.video_root / "projects",
            self.control_root / "projects",
        )
        self.assertEqual(source, "amazon-video-agent")
        self.assertEqual(folder.parent, self.video_root / "projects")

    def test_case_insensitive_source_selection_preserves_actual_folder_name(self):
        write_product(self.control_root / "projects", "B0TEST0001", "ControlOnly")
        (self.control_root / "projects" / "5-Heated-Coffee-Mugs").mkdir()
        source, folder = resolve_project_source(
            "5-heated-coffee-mugs",
            "affiliate-control-center",
            self.video_root / "projects",
            self.control_root / "projects",
        )
        self.assertEqual(source, "affiliate-control-center")
        self.assertEqual(folder.name, "5-Heated-Coffee-Mugs")


if __name__ == "__main__":
    unittest.main()
