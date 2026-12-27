"""Named caption styles: a subtitle preset plus its inputs, applied by name.

Built-in styles ship with the server. A user's own are kept in one JSON file
outside the repository, so a style saved once is there in every project.
"""
import copy
import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

USER_STYLES = Path.home() / ".config" / "davinci-resolve-mcp" / "caption-styles.json"

# One or two words in bold white with a thin black outline, the chosen words in
# yellow, a little above centre. Size and position were set against 1080x1920
# short-form references: lowercase letters about 2.2% of the frame height,
# caption centre about 46% from the top (position y counts from the bottom).
BUILT_IN: Dict[str, Dict[str, Any]] = {
    "bold-yellow": {
        "preset": "Word Highlight",
        "inputs": {
            "font": "Open Sans", "fontStyle": "Bold", "size": 0.13, "position": [0.5, 0.54],
            "textRed": 1, "textGreen": 1, "textBlue": 1,
            "highlightRed": 1, "highlightGreen": 0.87, "highlightBlue": 0,
            "outlineEnabled": 1, "outlineRed": 0, "outlineGreen": 0, "outlineBlue": 0, "thickness": 0.05,
            "shadowEnabled": 1, "shadowRed": 0, "shadowGreen": 0, "shadowBlue": 0,
            "wordsPerLine": 3,
        },
    },
}

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


def _checked(style: Any) -> Dict[str, Any]:
    if not isinstance(style, dict) or not isinstance(style.get("inputs"), dict):
        raise ValueError("A caption style is {preset?, inputs}, with inputs an object")
    preset = style.get("preset")
    if preset is not None and not isinstance(preset, str):
        raise ValueError("A caption style's preset is the preset name, or left out")
    kept = {"inputs": copy.deepcopy(style["inputs"])}
    return {"preset": preset, **kept} if preset else kept


def _saved(path: Path) -> Dict[str, Dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        return {name: _checked(style) for name, style in json.loads(path.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f"Cannot read the saved caption styles in {path}: {exc}") from exc


def load(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Every style by name, built-in and saved, each marked ``built_in``."""
    path = path or USER_STYLES
    listed = {name: {**copy.deepcopy(style), "built_in": True} for name, style in BUILT_IN.items()}
    listed.update({name: {**style, "built_in": False} for name, style in _saved(path).items()})
    return listed


def find(name: Any, path: Optional[Path] = None) -> Dict[str, Any]:
    """The style called ``name``: {preset?, inputs}."""
    listed = load(path)
    if name not in listed:
        raise ValueError(f"Unknown caption style {name!r}. Styles: {', '.join(sorted(listed))}")
    return {key: value for key, value in listed[name].items() if key != "built_in"}


def check_name(name: Any) -> None:
    """Refuse a name ``save`` would not keep."""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("A style name is lowercase letters, digits, '-' or '_'")
    if name in BUILT_IN:
        raise ValueError(f"{name!r} is a built-in style; save yours under another name")


def save(name: Any, style: Any, path: Optional[Path] = None) -> Dict[str, Any]:
    """Keep ``style`` under ``name`` for later calls. Built-in names are not replaced."""
    path = path or USER_STYLES
    check_name(name)
    kept = _checked(style)
    saved = {**_saved(path), name: kept}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return kept
