#!/usr/bin/env python3
"""Hugging Face Hub checkpoint sync CLI for PII Detection & Secure PDF Redaction MVP.

Manages uploading, downloading, pinning, and inspecting versioned checkpoints
registered in configs/models.json (`opf_vn_19`, `spacy_vn_19_ner`).

Security:
- Never logs, prints, or persists HF_TOKEN (stderr errors are scrubbed via SafeFormatter patterns).
- Reads HF_TOKEN from environment or project `.env` (gitignored) on demand.
- Rejects symlinks, path traversal, dotfiles, forbidden secret files, and leaked secrets before upload.
- Public repositories can be downloaded without any token.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config.logger import SECRET_PATTERNS  # noqa: E402
from config.model_registry import ModelMetadata, ModelRegistry  # noqa: E402
from config.system_config import _parse_dotenv  # noqa: E402
from scripts.check_secrets import FORBIDDEN_FILE_PATTERNS, scan_file  # noqa: E402

UPLOAD_EXCLUDE_SUFFIXES = {".log", ".pyc", ".pyo", ".tmp"}
UPLOAD_EXCLUDE_NAMES = {".DS_Store", "Thumbs.db", "__pycache__"}


def scrub_secrets(text: str) -> str:
    """Scrub known secret/token patterns from arbitrary error strings."""
    sanitized = text
    for pattern, replacement in SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def resolve_hf_token(repo_root: Path | None = None) -> Optional[str]:
    """Resolve Hugging Face token from environment or project .env without logging it."""
    root = repo_root or REPO_ROOT
    for env_key in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val

    dotenv_path = root / ".env"
    if dotenv_path.is_file():
        dotenv_vals = _parse_dotenv(dotenv_path)
        for env_key in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
            val = dotenv_vals.get(env_key, "").strip()
            if val:
                return val

    return None


def resolve_env_override(key: str, repo_root: Path | None = None) -> Optional[str]:
    """Read a non-secret configuration override from environment or project .env."""
    root = repo_root or REPO_ROOT
    val = os.environ.get(key, "").strip()
    if val:
        return val
    dotenv_path = root / ".env"
    if dotenv_path.is_file():
        val = _parse_dotenv(dotenv_path).get(key, "").strip()
        if val:
            return val
    return None


def format_bytes(num_bytes: int) -> str:
    """Format byte size into a compact human-readable string."""
    size = float(num_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024.0 or unit == "TiB":
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{num_bytes} B"


def directory_size(path: Path) -> int:
    """Return total byte size of a non-symlink file or directory."""
    if path.is_symlink():
        return 0
    if path.is_file():
        return path.stat().st_size
    if not path.is_dir():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())


def validate_subfolder(subfolder: str) -> str:
    """Ensure hf_subfolder is a safe relative POSIX path with no traversal or root prefix."""
    cleaned = subfolder.strip()
    if not cleaned:
        raise ValueError("Invalid empty hf_subfolder.")
    posix = PurePosixPath(cleaned)
    if posix.is_absolute() or cleaned.startswith("/") or "\\" in cleaned:
        raise ValueError(f"Unsafe hf_subfolder '{subfolder}': must be a relative POSIX path.")
    if any(part in ("", ".", "..") or part.startswith(".") for part in posix.parts):
        raise ValueError(f"Unsafe hf_subfolder '{subfolder}': traversal or hidden path segment rejected.")
    return posix.as_posix()


def select_models(registry: ModelRegistry, selector: str) -> List[ModelMetadata]:
    """Resolve `--model` selector ('all' or a specific model ID) to HF-backed models."""
    hf_models = registry.list_hf_models()
    if selector == "all":
        if not hf_models:
            raise ValueError("No Hugging Face-backed models are configured in configs/models.json.")
        return hf_models

    model = registry.get_model(selector)
    if not model.has_hf_source:
        raise ValueError(f"Model '{selector}' does not declare an hf_repo_id in configs/models.json.")
    return [model]


def resolve_repo_id(
    registry: ModelRegistry,
    models: Sequence[ModelMetadata],
    cli_repo_id: Optional[str] = None,
    repo_root: Path | None = None,
) -> str:
    """Determine effective Hugging Face repo ID from CLI, env/.env, or registry."""
    if cli_repo_id and cli_repo_id.strip():
        return cli_repo_id.strip()

    env_repo = resolve_env_override("HF_REPO_ID", repo_root=repo_root)
    if env_repo:
        return env_repo

    for model in models:
        if model.hf_repo_id:
            return model.hf_repo_id

    if registry.hf_default_repo_id:
        return registry.hf_default_repo_id

    raise ValueError("No Hugging Face repo_id configured. Pass --repo-id or set HF_REPO_ID.")


def resolve_revision(
    registry: ModelRegistry,
    models: Sequence[ModelMetadata],
    cli_revision: Optional[str] = None,
    repo_root: Path | None = None,
) -> str:
    """Determine effective Hugging Face revision (branch, tag, or commit SHA)."""
    if cli_revision and cli_revision.strip():
        return cli_revision.strip()

    env_rev = resolve_env_override("HF_REVISION", repo_root=repo_root)
    if env_rev:
        return env_rev

    revisions = {m.hf_revision for m in models if m.hf_revision}
    if len(revisions) == 1:
        return next(iter(revisions))

    return registry.hf_default_revision or "main"


def _validate_upload_candidate(file_path: Path, boundary_dir: Path, repo_root: Path) -> None:
    """Reject symlinks, path escapes, forbidden secret filenames, and secret leaks."""
    if file_path.is_symlink():
        raise ValueError(f"Refusing to upload symlink: {file_path}")

    resolved_file = file_path.resolve()
    if not resolved_file.is_relative_to(boundary_dir):
        raise ValueError(f"Refusing to upload file outside checkpoint boundary: {file_path}")

    for pattern in FORBIDDEN_FILE_PATTERNS:
        if pattern.match(file_path.name):
            raise ValueError(f"Refusing to upload forbidden secret file '{file_path.name}'.")

    findings = scan_file(resolved_file, repo_root)
    if findings:
        rules = sorted({rule for _, rule, _ in findings})
        raise ValueError(
            f"Refusing to upload '{file_path.name}': secret scanner matched {', '.join(rules)}."
        )


def collect_upload_files(
    models: Sequence[ModelMetadata],
    repo_root: Path | None = None,
) -> List[Tuple[Path, str]]:
    """Collect validated (local_path, path_in_repo) pairs for selected models and label spaces."""
    root = (repo_root or REPO_ROOT).resolve()
    checkpoints_root = (root / "checkpoints").resolve()
    collected: Dict[str, Path] = {}

    for model in models:
        raw_model_path = root / model.path
        if raw_model_path.is_symlink():
            raise ValueError(f"Refusing to upload symlinked checkpoint path for '{model.id}': {model.path}")
        model_dir = raw_model_path.resolve()
        if not model_dir.is_relative_to(root):
            raise ValueError(f"Checkpoint path for '{model.id}' escapes repository root: {model.path}")
        if not model_dir.exists():
            raise FileNotFoundError(f"Checkpoint path missing for '{model.id}': {model.path}")

        subfolder = validate_subfolder(model.hf_subfolder or model.id)
        if model_dir.is_dir():
            for file_path in sorted(model_dir.rglob("*")):
                rel_parts = file_path.relative_to(model_dir).parts
                if any(part in UPLOAD_EXCLUDE_NAMES or part.startswith(".") for part in rel_parts):
                    continue
                if file_path.is_symlink():
                    raise ValueError(f"Refusing to upload symlink inside checkpoint '{model.id}': {file_path}")
                if not file_path.is_file():
                    continue
                if file_path.suffix.lower() in UPLOAD_EXCLUDE_SUFFIXES:
                    continue
                _validate_upload_candidate(file_path, boundary_dir=model_dir, repo_root=root)
                rel = file_path.relative_to(model_dir).as_posix()
                collected[f"{subfolder}/{rel}"] = file_path.resolve()
        else:
            _validate_upload_candidate(raw_model_path, boundary_dir=root, repo_root=root)
            collected[f"{subfolder}/{model_dir.name}"] = model_dir

        raw_label_file = root / model.label_space
        if raw_label_file.exists():
            _validate_upload_candidate(raw_label_file, boundary_dir=root, repo_root=root)
            label_file = raw_label_file.resolve()
            if label_file.is_file():
                try:
                    label_rel = label_file.relative_to(checkpoints_root).as_posix()
                except ValueError:
                    label_rel = label_file.name
                collected[label_rel] = label_file

    return [(local_path, repo_path) for repo_path, local_path in sorted(collected.items())]


def render_model_card(
    repo_id: str,
    models: Sequence[ModelMetadata],
    repo_root: Path | None = None,
) -> str:
    """Generate a clean Hugging Face Model Card (README.md) from local checkpoint summaries."""
    root = repo_root or REPO_ROOT
    included_ids = {m.id for m in models}

    opf_summary_path = root / "checkpoints" / "opf_vn_19" / "finetune_summary.json"
    spacy_summary_path = root / "checkpoints" / "spacy_vn_19_ner" / "spacy_finetune_summary.json"

    opf_summary = (
        json.loads(opf_summary_path.read_text(encoding="utf-8"))
        if "opf_vn_19" in included_ids and opf_summary_path.is_file()
        else {}
    )
    spacy_summary = (
        json.loads(spacy_summary_path.read_text(encoding="utf-8"))
        if "spacy_vn_19_ner" in included_ids and spacy_summary_path.is_file()
        else {}
    )

    model_rows = []
    for m in models:
        subfolder = validate_subfolder(m.hf_subfolder or m.id)
        size_str = format_bytes(directory_size(root / m.path))
        model_rows.append(
            f"| `{m.id}` | `{m.version}` | `{m.framework}` | `{subfolder}/` | {size_str} | {m.description} |"
        )
    models_table = "\n".join(model_rows)

    metrics_lines = []
    if opf_summary:
        best_val = opf_summary.get("best_metric")
        best_epoch = opf_summary.get("best_epoch")
        dtype = opf_summary.get("serialized_param_dtype", "bfloat16")
        metrics_lines.append(
            f"- **`opf_vn_19`** (`{dtype}`): best validation loss `{best_val:.4f}` at epoch `{best_epoch}` "
            f"({opf_summary.get('num_train_examples', '?')} train / {opf_summary.get('num_validation_examples', '?')} dev examples)."
            if isinstance(best_val, (int, float))
            else f"- **`opf_vn_19`** (`{dtype}`): fine-tuned OpenPII-Filter checkpoint."
        )
    if spacy_summary:
        best_f1 = spacy_summary.get("best_dev_exact_f1")
        best_epoch = spacy_summary.get("best_epoch")
        metrics_lines.append(
            f"- **`spacy_vn_19_ner`** (spaCy `{spacy_summary.get('spacy_version', '3.8')}`): "
            f"best dev exact F1 `{best_f1:.4f}` at epoch `{best_epoch}` "
            f"({spacy_summary.get('num_train_docs', '?')} train / {spacy_summary.get('num_dev_docs', '?')} dev docs)."
            if isinstance(best_f1, (int, float))
            else "- **`spacy_vn_19_ner`**: fine-tuned spaCy Vietnamese NER checkpoint."
        )
    metrics_block = "\n".join(metrics_lines) or "- See per-model `finetune_summary.json` files."

    labels: List[str] = []
    if models:
        label_file = root / models[0].label_space
        if label_file.is_file():
            raw_labels = json.loads(label_file.read_text(encoding="utf-8")).get("span_class_names", [])
            labels = [lbl for lbl in raw_labels if lbl != "O"]
    labels_line = ", ".join(f"`{lbl}`" for lbl in labels) if labels else "19 Vietnamese PII classes"

    return f"""---
