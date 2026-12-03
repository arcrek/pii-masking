"""Unit tests for Hugging Face Hub checkpoint sync, registry metadata, and token hygiene.

All filesystem and Hugging Face Hub tests run against isolated TemporaryDirectory fixtures
so tests pass cleanly on fresh git clones / CI without pre-downloaded 2.6 GiB weights
and never touch or leak local `.env` credentials.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from config.logger import SafeFormatter
from config.model_registry import ModelRegistry
from scripts import hf_models
from scripts.check_secrets import scan_directory, scan_file


def _create_mock_workspace(
    root: Path,
    *,
    include_opf_weights: bool = True,
    include_spacy_weights: bool = True,
    opf_revision: str = "rev-opf-111",
    spacy_revision: str = "rev-spacy-111",
) -> Path:
    """Create a minimal self-contained repo layout for isolated HF sync tests."""
    (root / "configs").mkdir(parents=True, exist_ok=True)
    (root / "checkpoints" / "opf_vn_19").mkdir(parents=True, exist_ok=True)
    (root / "checkpoints" / "spacy_vn_19_ner" / "ner").mkdir(parents=True, exist_ok=True)

    (root / "checkpoints" / "opf_vn_19_label_space.json").write_text(
        json.dumps({"span_class_names": ["O", "EMAIL", "GIVENNAME"]}), encoding="utf-8"
    )
    (root / "checkpoints" / "opf_vn_19" / "config.json").write_text("{}", encoding="utf-8")
    (root / "checkpoints" / "opf_vn_19" / "train_stdout.log").write_text("training log\n", encoding="utf-8")
    (root / "checkpoints" / "opf_vn_19" / "finetune_summary.json").write_text(
        json.dumps({"best_metric": 0.065, "best_epoch": 4, "serialized_param_dtype": "bfloat16"}),
        encoding="utf-8",
    )
    if include_opf_weights:
        (root / "checkpoints" / "opf_vn_19" / "model.safetensors").write_bytes(b"fake-safetensors-weights")

    (root / "checkpoints" / "spacy_vn_19_ner" / "config.cfg").write_text("[nlp]\n", encoding="utf-8")
    (root / "checkpoints" / "spacy_vn_19_ner" / "meta.json").write_text("{}", encoding="utf-8")
    (root / "checkpoints" / "spacy_vn_19_ner" / "spacy_finetune_summary.json").write_text(
        json.dumps({"best_dev_exact_f1": 0.8638, "best_epoch": 14, "spacy_version": "3.8.18"}),
        encoding="utf-8",
    )
    if include_spacy_weights:
        (root / "checkpoints" / "spacy_vn_19_ner" / "ner" / "model").write_bytes(b"fake-spacy-weights")

    manifest = {
        "registry_version": "1.0.0",
        "updated_at": "2026-12-03",
        "default_model": "spacy_vn_19_ner",
        "taxonomy_version": "1.0.0",
        "huggingface": {
            "default_repo_id": "arcrek/pii-masking-vn-19",
            "default_revision": opf_revision,
            "private": False,
        },
        "models": [
            {
                "id": "spacy_vn_19_ner",
                "version": "1.0.0",
                "type": "ner",
                "framework": "spacy",
                "language": "vi",
                "path": "checkpoints/spacy_vn_19_ner",
                "label_space": "checkpoints/opf_vn_19_label_space.json",
                "label_count": 2,
                "hf_repo_id": "arcrek/pii-masking-vn-19",
                "hf_subfolder": "spacy_vn_19_ner",
                "hf_revision": spacy_revision,
                "required_files": ["config.cfg", "meta.json", "ner/model"],
                "description": "spaCy Vietnamese NER",
            },
            {
                "id": "opf_vn_19",
                "version": "1.0.0",
                "type": "openpii-filter",
                "framework": "safetensors",
                "language": "vi",
                "path": "checkpoints/opf_vn_19",
                "label_space": "checkpoints/opf_vn_19_label_space.json",
                "label_count": 2,
                "hf_repo_id": "arcrek/pii-masking-vn-19",
                "hf_subfolder": "opf_vn_19",
                "hf_revision": opf_revision,
                "required_files": ["config.json", "model.safetensors"],
                "description": "OpenPII-Filter Vietnamese",
            },
            {
                "id": "vn_rules_19",
                "version": "1.0.0",
                "type": "rule-based",
                "framework": "regex",
                "language": "vi",
                "path": "app/ml_service/rules/vn_rules.py",
                "label_space": "checkpoints/opf_vn_19_label_space.json",
                "label_count": 2,
                "description": "Regex rules",
            },
        ],
    }
    (root / "configs" / "models.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return root


class TestHuggingFaceRegistryAndSync(unittest.TestCase):
    """Verify ModelRegistry HF extensions and scripts/hf_models.py behavior."""

    def test_real_repo_registry_exposes_hf_metadata_for_both_checkpoints(self) -> None:
        registry = ModelRegistry()
        self.assertEqual(registry.hf_default_repo_id, "arcrek/pii-masking-vn-19")
        self.assertFalse(registry.hf_private)

        hf_ids = {m.id for m in registry.list_hf_models()}
        self.assertEqual(hf_ids, {"spacy_vn_19_ner", "opf_vn_19"})

        opf = registry.get_model("opf_vn_19")
        self.assertEqual(opf.hf_subfolder, "opf_vn_19")
        self.assertIn("model.safetensors", opf.required_files)

        spacy_m = registry.get_model("spacy_vn_19_ner")
        self.assertEqual(spacy_m.hf_subfolder, "spacy_vn_19_ner")
        self.assertIn("ner/model", spacy_m.required_files)

    def test_missing_required_file_detected_by_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir), include_opf_weights=False)
            reg = ModelRegistry(repo_root=root)

            missing = reg.get_missing_files("opf_vn_19")
            self.assertEqual(missing, ["checkpoints/opf_vn_19/model.safetensors"])
            self.assertFalse(reg.verify_checkpoints()["opf_vn_19:1.0.0"])

            (root / "checkpoints" / "opf_vn_19" / "model.safetensors").write_bytes(b"weights")
            self.assertEqual(reg.get_missing_files("opf_vn_19"), [])
            self.assertTrue(reg.verify_checkpoints()["opf_vn_19:1.0.0"])

    def test_collect_upload_files_excludes_logs_dotfiles_and_includes_label_space(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir))
            (root / "checkpoints" / "opf_vn_19" / ".hidden_cache").write_text("x", encoding="utf-8")
            reg = ModelRegistry(repo_root=root)
            models = hf_models.select_models(reg, "all")

            pairs = hf_models.collect_upload_files(models, repo_root=root)
            remote_paths = {remote for _, remote in pairs}

            self.assertIn("opf_vn_19/config.json", remote_paths)
            self.assertIn("opf_vn_19/model.safetensors", remote_paths)
            self.assertIn("spacy_vn_19_ner/ner/model", remote_paths)
            self.assertIn("opf_vn_19_label_space.json", remote_paths)
            self.assertFalse(any(p.endswith(".log") for p in remote_paths))
            self.assertFalse(any(".hidden_cache" in p for p in remote_paths))

    def test_collect_upload_files_rejects_symlinks_and_secret_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir))
            outside = root / "secret.txt"
            outside.write_text("top-secret", encoding="utf-8")
            link = root / "checkpoints" / "opf_vn_19" / "escape.txt"
            link.symlink_to(outside)

            reg = ModelRegistry(repo_root=root)
            models = hf_models.select_models(reg, "opf_vn_19")
            with self.assertRaisesRegex(ValueError, "symlink"):
                hf_models.collect_upload_files(models, repo_root=root)

            link.unlink()
            leaked = root / "checkpoints" / "opf_vn_19" / "notes.txt"
            leaked.write_text("token=" + "hf_" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "secret scanner"):
                hf_models.collect_upload_files(models, repo_root=root)

    def test_validate_subfolder_rejects_traversal(self) -> None:
        with self.assertRaises(ValueError):
            hf_models.validate_subfolder("../escape")
        with self.assertRaises(ValueError):
            hf_models.validate_subfolder("/absolute")
        with self.assertRaises(ValueError):
            hf_models.validate_subfolder(".hidden")
        self.assertEqual(hf_models.validate_subfolder("opf_vn_19"), "opf_vn_19")

    def test_render_model_card_contains_frontmatter_and_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir))
            reg = ModelRegistry(repo_root=root)
            models = hf_models.select_models(reg, "all")
            card = hf_models.render_model_card("arcrek/pii-masking-vn-19", models, repo_root=root)

            self.assertTrue(card.startswith("---\n"))
            self.assertIn("opf_vn_19", card)
            self.assertIn("spacy_vn_19_ner", card)
            self.assertIn("arcrek/pii-masking-vn-19", card)

    def test_resolve_hf_token_reads_dotenv_when_env_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            fake_token = "hf_" + "TestTokenValue1234567890"
            (root / ".env").write_text(f"HF_TOKEN={fake_token}\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(hf_models.resolve_hf_token(repo_root=root), fake_token)

    def test_empty_env_example_values_do_not_override_pinned_revision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir), opf_revision="sha-pinned-999", spacy_revision="sha-pinned-999")
            (root / ".env").write_text("HF_REPO_ID=\nHF_REVISION=\nHF_TOKEN=\n", encoding="utf-8")
            reg = ModelRegistry(repo_root=root)
            models = hf_models.select_models(reg, "all")

            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(hf_models.resolve_revision(reg, models, repo_root=root), "sha-pinned-999")
                self.assertEqual(hf_models.resolve_repo_id(reg, models, repo_root=root), "arcrek/pii-masking-vn-19")

    def test_pin_registry_revision_updates_only_targeted_model_when_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir), opf_revision="rev-1", spacy_revision="rev-1")
            manifest_path = root / "configs" / "models.json"

            hf_models.pin_registry_revision(
                repo_id="custom/pii-vn",
                revision="deadbeef1234",
                model_ids=["opf_vn_19"],
                registry_file=manifest_path,
                update_defaults=False,
            )

            updated = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["huggingface"]["default_revision"], "rev-1")
            by_id = {m["id"]: m for m in updated["models"]}
            self.assertEqual(by_id["opf_vn_19"]["hf_revision"], "deadbeef1234")
            self.assertEqual(by_id["spacy_vn_19_ner"]["hf_revision"], "rev-1")
            self.assertNotIn("hf_revision", by_id["vn_rules_19"])

    def test_cmd_upload_uses_public_repo_and_single_commit_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir))
            mock_api = mock.MagicMock()
            mock_api.whoami.return_value = {"name": "arcrek"}
            mock_api.create_commit.return_value = SimpleNamespace(
                oid="abc123def456",
                commit_url="https://huggingface.co/arcrek/pii-masking-vn-19/commit/abc123def456",
            )
            fake_add = lambda **kwargs: kwargs  # noqa: E731
            mock_hf_api_cls = mock.MagicMock(return_value=mock_api)

            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(hf_models, "REPO_ROOT", root),
                mock.patch.object(hf_models, "_import_hf", return_value=(fake_add, mock_hf_api_cls, mock.MagicMock())),
                mock.patch.object(hf_models, "resolve_hf_token", return_value="hf_" + "MockToken123456789012"),
            ):
                rc = hf_models.main(["upload", "--model", "all", "--pin"])

            self.assertEqual(rc, 0)
            mock_api.create_repo.assert_called_once_with(
                repo_id="arcrek/pii-masking-vn-19",
                repo_type="model",
                private=False,
                exist_ok=True,
            )
            commit_kwargs = mock_api.create_commit.call_args.kwargs
            op_paths = {op["path_in_repo"] for op in commit_kwargs["operations"]}
            self.assertIn("README.md", op_paths)
            self.assertIn("opf_vn_19/model.safetensors", op_paths)
            self.assertIn("spacy_vn_19_ner/ner/model", op_paths)

            manifest = json.loads((root / "configs" / "models.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["huggingface"]["default_revision"], "abc123def456")

    def test_cmd_upload_fails_when_required_weights_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir), include_opf_weights=False)
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(hf_models, "REPO_ROOT", root),
            ):
                rc = hf_models.main(["upload", "--model", "opf_vn_19"])
            self.assertEqual(rc, 1)

    def test_cmd_download_groups_by_revision_and_verifies_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(
                Path(tmp_dir),
                include_opf_weights=False,
                include_spacy_weights=False,
                opf_revision="rev-opf-222",
                spacy_revision="rev-spacy-333",
            )

            def fake_snapshot_download(**kwargs: object) -> str:
                local_dir = Path(str(kwargs["local_dir"]))
                patterns = list(kwargs.get("allow_patterns") or [])
                if "opf_vn_19/**" in patterns:
                    (local_dir / "opf_vn_19" / "model.safetensors").write_bytes(b"downloaded-opf")
                if "spacy_vn_19_ner/**" in patterns:
                    (local_dir / "spacy_vn_19_ner" / "ner" / "model").write_bytes(b"downloaded-spacy")
                return str(local_dir)

            mock_snapshot = mock.MagicMock(side_effect=fake_snapshot_download)
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(hf_models, "REPO_ROOT", root),
                mock.patch.object(hf_models, "_import_hf", return_value=(mock.MagicMock(), mock.MagicMock(), mock_snapshot)),
            ):
                rc_dry = hf_models.main(["download", "--model", "all", "--dry-run"])
                self.assertEqual(rc_dry, 0)
                mock_snapshot.assert_not_called()

                rc = hf_models.main(["download", "--model", "all"])
                self.assertEqual(rc, 0)
                self.assertEqual(mock_snapshot.call_count, 2)
                revisions_requested = {call.kwargs["revision"] for call in mock_snapshot.call_args_list}
                self.assertEqual(revisions_requested, {"rev-opf-222", "rev-spacy-333"})

    def test_cmd_download_fails_when_post_download_verification_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = _create_mock_workspace(Path(tmp_dir), include_opf_weights=False)
            mock_snapshot = mock.MagicMock()  # Does not write model.safetensors
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(hf_models, "REPO_ROOT", root),
                mock.patch.object(hf_models, "_import_hf", return_value=(mock.MagicMock(), mock.MagicMock(), mock_snapshot)),
            ):
                rc = hf_models.main(["download", "--model", "opf_vn_19"])
            self.assertEqual(rc, 1)


class TestHuggingFaceTokenHygiene(unittest.TestCase):
    """Ensure HF tokens are detected by check_secrets and masked by SafeFormatter."""

    def test_secret_scanner_catches_hf_token_and_redacts_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            sample = root / "leak.py"
            synthetic_token = "hf_" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234"
            sample.write_text(f"TOKEN = '{synthetic_token}'\n", encoding="utf-8")
            findings = scan_file(sample, root)
            self.assertTrue(any(rule == "Hugging Face Token" for _, rule, _ in findings))
            self.assertTrue(all(snippet == "[REDACTED]" for _, _, snippet in findings))

    def test_secret_scanner_skips_gitignored_dotenv_but_catches_tracked_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / ".gitignore").write_text(".env\n", encoding="utf-8")
            (root / ".env").write_text("HF_TOKEN=" + "hf_" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234\n", encoding="utf-8")

            # Untracked + gitignored .env is allowed locally
            self.assertEqual(scan_directory(root), 0)

            # Force-tracked .env must still be caught!
            subprocess.run(["git", "add", "-f", ".env"], cwd=root, check=True)
            self.assertEqual(scan_directory(root), 1)

    def test_safe_logger_and_scrub_secrets_redact_hf_token(self) -> None:
        formatter = SafeFormatter(scrub_pii=True)
        synthetic_token = "hf_" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234"
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg=f"Uploading with token {synthetic_token} now",
            args=(),
            exc_info=None,
        )
        formatted = formatter.format(record)
        self.assertIn("[REDACTED_HF_TOKEN]", formatted)
        self.assertNotIn(synthetic_token, formatted)

        scrubbed = hf_models.scrub_secrets(f"HTTP error with {synthetic_token}")
        self.assertIn("[REDACTED_HF_TOKEN]", scrubbed)
        self.assertNotIn(synthetic_token, scrubbed)


if __name__ == "__main__":
    unittest.main()
