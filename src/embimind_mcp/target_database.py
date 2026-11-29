import json
from pathlib import Path

from . import config


def _is_accessible_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _resolve_targets_file() -> Path:
    cwd_file = Path.cwd() / "targets.json"
    if _is_accessible_file(cwd_file):
        return cwd_file
    base_file = config.BASE_DIR / "targets.json"
    if _is_accessible_file(base_file):
        return base_file
    app_targets = config.CONFIG_DIR / "targets.json"
    if _is_accessible_file(app_targets):
        return app_targets
    legacy_file = Path.home() / ".embimind" / "targets.json"
    if _is_accessible_file(legacy_file):
        return legacy_file
    return app_targets


TARGETS_FILE = _resolve_targets_file()


def update_target(
    board_name: str,
    debugger: str,
    interface: str,
    target: str,
    transport: str = "swd",
) -> dict:
    """Save LLM-discovered OpenOCD configuration paths."""
    targets = {}

    if TARGETS_FILE.exists():
        with TARGETS_FILE.open("r", encoding="utf-8") as file:
            targets = json.load(file)

    targets[board_name] = {
        "debugger": debugger,
        "interface": interface,
        "target": target,
        "transport": transport,
    }

    TARGETS_FILE.parent.mkdir(parents=True, exist_ok=True)

    with TARGETS_FILE.open("w", encoding="utf-8") as file:
        json.dump(targets, file, indent=4)

    return targets[board_name]


def verify_target(board_name: str) -> dict:
    """Verify configuration paths against bundled OpenOCD scripts."""
    if not TARGETS_FILE.exists():
        raise FileNotFoundError("targets.json not found")

    with TARGETS_FILE.open("r", encoding="utf-8") as file:
        targets = json.load(file)

    if board_name not in targets:
        raise KeyError(f"Board not registered: {board_name}")

    target = targets[board_name]
    scripts_dir = config.OPENOCD_SCRIPTS.resolve()

    verified_paths = {}

    for key in ("interface", "target"):
        raw_value = target.get(key)
        if not isinstance(raw_value, str) or not raw_value.strip():
            raise ValueError(f"Board '{board_name}' is missing required '{key}' configuration.")
        relative_path = Path(raw_value)

        if relative_path.is_absolute():
            raise ValueError(f"{key} path must be relative")

        full_path = (scripts_dir / relative_path).resolve()

        try:
            full_path.relative_to(scripts_dir)
        except ValueError as exc:
            raise ValueError(f"Invalid {key} path: outside scripts directory") from exc

        if not full_path.is_file() or full_path.suffix.lower() != ".cfg":
            raise FileNotFoundError(f"{key} configuration not found: {full_path}")

        verified_paths[key] = str(full_path)

    return {
        "board_name": board_name,
        "debugger": target.get("debugger"),
        "transport": target.get("transport", "swd"),
        "interface": target["interface"],
        "target": target["target"],
        "interface_path": verified_paths["interface"],
        "target_path": verified_paths["target"],
        "verified": True,
    }


def search_openocd_configs(query: str, limit: int = 50) -> list[dict]:
    """Search bundled interface, target and board OpenOCD .cfg files."""
    if not query or not query.strip():
        raise ValueError("Search query cannot be empty.")

    scripts_dir = config.OPENOCD_SCRIPTS.resolve()
    if not scripts_dir.is_dir():
        return []

    normalized_query = query.strip().lower()
    matches: list[dict] = []

    for cfg_path in scripts_dir.rglob("*.cfg"):
        try:
            rel_path = cfg_path.relative_to(scripts_dir).as_posix()
        except ValueError:
            continue

        if normalized_query in rel_path.lower():
            category = rel_path.split("/")[0] if "/" in rel_path else "other"
            matches.append({
                "path": rel_path,
                "category": category,
                "name": cfg_path.stem,
            })
            if len(matches) >= limit:
                break

    return matches
