"""Model Registry and Version Management module for PII Detection & Redaction MVP.

Manages version-pinned NER and rule-based models, verifying checkpoint integrity
and label spaces according to OPS-01 acceptance criteria.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class ModelMetadata:
    """Metadata describing a version-pinned detection model or pipeline component."""

    id: str
    version: str
    type: str
    framework: str
    language: str
    path: str
    label_space: str
    label_count: int
    description: str
    hf_repo_id: Optional[str] = None
    hf_subfolder: Optional[str] = None
    hf_revision: Optional[str] = None
    required_files: List[str] = field(default_factory=list)

    def get_full_id(self) -> str:
        """Return canonical identifier with version."""
        return f"{self.id}:{self.version}"

    @property
    def has_hf_source(self) -> bool:
        """Return True when this model is backed by a Hugging Face Hub repository."""
        return bool(self.hf_repo_id)


class ModelRegistry:
    """Registry managing model catalog, versions, and local checkpoint verification."""

    def __init__(self, registry_file: Path | str | None = None, repo_root: Path | str | None = None) -> None:
        if repo_root is None:
            self.repo_root = Path(__file__).resolve().parent.parent
        else:
            self.repo_root = Path(repo_root)

        if registry_file is None:
            self.registry_file = self.repo_root / "configs" / "models.json"
        else:
            self.registry_file = Path(registry_file)

        self.registry_version: str = "1.0.0"
        self.default_model: str = "spacy_vn_19_ner"
        self.hf_default_repo_id: Optional[str] = None
        self.hf_default_revision: str = "main"
        self.hf_private: bool = False
        self._models: Dict[str, Dict[str, ModelMetadata]] = {}
        self._load()

    def _load(self) -> None:
        """Load and parse the models manifest JSON file."""
        if not self.registry_file.is_file():
            raise FileNotFoundError(f"Model registry file not found: {self.registry_file}")

        with open(self.registry_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.registry_version = data.get("registry_version", "1.0.0")
        self.taxonomy_version = data.get("taxonomy_version", "1.0.0")
        self.default_model = data.get("default_model", "spacy_vn_19_ner")
        hf_cfg = data.get("huggingface", {})
        self.hf_default_repo_id = hf_cfg.get("default_repo_id")
        self.hf_default_revision = hf_cfg.get("default_revision", "main")
        self.hf_private = bool(hf_cfg.get("private", False))

        for item in data.get("models", []):
            model = ModelMetadata(
                id=item["id"],
                version=item["version"],
                type=item["type"],
                framework=item["framework"],
                language=item["language"],
                path=item["path"],
                label_space=item["label_space"],
                label_count=item["label_count"],
                description=item.get("description", ""),
                hf_repo_id=item.get("hf_repo_id"),
                hf_subfolder=item.get("hf_subfolder"),
                hf_revision=item.get("hf_revision") or (self.hf_default_revision if item.get("hf_repo_id") else None),
                required_files=list(item.get("required_files", [])),
            )
            if model.id not in self._models:
                self._models[model.id] = {}
            self._models[model.id][model.version] = model

    def list_models(self) -> List[ModelMetadata]:
        """Return list of all registered models across all versions."""
        result: List[ModelMetadata] = []
        for v_map in self._models.values():
            result.extend(v_map.values())
        return result

    def list_hf_models(self) -> List[ModelMetadata]:
        """Return all registered models configured with a Hugging Face Hub repository."""
        return [m for m in self.list_models() if m.has_hf_source]

    def get_model(self, model_id: str, version: Optional[str] = None) -> ModelMetadata:
        """Retrieve model metadata by ID and optional version (defaults to latest/1.0.0)."""
        if model_id not in self._models:
            raise KeyError(f"Model ID '{model_id}' is not registered.")

        versions = self._models[model_id]
        if version is None:
            # Pick latest or first available
            version = sorted(versions.keys(), reverse=True)[0]

        if version not in versions:
            raise KeyError(f"Version '{version}' not found for model '{model_id}'. Available: {list(versions.keys())}")

        return versions[version]

    def get_missing_files(self, model_id: str, version: Optional[str] = None) -> List[str]:
        """Return list of missing checkpoint or label-space paths relative to repo_root."""
        model = self.get_model(model_id, version)
        missing: List[str] = []
        model_path = self.repo_root / model.path
        label_space_path = self.repo_root / model.label_space

        if not label_space_path.is_file():
            missing.append(model.label_space)

        if not model_path.exists():
            missing.append(model.path)
            return missing

        for rel_file in model.required_files:
            if not (model_path / rel_file).is_file():
                missing.append(f"{model.path}/{rel_file}")

        return missing

    def verify_checkpoints(self) -> Dict[str, bool]:
        """Verify that checkpoint paths, required weight files, and label spaces exist on disk."""
        status = {}
        for model in self.list_models():
            status[model.get_full_id()] = len(self.get_missing_files(model.id, model.version)) == 0
        return status

    def load_label_space(self, model_id: str, version: Optional[str] = None) -> List[str]:
        """Load and return label class list for a given model."""
        meta = self.get_model(model_id, version)
        label_file = self.repo_root / meta.label_space
        with open(label_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        classes = data.get("span_class_names", [])
        return [c for c in classes if c != "O"]


# Global default registry instance
_REGISTRY_INSTANCE: ModelRegistry | None = None


def get_model_registry() -> ModelRegistry:
    """Retrieve global cached ModelRegistry instance."""
    global _REGISTRY_INSTANCE
    if _REGISTRY_INSTANCE is None:
        _REGISTRY_INSTANCE = ModelRegistry()
    return _REGISTRY_INSTANCE


if __name__ == "__main__":
    reg = get_model_registry()
    print(f"Registry Version: {reg.registry_version}")
    print(f"Total Models Registered: {len(reg.list_models())}")
    for m in reg.list_models():
        print(f" - {m.get_full_id()} [{m.framework}] -> {m.path}")
    print(f"Checkpoints status: {reg.verify_checkpoints()}")
