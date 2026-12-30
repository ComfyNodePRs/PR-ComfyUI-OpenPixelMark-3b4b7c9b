"""ComfyUI discovers canvas templates by directory, regardless of the JSON format."""

import json
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "example_workflows"
EXAMPLES = {
    "OpenPixelMark - Watermark Image": "watermark-api.json",
    "OpenPixelMark - Sign and Save": "sign-and-save-api.json",
    "OpenPixelMark - Mark an Edit": "mark-an-edit-api.json",
}


class WorkflowTests(unittest.TestCase):
    def test_only_canvas_templates_are_discoverable(self):
        # These are the folders scanned by ComfyUI's /workflow_templates route.
        for folder in ("example", "examples", "workflow", "workflows"):
            self.assertFalse(list((ROOT / folder).glob("*.json")), folder)
        for extension in ("json", "jpg"):
            self.assertEqual({p.stem for p in TEMPLATES.glob(f"*.{extension}")}, set(EXAMPLES))

    def test_edit_template_loads_and_modifies_a_real_image(self):
        prompt = json.loads((ROOT / "api_examples/mark-an-edit-api.json").read_text(encoding="utf-8"))
        self.assertEqual(prompt["1"], {"class_type": "LoadImage", "inputs": {"image": "example.png"}})
        self.assertEqual(prompt["4"]["class_type"], "ImageScale")
        self.assertEqual(prompt["4"]["inputs"]["crop"], "center")
        self.assertEqual(prompt["2"]["inputs"]["images"], ["4", 0])
        self.assertEqual(prompt["2"]["inputs"]["action"], "altered")
        self.assertEqual(prompt["3"]["class_type"], "OPMSaveSignedImage")

    def test_templates_match_the_local_api_examples(self):
        for title, filename in EXAMPLES.items():
            with self.subTest(title=title):
                with Image.open(TEMPLATES / f"{title}.jpg") as thumb:
                    self.assertEqual(thumb.size, (400, 400))
                    thumb.verify()
                prompt = json.loads((ROOT / "api_examples" / filename).read_text(encoding="utf-8"))
                graph = json.loads((TEMPLATES / f"{title}.json").read_text(encoding="utf-8"))
                self.assertEqual(graph["version"], 0.4)
                nodes = {n["id"]: n for n in graph["nodes"]}
                self.assertEqual({str(i) for i in nodes}, set(prompt))
                for node_id, node in nodes.items():
                    api = prompt[str(node_id)]
                    self.assertEqual(node["type"], api["class_type"])
                    widgets = {k: v for k, v in api["inputs"].items() if not isinstance(v, list)}
                    self.assertEqual(node["widgets_values_named"], widgets)
                    # LoadImage serializes its upload widget alongside the filename.
                    extra = ["image"] if node["type"] == "LoadImage" else []
                    self.assertEqual(node["widgets_values"], list(widgets.values()) + extra)
                    if node["type"] == "OPMCreateSignature":
                        self.assertIs(widgets["watermark"], True)
                        for key in ("sign", "allow_upload", "include_workflow"):
                            self.assertIs(widgets[key], False)

                self.assertEqual(len({link[0] for link in graph["links"]}), len(nodes) - 1)
                for link, src, out_slot, dst, in_slot, kind in graph["links"]:
                    output = nodes[src]["outputs"][out_slot]
                    target = nodes[dst]["inputs"][in_slot]
                    self.assertIn(link, output["links"])
                    self.assertEqual(link, target["link"])
                    self.assertEqual(output["type"], kind)
                    self.assertEqual(target["type"], kind)
                    self.assertEqual(prompt[str(dst)]["inputs"][target["name"]], [str(src), out_slot])