language:
  - vi
pipeline_tag: token-classification
tags:
  - pii
  - pii-detection
  - ner
  - vietnamese
  - spacy
  - openpii-filter
  - safetensors
---

# Vietnamese PII Detection Checkpoints (`{repo_id}`)

Fine-tuned Vietnamese Personally Identifiable Information (PII) detection checkpoints for the **PII Detection & Secure PDF Redaction MVP**.

## Included Checkpoints

| Model ID | Version | Framework | Subfolder | Size | Description |
| :--- | :---: | :---: | :--- | :---: | :--- |
{models_table}

## Label Space ({len(labels) or 19} Classes)

{labels_line}

## Validation Highlights

{metrics_block}

## Usage

Download checkpoints into `./checkpoints` using the project helper:

```bash
python3 scripts/hf_models.py download --repo-id {repo_id} --model all
```

Or download a single checkpoint directly with `huggingface_hub`:

```python
from huggingface_hub import snapshot_download

snapshot_download(
    repo_id="{repo_id}",
    local_dir="./checkpoints",
    allow_patterns=["opf_vn_19/**", "opf_vn_19_label_space.json"],
)
```
"""


def pin_registry_revision(
    repo_id: str,
    revision: str,
    model_ids: Iterable[str],
    registry_file: Path | None = None,
    update_defaults: bool = True,
    model_versions: Optional[Dict[str, str]] = None,
) -> None:
    """Pin hf_repo_id and hf_revision into configs/models.json."""
    target_file = registry_file or (REPO_ROOT / "configs" / "models.json")
    data = json.loads(target_file.read_text(encoding="utf-8"))
    target_ids = set(model_ids)

    data.setdefault("huggingface", {})
    if update_defaults:
        data["huggingface"]["default_repo_id"] = repo_id
        data["huggingface"]["default_revision"] = revision
    data["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for item in data.get("models", []):
        item_id = item.get("id")
        if item_id not in target_ids:
            continue
        if model_versions and item_id in model_versions and item.get("version") != model_versions[item_id]:
            continue
        item["hf_repo_id"] = repo_id
        item["hf_revision"] = revision

    target_file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _import_hf() -> Tuple[object, object, object]:
    """Lazily import huggingface_hub symbols with a clear install hint on failure."""
    try:
        from huggingface_hub import CommitOperationAdd, HfApi, snapshot_download
    except ImportError as exc:
        raise RuntimeError(
            "huggingface_hub is not installed. Run `pip install huggingface-hub` or `make setup`."
        ) from exc
    return CommitOperationAdd, HfApi, snapshot_download


def cmd_status(args: argparse.Namespace) -> int:
    """Print local checkpoint readiness, HF mapping, and auth status (without revealing tokens)."""
    registry = ModelRegistry(repo_root=REPO_ROOT)
    models = select_models(registry, args.model)
    repo_id = resolve_repo_id(registry, models, args.repo_id, repo_root=REPO_ROOT)
    revision = resolve_revision(registry, models, args.revision, repo_root=REPO_ROOT)
    token = resolve_hf_token(repo_root=REPO_ROOT)

    print(
        f"Hugging Face Repo : {repo_id} "
        f"(revision: {revision}, default visibility: {'private' if registry.hf_private else 'public'})"
    )

    auth_summary = "not authenticated (anonymous public downloads OK; set HF_TOKEN in .env for uploads)"
    try:
        _, HfApi, _ = _import_hf()
    except RuntimeError as exc:
        auth_summary = f"unavailable ({exc})"
    else:
        api = HfApi(token=token)
        if token is not None:
            try:
                info = api.whoami()
                auth_summary = f"authenticated as '{info.get('name', 'unknown')}' (via HF_TOKEN)"
            except Exception as exc:
                auth_summary = f"HF_TOKEN present but whoami check failed: {type(exc).__name__}"
        else:
            try:
                info = api.whoami()
                auth_summary = f"authenticated as '{info.get('name', 'unknown')}' (via HF CLI cache)"
            except Exception:
                pass

    print(f"Hugging Face Auth : {auth_summary}")
    print("\nRegistered HF Checkpoints:")
    all_ready = True
    for m in models:
        missing = registry.get_missing_files(m.id, m.version)
        size_str = format_bytes(directory_size(REPO_ROOT / m.path))
        state = "READY" if not missing else f"MISSING ({', '.join(missing)})"
        if missing:
            all_ready = False
        m_rev = m.hf_revision or revision
        print(
            f"  - {m.get_full_id():24s} [{m.framework:11s}] {size_str:>10s}  "
            f"-> {m.hf_subfolder or m.id}/ ({m_rev[:12]}) [{state}]"
        )

    return 0 if all_ready else 1


def cmd_upload(args: argparse.Namespace) -> int:
    """Upload selected local checkpoints and model card to Hugging Face Hub."""
    registry = ModelRegistry(repo_root=REPO_ROOT)
    models = select_models(registry, args.model)
    repo_id = resolve_repo_id(registry, models, args.repo_id, repo_root=REPO_ROOT)
    private = args.private if args.private is not None else registry.hf_private

    for m in models:
        missing = registry.get_missing_files(m.id, m.version)
        if missing:
            print(
                f"ERROR: Cannot upload '{m.id}' — missing required local file(s): {', '.join(missing)}",
                file=sys.stderr,
            )
            return 1

    files = collect_upload_files(models, repo_root=REPO_ROOT)
    total_bytes = sum(local.stat().st_size for local, _ in files)

    # Render README.md from all models configured for this shared repo so partial uploads don't drop siblings
    card_models = [m for m in registry.list_hf_models() if (m.hf_repo_id or repo_id) == repo_id] or list(models)
    model_card = render_model_card(repo_id=repo_id, models=card_models, repo_root=REPO_ROOT)

    print(f"Target Repo : {repo_id} ({'private' if private else 'public'})")
    print(f"Models      : {', '.join(m.get_full_id() for m in models)}")
    print(f"Files       : {len(files)} checkpoint files + README.md ({format_bytes(total_bytes)} total)")

    if args.dry_run:
        print("\n[DRY-RUN] Files staged for upload:")
        for local, remote in files:
            print(f"  {remote}  ({format_bytes(local.stat().st_size)})")
        print("  README.md  (generated model card)")
        print("\n[DRY-RUN] No changes were uploaded to Hugging Face Hub.")
        return 0

    token = resolve_hf_token(repo_root=REPO_ROOT)
    CommitOperationAdd, HfApi, _ = _import_hf()
    api = HfApi(token=token)

    try:
        user_info = api.whoami()
        username = user_info.get("name", "")
    except Exception as exc:
        print(
            "ERROR: Hugging Face write authentication required.\n"
            "  1. Create a Write token at https://huggingface.co/settings/tokens\n"
            "  2. Add `HF_TOKEN=<your-token>` to your gitignored `.env` file (or export HF_TOKEN in your shell)\n"
            f"  (Underlying error: {type(exc).__name__})",
            file=sys.stderr,
        )
        return 1

    if "/" not in repo_id and username:
        repo_id = f"{username}/{repo_id}"
        model_card = render_model_card(repo_id=repo_id, models=card_models, repo_root=REPO_ROOT)

    print(f"Authenticated as '{username}'. Ensuring model repository '{repo_id}' exists...")
    api.create_repo(repo_id=repo_id, repo_type="model", private=private, exist_ok=True)

    operations = [
        CommitOperationAdd(path_in_repo=remote_path, path_or_fileobj=str(local_path))
        for local_path, remote_path in files
    ]
    operations.append(CommitOperationAdd(path_in_repo="README.md", path_or_fileobj=model_card.encode("utf-8")))

    commit_message = args.message or f"Upload checkpoints: {', '.join(m.get_full_id() for m in models)}"
    print("Uploading commit to Hugging Face Hub (large safetensors files may take a few minutes)...")
    commit_info = api.create_commit(
        repo_id=repo_id,
        repo_type="model",
        operations=operations,
        commit_message=commit_message,
        revision=args.revision or "main",
    )

    commit_oid = getattr(commit_info, "oid", None)
    commit_url = getattr(commit_info, "commit_url", f"https://huggingface.co/{repo_id}")
    print(f"SUCCESS: Uploaded to {commit_url}")
    if commit_oid:
        print(f"Commit SHA : {commit_oid}")

    if args.pin and commit_oid:
        all_hf_ids = {m.id for m in registry.list_hf_models()}
        pin_registry_revision(
            repo_id=repo_id,
            revision=commit_oid,
            model_ids=[m.id for m in models],
            registry_file=REPO_ROOT / "configs" / "models.json",
            update_defaults=({m.id for m in models} == all_hf_ids),
            model_versions={m.id: m.version for m in models},
        )
        print(f"Pinned {repo_id}@{commit_oid} in configs/models.json")
    elif commit_oid:
        print(
            f"Tip: Pin this exact revision with:\n  python3 scripts/hf_models.py pin --repo-id {repo_id} --revision {commit_oid}"
        )

    return 0


def cmd_download(args: argparse.Namespace) -> int:
    """Download selected checkpoints from Hugging Face Hub into ./checkpoints."""
    registry = ModelRegistry(repo_root=REPO_ROOT)
    models = select_models(registry, args.model)
    token = resolve_hf_token(repo_root=REPO_ROOT)

    models_to_fetch: List[ModelMetadata] = []
    for m in models:
        missing = registry.get_missing_files(m.id, m.version)
        if missing or args.force:
            models_to_fetch.append(m)
        else:
            print(f"SKIP: {m.get_full_id()} already complete locally (use --force to re-download).")

    if not models_to_fetch:
        print("All requested checkpoints are already present and verified.")
        return 0

    checkpoints_root = (REPO_ROOT / "checkpoints").resolve()
    grouped: Dict[Tuple[str, str], List[ModelMetadata]] = defaultdict(list)
    for m in models_to_fetch:
        eff_repo = resolve_repo_id(registry, [m], args.repo_id, repo_root=REPO_ROOT)
        eff_rev = resolve_revision(registry, [m], args.revision, repo_root=REPO_ROOT)
        grouped[(eff_repo, eff_rev)].append(m)

    if args.dry_run:
        for (eff_repo, eff_rev), group_models in grouped.items():
            patterns = _build_download_patterns(group_models, checkpoints_root, REPO_ROOT)
            print(f"Downloading {', '.join(m.get_full_id() for m in group_models)} from {eff_repo}@{eff_rev}...")
            print(f"[DRY-RUN] Destination: {checkpoints_root}")
            print(f"[DRY-RUN] Patterns   : {patterns}")
        return 0

    _, _, snapshot_download = _import_hf()
    checkpoints_root.mkdir(parents=True, exist_ok=True)

    for (eff_repo, eff_rev), group_models in grouped.items():
        patterns = _build_download_patterns(group_models, checkpoints_root, REPO_ROOT)
        print(f"Downloading {', '.join(m.get_full_id() for m in group_models)} from {eff_repo}@{eff_rev}...")
        snapshot_download(
            repo_id=eff_repo,
            repo_type="model",
            revision=eff_rev,
            local_dir=str(checkpoints_root),
            allow_patterns=patterns,
            force_download=args.force,
            token=token,
        )

    failures = []
    for m in models_to_fetch:
        missing = registry.get_missing_files(m.id, m.version)
        if missing:
            failures.append((m.get_full_id(), missing))

    if failures:
        for model_id, missing in failures:
            print(
                f"ERROR: Post-download verification failed for {model_id}; missing: {', '.join(missing)}",
                file=sys.stderr,
            )
        return 1

    print("SUCCESS: Downloaded and verified all requested checkpoints.")
    return 0


def _build_download_patterns(
    models: Sequence[ModelMetadata],
    checkpoints_root: Path,
    repo_root: Path,
) -> List[str]:
    """Build snapshot_download allow_patterns for the given models and label spaces."""
    allow_patterns: List[str] = []
    for m in models:
        subfolder = validate_subfolder(m.hf_subfolder or m.id)
        allow_patterns.append(f"{subfolder}/**")
        label_file = (repo_root / m.label_space).resolve()
        try:
            label_rel = label_file.relative_to(checkpoints_root).as_posix()
        except ValueError:
            label_rel = label_file.name
        if label_rel not in allow_patterns:
            allow_patterns.append(label_rel)
    return allow_patterns


def cmd_pin(args: argparse.Namespace) -> int:
    """Update configs/models.json with a pinned Hugging Face repo ID and revision."""
    registry = ModelRegistry(repo_root=REPO_ROOT)
    models = select_models(registry, args.model)
    repo_id = resolve_repo_id(registry, models, args.repo_id, repo_root=REPO_ROOT)
    all_hf_ids = {m.id for m in registry.list_hf_models()}
    pin_registry_revision(
        repo_id=repo_id,
        revision=args.revision,
        model_ids=[m.id for m in models],
        registry_file=REPO_ROOT / "configs" / "models.json",
        update_defaults=({m.id for m in models} == all_hf_ids),
        model_versions={m.id: m.version for m in models},
    )
    print(f"Pinned {', '.join(m.id for m in models)} to {repo_id}@{args.revision} in configs/models.json")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Upload, download, verify, and pin Vietnamese PII checkpoints on Hugging Face Hub."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show local checkpoint integrity and Hugging Face sync status.")
    p_status.add_argument("--model", default="all", help="Model ID or 'all' (default: all).")
    p_status.add_argument("--repo-id", default=None, help="Override Hugging Face repo ID.")
    p_status.add_argument("--revision", default=None, help="Override Hugging Face revision.")
    p_status.set_defaults(func=cmd_status)

    p_upload = sub.add_parser("upload", help="Upload local checkpoints to Hugging Face Hub.")
    p_upload.add_argument("--model", default="all", help="Model ID ('opf_vn_19', 'spacy_vn_19_ner', or 'all').")
    p_upload.add_argument("--repo-id", default=None, help="Target Hugging Face repo ID (e.g. username/pii-masking-vn-19).")
    p_upload.add_argument("--revision", default="main", help="Target branch on Hugging Face Hub (default: main).")
    p_upload.add_argument("--message", default=None, help="Custom commit message.")
    vis_group = p_upload.add_mutually_exclusive_group()
    vis_group.add_argument("--public", dest="private", action="store_false", default=None, help="Create/use a public repo.")
    vis_group.add_argument("--private", dest="private", action="store_true", help="Create/use a private repo.")
    p_upload.add_argument("--pin", action="store_true", help="Pin the resulting commit SHA in configs/models.json.")
    p_upload.add_argument("--dry-run", action="store_true", help="Preview files and sizes without uploading.")
    p_upload.set_defaults(func=cmd_upload)

    p_download = sub.add_parser("download", help="Download checkpoints from Hugging Face Hub into ./checkpoints.")
    p_download.add_argument("--model", default="all", help="Model ID ('opf_vn_19', 'spacy_vn_19_ner', or 'all').")
    p_download.add_argument("--repo-id", default=None, help="Override Hugging Face repo ID.")
    p_download.add_argument("--revision", default=None, help="Override Hugging Face branch, tag, or commit SHA.")
    p_download.add_argument("--force", action="store_true", help="Re-download even if files already exist locally.")
    p_download.add_argument("--dry-run", action="store_true", help="Show what would be downloaded without network I/O.")
    p_download.set_defaults(func=cmd_download)

    p_pin = sub.add_parser("pin", help="Pin a Hugging Face repo ID and revision in configs/models.json.")
    p_pin.add_argument("--model", default="all", help="Model ID or 'all' (default: all).")
    p_pin.add_argument("--repo-id", default=None, help="Hugging Face repo ID.")
    p_pin.add_argument("--revision", required=True, help="Branch, tag, or commit SHA to pin.")
    p_pin.set_defaults(func=cmd_pin)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {scrub_secrets(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
