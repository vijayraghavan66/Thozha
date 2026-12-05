"""Offline cache/source-policy checks; these tests never build or fake app JNI."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_PATH = Path(__file__).resolve().parents[1] / "build_android_tdlib.py"
_SPEC = importlib.util.spec_from_file_location("tdlib_recipe_under_test", _PATH)
assert _SPEC and _SPEC.loader
recipe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(recipe)


class RecipePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tdlib-policy-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bindings = self.root / "bindings"
        self.bindings.mkdir()
        hashes = {}
        for name in ("Client.java", "TdApi.java"):
            path = self.bindings / name
            path.write_text("fixture text: " + name)
            hashes[name] = recipe.sha256(path)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(recipe, "BINDING_HASHES", hashes).start()
        # Cache policy is exercised separately from genuine ELF validation.
        # This small text fixture is never installed into app/jniLibs.
        self.output = self.root / "cached-artifact.fixture"
        self.output.write_bytes(b"fixture bytes")
        mock.patch.object(
            recipe,
            "inspect_binary",
            side_effect=lambda path, _readelf: {"sha256": recipe.sha256(path)},
        ).start()
        self.metadata = {
            "schema": 1,
            "sources": copy.deepcopy(recipe.SOURCE_PINS),
            "target": copy.deepcopy(recipe.TARGET),
            "bindings": hashes,
            "openssl_signature_primary": recipe.SIGNING_KEY,
            "native_build_completed": True,
            "recipe_sha256": recipe.sha256(_PATH),
            "binary": {"sha256": recipe.sha256(self.output)},
        }
        self.write_metadata()

    def write_metadata(self, value=None):
        recipe.manifest_path(self.output).write_text(
            json.dumps(self.metadata if value is None else value)
        )

    def validate(self):
        return recipe.verify_existing(
            self.output, Path("unused-readelf"), self.bindings
        )

    def test_complete_matching_cache_is_accepted(self):
        self.assertEqual(self.validate(), self.metadata)

    def test_mutated_artifact_is_rejected(self):
        self.output.write_bytes(b"different bytes")
        with self.assertRaisesRegex(RuntimeError, "bytes differ"):
            self.validate()

    def test_missing_manifest_does_not_adopt_existing_bytes(self):
        recipe.manifest_path(self.output).unlink()
        with self.assertRaisesRegex(RuntimeError, "missing.*provenance"):
            self.validate()

    def test_stale_source_target_recipe_and_completion_are_rejected(self):
        mutations = (
            ("schema", 0),
            ("sources", {}),
            ("target", {"abi": "x86_64"}),
            ("bindings", {}),
            ("openssl_signature_primary", "untrusted"),
            ("native_build_completed", False),
            ("recipe_sha256", "0" * 64),
        )
        for key, value in mutations:
            with self.subTest(field=key):
                changed = copy.deepcopy(self.metadata)
                changed[key] = value
                self.write_metadata(changed)
                with self.assertRaisesRegex(RuntimeError, "provenance differs"):
                    self.validate()

    def test_changed_tracked_api_is_rejected_before_cache_acceptance(self):
        (self.bindings / "TdApi.java").write_text("changed API")
        with self.assertRaisesRegex(RuntimeError, "Java bindings differ"):
            self.validate()

    def test_verified_download_cache_needs_no_network(self):
        source = self.root / "source.archive"
        source.write_bytes(b"pinned source")
        with mock.patch.object(recipe.urllib.request, "urlopen") as network:
            actual = recipe.download(
                "https://unused.invalid/", source, recipe.sha256(source), 100
            )
        self.assertEqual(actual, source)
        network.assert_not_called()

    def test_corrupted_download_cache_is_neither_used_nor_overwritten(self):
        source = self.root / "source.archive"
        source.write_bytes(b"corrupt source")
        with (
            mock.patch.object(recipe.urllib.request, "urlopen") as network,
            self.assertRaisesRegex(RuntimeError, "Invalid cached source"),
        ):
            recipe.download("https://unused.invalid/", source, "0" * 64, 100)
        network.assert_not_called()
        self.assertEqual(source.read_bytes(), b"corrupt source")

    def test_bad_checksum_or_oversize_download_leaves_no_partial_artifact(self):
        for expected, limit in (
            ("0" * 64, 100),
            (hashlib.sha256(b"fixture").hexdigest(), 2),
        ):
            with self.subTest(limit=limit):
                response = io.BytesIO(b"fixture")
                response.url = "https://official.invalid/fixture"
                target = self.root / "download.archive"
                with (
                    mock.patch.object(
                        recipe.urllib.request, "urlopen", return_value=response
                    ),
                    self.assertRaises(RuntimeError),
                ):
                    recipe.download(response.url, target, expected, limit)
                self.assertFalse(target.exists())
                self.assertEqual(list(self.root.glob("download.archive.partial-*")), [])

    def test_archive_path_escape_is_rejected_before_extraction(self):
        archive = self.root / "source.tar.gz"
        with tarfile.open(archive, "w:gz") as stream:
            member = tarfile.TarInfo("expected/../../outside")
            member.size = 1
            stream.addfile(member, io.BytesIO(b"x"))
        with self.assertRaisesRegex(RuntimeError, "Unexpected source archive path"):
            recipe.extract_source(archive, self.root / "extract", "expected")
        self.assertFalse((self.root / "extract").exists())


if __name__ == "__main__":
    unittest.main()
