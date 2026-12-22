import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ledger_keys as keys  # noqa: E402

CLUSTER = {"type": "k3d-cluster", "parts": [{"name": "name"}]}
IMAGE = {"type": "docker-image", "parts": [{"name": "repository"}, {"name": "tag"}]}
FLEET = {"type": "aspire-fleet", "parts": [{"name": "apphost", "kind": "path"}]}


class KeyTests(unittest.TestCase):
    def test_render_and_parse_round_trip(self):
        identity = keys.render(CLUSTER, {"name": "Acme-Stack"})
        self.assertEqual(identity, "k3d-cluster:acme-stack")
        self.assertEqual(keys.parse(identity), ("k3d-cluster", ["acme-stack"]))

    def test_part_slash_and_percent_encoded(self):
        identity = keys.render(IMAGE, {"repository": "acme/web", "tag": "dev%1"})
        self.assertEqual(identity, "docker-image:acme%2Fweb/dev%251")
        self.assertEqual(len(keys.parse(identity)[1]), 2)

    def test_render_prefix_and_gap(self):
        self.assertEqual(keys.render(IMAGE, {"repository": "a"}), "docker-image:a")
        with self.assertRaises(keys.KeyFormatError):
            keys.render(IMAGE, {"tag": "dev"})
        with self.assertRaises(keys.KeyFormatError):
            keys.render(IMAGE, {"other": "x"})

    def test_path_part_is_absolute_and_normalised(self):
        identity = keys.render(FLEET, {"apphost": "."})
        expected = keys.part_value(os.path.normcase(os.path.realpath(".")))
        self.assertEqual(identity, "aspire-fleet:" + expected)

    def test_a_linked_folder_and_its_target_give_one_key(self):
        with tempfile.TemporaryDirectory() as folder:
            real, link = Path(folder, "real"), Path(folder, "link")
            real.mkdir()
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
            else:
                link.symlink_to(real)
            try:
                self.assertEqual(keys.part_value(str(link), "path"), keys.part_value(str(real), "path"))
            finally:
                os.rmdir(link) if os.name == "nt" else link.unlink()

    def test_spaces_and_accent_spelling_do_not_make_another_key(self):
        self.assertEqual(keys.canonical("k3d-cluster:cafe\u0301"), keys.render(CLUSTER, {"name": "caf\u00e9"}))
        self.assertEqual(keys.canonical("k3d-cluster: Spine "), keys.render(CLUSTER, {"name": "spine"}))
        with self.assertRaises(keys.KeyFormatError):
            keys.canonical("k3d-cluster: ")

    @unittest.skipUnless(os.name == "nt", "Git Bash paths exist only on Windows")
    def test_git_bash_and_windows_paths_give_one_key(self):
        self.assertEqual(keys.part_value("/c/Repos/App", "path"), keys.part_value("C:\\Repos\\App", "path"))
        self.assertEqual(keys.part_value("/c", "path"), keys.part_value("C:/", "path"))
        self.assertEqual(keys.part_value("\\\\?\\C:\\Repos", "path"), keys.part_value("C:\\Repos", "path"))
        with self.assertRaises(keys.KeyFormatError):  # Git Bash puts /tmp somewhere else than Windows does
            keys.part_value("/tmp/x", "path")

    def test_a_hand_written_folder_key_must_be_canonical(self):
        good = keys.render(FLEET, {"apphost": "."})
        keys.check_parts(good, FLEET)
        keys.check_parts("aspire-fleet:", FLEET)
        with self.assertRaises(keys.KeyFormatError):
            keys.check_parts("aspire-fleet:relative", FLEET)
        if os.name == "nt":
            with self.assertRaises(keys.KeyFormatError) as caught:
                keys.check_parts("aspire-fleet:C:/W/x/Foo.AppHost", FLEET)
            self.assertIn(repr(keys.render(FLEET, {"apphost": "C:\\W\\x\\Foo.AppHost"})), str(caught.exception))

    def test_a_slash_inside_a_name_must_be_encoded(self):
        keys.check_parts("docker-image:org%2Fapp/dev", IMAGE)
        with self.assertRaisesRegex(keys.KeyFormatError, "'docker-image:org/app%2Fdev'"):
            keys.check_parts("docker-image:org/app/dev", IMAGE)
        with self.assertRaisesRegex(keys.KeyFormatError, "'k3d-cluster:org%2Fapp'"):
            keys.check_parts("k3d-cluster:org/app", CLUSTER)

    def test_claim_overlaps_descendants_not_siblings(self):
        self.assertTrue(keys.overlaps("a:x", "a:x/y"))
        self.assertTrue(keys.overlaps("a:x/y", "a:x"))
        self.assertFalse(keys.overlaps("a:x", "a:xy"))
        self.assertFalse(keys.overlaps("a:x", "b:x"))

    def test_type_root_covers_every_instance(self):
        self.assertTrue(keys.covers("k3d-cluster:", "k3d-cluster:spine/images"))
        self.assertTrue(keys.overlaps("k3d-cluster:spine", "k3d-cluster:"))
        self.assertFalse(keys.covers("k3d-cluster:spine", "k3d-cluster:"))

    def test_covers_is_directional_and_case_insensitive(self):
        self.assertTrue(keys.covers("K3D-Cluster:Spine", "k3d-cluster:spine/images"))
        self.assertFalse(keys.covers("k3d-cluster:spine/images", "k3d-cluster:spine"))

    def test_canonical_normalises_escapes(self):
        self.assertEqual(keys.canonical("Docker-Image:Acme%2fWeb/Dev"),
                         "docker-image:acme%2Fweb/dev")

    def test_invalid_identities(self):
        for bad in ("no-type", "a\n:x", "a:x//y", "a:", ":x", "a b:x", "a:x\ny", 7):
            if bad == "a:":
                self.assertEqual(keys.parse(bad), ("a", []))
                continue
            with self.assertRaises(keys.KeyFormatError, msg=repr(bad)):
                keys.parse(bad)
        with self.assertRaises(keys.KeyFormatError):
            keys.part_value("")


if __name__ == "__main__":
    unittest.main()
