"""Named caption styles: one word instead of a dozen preset inputs."""
import json
import tempfile
import unittest
from pathlib import Path

from src.utils import caption_styles as styles


class CaptionStylesTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp(prefix="styles_")) / "nested" / "caption-styles.json"

    def test_the_built_in_style_is_word_highlight_with_a_highlight_colour_unlike_the_text(self):
        style = styles.find("bold-yellow", self.path)
        inputs = style["inputs"]
        self.assertEqual(style["preset"], "Word Highlight")
        self.assertNotEqual([inputs[f"text{c}"] for c in ("Red", "Green", "Blue")],
                            [inputs[f"highlight{c}"] for c in ("Red", "Green", "Blue")])

    def test_a_saved_style_is_found_by_name_and_listed_with_the_built_in_ones(self):
        saved = styles.save("mrbeast", {"preset": "Word Highlight", "inputs": {"size": 0.13}}, self.path)
        self.assertEqual(saved, {"preset": "Word Highlight", "inputs": {"size": 0.13}})
        self.assertEqual(styles.find("mrbeast", self.path), saved)
        listed = styles.load(self.path)
        self.assertEqual(listed["mrbeast"], {**saved, "built_in": False})
        self.assertTrue(listed["bold-yellow"]["built_in"])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"mrbeast": saved})

    def test_find_hands_out_a_copy_the_caller_may_change(self):
        styles.find("bold-yellow", self.path)["inputs"]["size"] = 9
        self.assertNotEqual(styles.find("bold-yellow", self.path)["inputs"]["size"], 9)

    def test_an_unknown_name_says_which_names_exist(self):
        styles.save("meu", {"inputs": {"size": 0.1}}, self.path)
        with self.assertRaisesRegex(ValueError, r"Unknown caption style 'x'.*bold-yellow.*meu"):
            styles.find("x", self.path)

    def test_save_refuses_a_built_in_name_a_bad_name_and_a_bad_shape(self):
        for name, style in (("bold-yellow", {"inputs": {}}), ("Tem Espaço", {"inputs": {}}), ("", {"inputs": {}}),
                            ("ok", {"inputs": []}), ("ok", {"preset": 3, "inputs": {}}), ("ok", "x")):
            with self.subTest(name=name, style=style):
                with self.assertRaises(ValueError):
                    styles.save(name, style, self.path)
        self.assertFalse(self.path.exists())

    def test_a_broken_styles_file_is_an_error_not_an_empty_list(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "caption-styles.json"):
            styles.load(self.path)


if __name__ == "__main__":
    unittest.main()
